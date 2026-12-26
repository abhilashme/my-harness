"""Shows that the program is alive: a line with moving dots while it waits for the model or a command.

Only a person at a terminal sees it. In a file or a script, it writes nothing.
"""

import os
import shutil
import sys
import threading
import time

DELAY = 0.5  # seconds. A short wait needs no sign
STEP = 0.4
WHO = {
    "agent": "Thinking",
    "judge": "Checking if this is safe",
    "subagent": "A subagent is thinking",
    "summary": "Summarizing the chat",
}

goal = ""  # for example "Goal, turn 2 of 10", as long as a goal runs


class Waiting:
    """with Waiting("Thinking"): the line appears, counts the seconds, and disappears at the end."""

    def __init__(self, what):
        self.what = f"{goal}: {what[0].lower()}{what[1:]}" if goal else what
        self.stop, self.thread = threading.Event(), None

    def __enter__(self):
        if sys.stderr.isatty() and os.environ.get("TERM", "dumb") != "dumb":
            self.thread = threading.Thread(target=self._show, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, *problem):
        self.stop.set()
        if self.thread:
            self.thread.join()

    def _show(self):
        start, step = time.monotonic(), 0
        if self.stop.wait(DELAY):
            return
        try:
            while True:
                seconds = int(time.monotonic() - start)
                passed = f"{seconds // 60}m {seconds % 60:02}s" if seconds >= 60 else f"{seconds}s"
                line = f"   {self.what}{'.' * (step % 3 + 1):<3} {passed}"
                width = shutil.get_terminal_size().columns - 1  # a second line could not be cleared
                sys.stderr.write(f"\r\x1b[K{line[:width]}")
                sys.stderr.flush()
                step += 1
                if self.stop.wait(STEP):
                    break
            sys.stderr.write("\r\x1b[K")
            sys.stderr.flush()
        except (OSError, ValueError):  # the terminal is gone. The work goes on
            pass
