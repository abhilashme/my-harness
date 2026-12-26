"""The loop: ask the model, run the tools it asks for, send back the results, repeat."""

import json
from collections import Counter

from .compaction import SMALL_CHAT, continue_task, default_limit, summarize, without_block
from .cost import count_tokens
from .provider import Unfinished, ask_model, context_window
from .question import PLAIN_QUESTION, asks
from .tools import ToolError, check_inputs

SHORT_ANSWER = 600  # characters
PUSHES = 2  # for a model that plans until its reply is full
ONLY_PLANNED = (
    "[Your reply hit the length limit before you did anything. Stop planning. Do one small step now "
    "with a tool. Write a long file in parts: first at most 150 lines, then add the next part with edit.]"
)
SAME_FAILURES = 3  # the same action with the same inputs
SAME_RESULTS = 6  # the same actions with the same results, one after the other
MAX_TURNS = 50  # answers of the model for one task. Stops a model that never finishes
ROOM_TO_WORK = 5  # replies between two summaries in one turn, if the window allows it


class Agent:
    def __init__(
        self,
        client,
        model,
        instructions="",
        tools=None,
        server_tools=(),
        show=lambda call: None,
        show_usage=lambda usage: None,
        session=None,
        limit=None,
        tell=lambda text: None,
        gate=lambda call: None,
        alone=False,
        role="agent",
        max_turns=MAX_TURNS,
    ):
        self.client = client
        self.max_turns = max_turns
        self.cut_off = False  # did the last answer hit the length limit?
        self.role = role  # who pays, for the log of the costs
        self.model = model
        self.worked_model = None  # the last model that answered
        self.told_model = model  # the model named in the conversation so far
        self.instructions = instructions  # fixed for the session
        self.tools = tools or {}  # name -> (manual for the model, function to run)
        # server_tools are the manuals for tools that the provider runs. Only /web changes them.
        self.server_tools = list(server_tools)
        self.show = show  # tells the user about each tool call
        self.show_usage = show_usage  # tells the user the tokens of each model call
        self.messages = []  # only grows, until a summary replaces it
        self.typed = []  # only the words of the user, for the judge
        self.limit = limit  # compact at this many tokens. None: choose one for the model
        self.limits = {}  # model -> the limit that we chose
        self.compactions = 0
        self.summarized = False  # did this turn already get a summary?
        self.wait_until = 0  # after a failed summary, wait for this many messages
        self.gate = gate  # raises ToolError if a call may not run
        self.alone = alone  # nobody can answer a question of the model
        self.tell = tell  # shows a short notice to the user
        self.session = session  # saves the messages, if there is one
        self.notes = []  # news to add to the next message
        self.used = 0  # tokens in the context window after the last reply
        self.tokens_per_character = 0.25  # a guess, until a reply gives the real rate
        self.measured_model = None  # the model that gave that rate

    @property
    def manuals(self):
        return [manual for manual, _ in self.tools.values()] + self.server_tools

    def open(self, session):
        """Take another chat. Its messages come with resume()."""
        self.session = session
        self.instructions = session.about["instructions"]
        self.model = self.told_model = session.model
        self.messages, self.typed, self.notes = [], [], []
        self.used = self.wait_until = 0
        self.summarized = False
        self.measured_model = None

    def resume(self, news):
        """Continue the chat that the session holds."""
        self.messages = list(self.session.messages)
        self.typed = list(self.session.typed)
        self.told_model = self.session.model
        self.used = self.session.used
        last = self.messages[-1] if self.messages else None
        if last and last["role"] == "assistant":
            # The program stopped during these calls. They still need an answer.
            lost = (
                "Not run, or not finished: the program stopped. Check what happened before you "
                "repeat this call."
            )
            calls = [block for block in last["content"] if block["type"] == "tool_use"]
            if calls:
                self._add("user", [result(call, lost, failed=True) for call in calls])
        self.notes = [news]

    def _add(self, role, content):
        self.messages.append({"role": role, "content": content})
        self._save()

    def log_typed(self, text):
        """Keep the user's words apart from all other text. None takes back the last ones."""
        if text is None:
            self.typed.pop()
        else:
            self.typed.append(text)
        if self.session:
            self.session.log_typed(text)

    def _save(self):
        if self.session:
            self.session.save(self.messages, self.model)

    def run_turn(self, task, typed=""):
        """Run one task to its end and return the model's answer.

        typed is what the user typed: by default the task itself, and None for nothing.
        """
        typed = task if typed == "" else typed
        if self.model != self.told_model:
            self._use_plain_summary()
        start, compactions = len(self.messages), self.compactions
        self.summarized = False
        if self.session:
            self.session.about.setdefault("title", typed or task)
        told_before, notes_before = self.told_model, self.notes
        notes = list(self.notes)
        if self.model != self.told_model:
            # The instructions name the old model. Correct that here, not there.
            notes.append(f"[The model is now {self.model}.]")
            self.told_model = self.model
        self.notes = []
        if typed is not None:
            self.log_typed(typed)
        try:
            self._add("user", "\n\n".join([*notes, task]))
            return self._loop(task)
        except BaseException:  # includes Ctrl-C
            if len(self.messages) == start + 1 and self.compactions == compactions:
                del self.messages[start:]  # nothing happened yet, so forget the task
                self.told_model, self.notes = told_before, notes_before
                if typed is not None:
                    self.log_typed(None)
                self._save()
            else:
                # Tools ran. Keep them, so the model knows what it already changed.
                note = "[This turn stopped before you finished. Wait for the next message.]"
                self._add("user", note)
                self.log_typed("[The work on the message above stopped before its end.]")
            raise

    def size(self):
        """Estimate the tokens of the next request."""
        if not self.used:
            text = self.instructions + json.dumps(self.manuals + self.messages)
            return round(len(text) * self.tokens_per_character)
        new = []  # what the model has not seen yet
        for message in reversed(self.messages):
            if message["role"] == "assistant":
                break
            new.append(message)
        return self.used + round(len(json.dumps(new)) * self.tokens_per_character)

    def current_limit(self):
        return self.limit or self.safe_limit()

    def safe_limit(self):
        """The limit that we choose when the user sets none."""
        if self.model not in self.limits:
            self.limits[self.model] = default_limit(context_window(self.client, self.model))
        return self.limits[self.model]

    def _too_long(self):
        if self.messages[-1]["role"] != "user" or len(self.messages) < self.wait_until:
            return False
        replies = sum(m["role"] == "assistant" for m in self.messages[1:])
        if not replies:
            return False  # there is nothing new to summarize
        size = self.size()
        if not self.limit and size < SMALL_CHAT:
            return False
        if size < self.current_limit():
            return False
        if self.summarized and replies < ROOM_TO_WORK:
            # With a tiny limit, one big file fills the chat again at once. Without this rule,
            # the model could read and summarize the same file forever.
            return size >= self.safe_limit()
        return True

    def compact(self, task=None):
        """Replace the conversation with a summary. Return False if that failed."""
        if self.model != self.told_model:
            self._use_plain_summary()
        before = self.size()
        self.tell(f"[Summarizing the chat: about {before:,} tokens]")
        summary, reply = summarize(
            self.client, self.model, self.instructions, self.messages, self.manuals
        )
        self._log(count_tokens(reply.usage))
        if summary is None:
            self.wait_until = len(self.messages) + 4
            self.tell("[The model did not write a summary. The chat continues without one.]")
            return False
        self._replace([summary, continue_task(task)] if task else [summary])
        self.tell(f"[Summary done: now about {self.size():,} tokens]")
        return True

    def _use_plain_summary(self):
        """Only the model that wrote a signed summary can surely read it."""
        messages = without_block(self.messages)
        if messages is not self.messages:
            self._replace(messages)

    def _replace(self, messages):
        self.messages = messages
        self.used = 0
        self.wait_until = 0
        self.compactions += 1
        if self.session:
            self.session.compact(messages, self.model)

    def _only_asked(self, answer, used):
        """Is this answer just a question, before any work? A longer answer can end with an offer."""
        return asks(answer) and len(answer) <= SHORT_ANSWER and used <= {"find", "read", "recall", "subagent"}

    def _loop(self, task):
        used = set()  # the tools that ran for this task
        reminded = not self.alone
        repeats = Repeats()
        pushes = 0
        for _ in range(self.max_turns):
            # Every tool call has its result here, so a summary cannot separate them.
            if self._too_long():
                self.summarized = self.compact(task) or self.summarized
            reply = ask_model(
                self.client, self.model, self.instructions, self.messages, self.manuals, by=self.role
            )
            self._count(reply.usage)
            if not reply.content:
                raise Unfinished("The model sent an empty reply. Try again.")
            # Keep the reply exactly as it came back.
            blocks = [block.to_dict() for block in reply.content]
            self._add("assistant", blocks)
            for block in blocks:
                if block["type"] == "server_tool_use":  # the provider did it already, but the user must know
                    self.show(block)

            cut_off = self.cut_off = reply.stop_reason == "max_tokens"
            calls = [block for block in blocks if block["type"] == "tool_use"]
            if reply.stop_reason == "pause_turn":
                continue  # the provider is still working on a web search
            used |= {call["name"] for call in calls}
            if not calls:
                answer = "\n".join(b["text"] for b in blocks if b["type"] == "text")
                if cut_off and not answer.strip() and pushes < PUSHES:
                    pushes += 1
                    self.tell("[The model only planned and wrote nothing. I ask it to start]")
                    self._add("user", ONLY_PLANNED)
                    continue
                if not reminded and self._only_asked(answer, used):
                    reminded = True
                    self._add("user", f"[{PLAIN_QUESTION}]")
                    continue
                return answer + ("\n[The reply hit the length limit.]" if cut_off else "")

            # Every request has an id, and every id gets an answer.
            results = []
            try:
                for call in calls:
                    results.append(self._answer(call, cut_off))
                if not cut_off:  # a call that was cut off did not run, so it did not fail
                    repeats.see(calls, results)
            finally:
                # After Ctrl-C, the calls that did not finish still need an answer.
                for call in calls[len(results) :]:
                    results.append(result(call, "The user stopped this call.", failed=True))
                self._add("user", results)
            if repeats.problem:
                raise Unfinished(repeats.problem)
        limit = f"{self.max_turns} turn{'' if self.max_turns == 1 else 's'}"
        raise Unfinished(f"Stopped at the limit of {limit}, before the work was finished.")

    def _count(self, usage):
        self.worked_model = self.model
        tokens = count_tokens(usage or {})
        if tokens["sent"] and self.model != self.measured_model:  # each model counts tokens its own way
            size = len(self.instructions) + len(json.dumps(self.manuals + self.messages))
            self.tokens_per_character = tokens["sent"] / size
            self.measured_model = self.model
        self.used = tokens["sent"] + tokens["received"]
        self._log(tokens)

    def _log(self, tokens):
        if self.session:
            self.session.log_usage(tokens, self.model)
        self.show_usage(tokens)

    def _answer(self, call, cut_off):
        self.show(call)
        try:
            if cut_off:
                raise ToolError("Not run: your reply hit the length limit. Send a shorter call. Write a long "
                    "file in parts: first at most 150 lines, then add the next part with edit.")
            if call["name"] not in self.tools:
                known = ", ".join(self.tools) or "none"
                raise ToolError(f"There is no tool '{call['name']}'. Available tools: {known}.")
            manual, run = self.tools[call["name"]]
            if not call["name"].startswith("mcp__"):  # an MCP server checks its inputs itself
                check_inputs(manual["input_schema"], call["input"])
            self.gate(call)
            return result(call, run(**call["input"]))
        except ToolError as error:
            return result(call, str(error), failed=True)
        except Exception as error:
            text = f"{type(error).__name__}: {error}. Check the inputs or try another way."
            return result(call, text, failed=True)


