"""The loop: ask the model, run the tools it asks for, send back the results, repeat."""

from .provider import HarnessError, ask_model

MAX_TRIPS = 50  # stops a model that never finishes


class Agent:
    def __init__(self, client, model, tools=None):
        self.client = client
        self.model = model
        self.tools = tools or {}  # name -> (manual for the model, function to run)
        self.messages = []

    def run_turn(self, task):
        """Run one task to its end and return the model's answer."""
        start = len(self.messages)
        self.messages.append({"role": "user", "content": task})
        try:
            return self._loop()
        except BaseException:  # includes Ctrl-C
            # Drop the unfinished turn, so the conversation stays valid.
            del self.messages[start:]
            raise

    def _loop(self):
        manuals = [manual for manual, _ in self.tools.values()]
        for _ in range(MAX_TRIPS):
            reply = ask_model(self.client, self.model, self.messages, manuals)
            if not reply.content:
                raise HarnessError("The model sent an empty reply. Try again.")
            # Keep the reply exactly as it came back.
            blocks = [block.to_dict() for block in reply.content]
            self.messages.append({"role": "assistant", "content": blocks})

            cut_off = reply.stop_reason == "max_tokens"
            calls = [block for block in blocks if block["type"] == "tool_use"]
            if not calls:
                answer = "\n".join(b["text"] for b in blocks if b["type"] == "text")
                return answer + ("\n[The reply hit the length limit.]" if cut_off else "")

            # Every request has an id, and every id gets an answer.
            results = [self._answer(call, cut_off) for call in calls]
            self.messages.append({"role": "user", "content": results})
        raise HarnessError(f"Stopped after {MAX_TRIPS} trips without a final answer.")

    def _answer(self, call, cut_off):
        failed = True
        if cut_off:
            output = "Not run: your reply hit the length limit. Send a shorter request."
        elif call["name"] not in self.tools:
            known = ", ".join(self.tools) or "none"
            output = f"There is no tool '{call['name']}'. Available tools: {known}."
        else:
            try:
                output = str(self.tools[call["name"]][1](**call["input"]))
                failed = False
            except Exception as error:
                output = f"{type(error).__name__}: {error}"
        return {
            "type": "tool_result",
            "tool_use_id": call["id"],
            "content": output,
            "is_error": failed,
        }
