"""The ask tool: the model asks the user one question instead of guessing."""

import re

from .safety import box, visible
from .tools import ToolError, manual

MAX_QUESTION = 500  # characters
MAX_CHOICE = 100
MAX_CHOICES = 9

ASK = manual(
    "ask",
    "Ask the user one question and wait for the answer. Use it when the user must choose, and a "
    "wrong guess would waste work: for example the language, the design or which of two files. Do "
    "not ask what you can find out with the other tools, and do not ask about small details. Do not "
    "ask for permission: the program does that itself. Never ask for passwords or keys. To ask "
    "something, always use this tool, and do not write the question in your answer.",
    {"question": ("string", "One short question")},
    {
        "choices": (
            "array",
            f"Up to {MAX_CHOICES} short answers to pick from, the best one first. The user sees "
            "them as a numbered list and can also type another answer",
        )
    },
)

NOBODY = (
    "Nobody is here to answer. Do not ask again. Choose the most reasonable answer yourself. The task "
    "is not done yet: now do the work with your tools, for example create the file with write. Code in "
    "your answer creates no file. After the work, say in your final answer what you assumed and why."
)

PLAIN_QUESTION = (
    "This message comes from the program. If your answer above already gives all that the user asked "
    "for, for example a greeting, send that answer again and use no tools. If you need a decision "
    f"for the task: {NOBODY}"
)
# "How can I help you today?" is politeness. The model does not wait for a decision.
POLITE = re.compile(
    r"[^.!?\n]*\b(?:(?:can|may|could) I (?:help|assist|do for you)\b|(?:help|assist) you\b"
    r"|(?:would you like|do you want) to (?:do|work on|build|talk about)\b|how are you|anything else"
    r"|on your mind|are you working on)[^.!?\n]*\?",
    re.IGNORECASE,
)


def asks(answer):
    """Does this text ask for a decision?"""
    return "?" in POLITE.sub("", answer)


class Question:
    def __init__(self, read=None, tell=print, heard=lambda text: None):
        self.read = read  # reads one line from the user. None: nobody is there
        self.tell = tell  # shows text to the user
        self.heard = heard  # keeps the answer as words of the user

    @property
    def menu(self):
        return {"ask": (ASK, self.ask)}

    def ask(self, question, choices=()):
        choices = [choice.strip() for choice in choices]
        if not question.strip():
            raise ToolError("The question is empty. Send one short question.")
        if len(question) > MAX_QUESTION:
            raise ToolError(f"The question is too long. Use at most {MAX_QUESTION} characters.")
        if len(choices) > MAX_CHOICES:
            raise ToolError(f"Send at most {MAX_CHOICES} choices.")
        if any(not c or "\n" in c or len(c) > MAX_CHOICE for c in choices):
            raise ToolError(f"Each choice must be one line with 1 to {MAX_CHOICE} characters.")
        lines = [box(question)] + [f"  {n}. {visible(c)}" for n, c in enumerate(choices, 1)]
        shown = "\n".join(lines)
        if self.read is None:
            self.tell(f"The agent has a question, but nobody can answer:\n{shown}")
            return NOBODY
        self.tell(f"\nThe agent asks you a question:\n{shown}\n")
        answer = self._answer(choices)
        if answer is None:
            return NOBODY
        self.heard(answer)
        return f"The user answered: {answer}"

    def _answer(self, choices):
        prompt = "Type a number, or your own answer: " if choices else "Your answer: "
        while True:
            try:
                typed = self.read(prompt).strip()
            except EOFError:
                return None
            if choices and typed.isdecimal():
                if 1 <= int(typed) <= len(choices):
                    return choices[int(typed) - 1]
                self.tell(f"There is no choice {typed}. Pick 1 to {len(choices)}, or use words.")
            elif typed:
                return typed
