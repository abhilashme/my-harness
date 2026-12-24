"""The loop: ask the model, run the tools it asks for, send back the results, repeat."""

import json

from .provider import HarnessError, ask_model
from .tools import ToolError, check_inputs

MAX_TRIPS = 50  # stops a model that never finishes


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
    ):
        self.client = client
        self.model = model
        self.told_model = model  # the model named in the conversation so far
        self.instructions = instructions  # fixed for the session
        self.tools = tools or {}  # name -> (manual for the model, function to run)
        # Also fixed. server_tools are the manuals for tools that the provider runs.
        self.manuals = [manual for manual, _ in self.tools.values()] + list(server_tools)
        self.show = show  # tells the user about each tool call
        self.show_usage = show_usage  # tells the user the tokens of each model call
        self.messages = []  # only grows: never change what was already sent
        self.session = session  # saves the messages, if there is one
        self.notes = []  # news to add to the next message
        self.used = 0  # tokens in the context window after the last reply
        self.tokens_per_character = 0.25  # a guess, until a reply gives the real rate
        self.measured_model = None  # the model that gave that rate

    def resume(self, news):
        """Continue the chat that the session holds."""
        self.messages = list(self.session.messages)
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

    def _save(self):
        if self.session:
            self.session.save(self.messages, self.model)

    def run_turn(self, task):
        """Run one task to its end and return the model's answer."""
        start = len(self.messages)
        if self.session:
            self.session.about.setdefault("title", task)
        told_before, notes_before = self.told_model, self.notes
        notes = list(self.notes)
        if self.model != self.told_model:
            # The instructions name the old model. Correct that here, not there.
            notes.append(f"[The model is now {self.model}.]")
            self.told_model = self.model
        self.notes = []
        try:
            self._add("user", "\n\n".join([*notes, task]))
            return self._loop()
        except BaseException:  # includes Ctrl-C
            if len(self.messages) == start + 1:
                del self.messages[start:]  # nothing happened yet, so forget the task
                self.told_model, self.notes = told_before, notes_before
                self._save()
            else:
                # Tools ran. Keep them, so the model knows what it already changed.
                note = "[This turn stopped before you finished. Wait for the next message.]"
                self._add("user", note)
            raise

    def _loop(self):
        for _ in range(MAX_TRIPS):
            reply = ask_model(
                self.client, self.model, self.instructions, self.messages, self.manuals
            )
            self._count(reply.usage)
            if not reply.content:
                raise HarnessError("The model sent an empty reply. Try again.")
            # Keep the reply exactly as it came back.
            blocks = [block.to_dict() for block in reply.content]
            self._add("assistant", blocks)

            cut_off = reply.stop_reason == "max_tokens"
            calls = [block for block in blocks if block["type"] == "tool_use"]
            if reply.stop_reason == "pause_turn":
                continue  # the provider is still working on a web search
            if not calls:
                answer = "\n".join(b["text"] for b in blocks if b["type"] == "text")
                return answer + ("\n[The reply hit the length limit.]" if cut_off else "")

            # Every request has an id, and every id gets an answer.
            results = []
            try:
                for call in calls:
                    results.append(self._answer(call, cut_off))
            finally:
                # After Ctrl-C, the calls that did not finish still need an answer.
                for call in calls[len(results) :]:
                    results.append(result(call, "The user stopped this call.", failed=True))
                self._add("user", results)
        raise HarnessError(f"Stopped after {MAX_TRIPS} trips without a final answer.")

    def _count(self, usage):
        # The provider reports cached tokens apart from the other input tokens.
        cached = usage.cache_read_input_tokens or 0
        sent = usage.input_tokens + cached + (usage.cache_creation_input_tokens or 0)
        if self.model != self.measured_model:  # each model counts tokens its own way
            size = len(self.instructions) + len(json.dumps(self.manuals + self.messages))
            self.tokens_per_character = sent / size
            self.measured_model = self.model
        self.used = sent + usage.output_tokens
        tokens = {"sent": sent, "cached": cached, "received": usage.output_tokens}
        if self.session:
            self.session.log_usage(tokens, self.model)
        self.show_usage(tokens)

    def _answer(self, call, cut_off):
        self.show(call)
        try:
            if cut_off:
                raise ToolError("Not run: your reply hit the length limit. Send a shorter call.")
            if call["name"] not in self.tools:
                known = ", ".join(self.tools) or "none"
                raise ToolError(f"There is no tool '{call['name']}'. Available tools: {known}.")
            manual, run = self.tools[call["name"]]
            check_inputs(manual["input_schema"], call["input"])
            return result(call, run(**call["input"]))
        except ToolError as error:
            return result(call, str(error), failed=True)
        except Exception as error:
            text = f"{type(error).__name__}: {error}. Check the inputs or try another way."
            return result(call, text, failed=True)


def result(call, output, failed=False):
    return {
        "type": "tool_result",
        "tool_use_id": call["id"],
        "content": output,
        "is_error": failed,
    }
