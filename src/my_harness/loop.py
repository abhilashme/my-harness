"""The loop: ask the model, run the tools it asks for, send back the results, repeat."""

from .provider import HarnessError, ask_model
from .tools import ToolError, check_inputs

MAX_TRIPS = 50  # stops a model that never finishes


class Agent:
    def __init__(self, client, model, tools=None, server_tools=(), show=lambda call: None):
        self.client = client
        self.model = model
        self.tools = tools or {}  # name -> (manual for the model, function to run)
        self.server_tools = list(server_tools)  # manuals for tools the provider runs
        self.show = show  # tells the user about each tool call
        self.messages = []

    def run_turn(self, task):
        """Run one task to its end and return the model's answer."""
        start = len(self.messages)
        self.messages.append({"role": "user", "content": task})
        try:
            return self._loop()
        except BaseException:  # includes Ctrl-C
            if len(self.messages) == start + 1:
                del self.messages[start:]  # nothing happened yet, so forget the task
            else:
                # Tools ran. Keep them, so the model knows what it already changed.
                note = "[This turn stopped before you finished. Wait for the next message.]"
                self.messages.append({"role": "user", "content": note})
            raise

    def _loop(self):
        manuals = [manual for manual, _ in self.tools.values()] + self.server_tools
        for _ in range(MAX_TRIPS):
            reply = ask_model(self.client, self.model, self.messages, manuals)
            if not reply.content:
                raise HarnessError("The model sent an empty reply. Try again.")
            # Keep the reply exactly as it came back.
            blocks = [block.to_dict() for block in reply.content]
            self.messages.append({"role": "assistant", "content": blocks})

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
                self.messages.append({"role": "user", "content": results})
        raise HarnessError(f"Stopped after {MAX_TRIPS} trips without a final answer.")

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