class Repeats:
    """Notice a model that does the same thing again and again. Each round costs money."""

    def __init__(self):
        self.failures, self.last, self.streak, self.problem = Counter(), None, 0, None

    def see(self, calls, results):
        now = [(call["name"], json.dumps(call["input"], sort_keys=True)) for call in calls]
        failed = {key for key, answer in zip(now, results) if answer["is_error"]}
        if any(key[0] in ("write", "edit") and key not in failed for key in now):
            self.failures.clear()  # something changed, so another try makes sense
        seen = now, [answer["content"] for answer in results]
        self.streak = self.streak + 1 if seen == self.last else 1
        self.last = seen
        self.failures.update(failed)
        for key, answer in zip(now, results):
            if key in failed and self.failures[key] > 1 and isinstance(answer["content"], str):
                answer["content"] += "\n[This exact call failed before. Do not send it again. Try another way.]"
            if key in failed and self.failures[key] >= SAME_FAILURES:
                self.problem = f"Stopped, because the same action failed {SAME_FAILURES} times: {key[0]} {key[1][:200]}"
        if self.streak >= SAME_RESULTS:
            self.problem = f"Stopped, because the agent did the same thing {SAME_RESULTS} times in a row."


def result(call, output, failed=False):
    return {
        "type": "tool_result",
        "tool_use_id": call["id"],
        "content": output,
        "is_error": failed,
    }
