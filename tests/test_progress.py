import io
import sys
import time

import pytest

from my_harness import progress


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(progress, "DELAY", 0.01)
    monkeypatch.setattr(progress, "STEP", 0.01)
    monkeypatch.setenv("TERM", "xterm-256color")


def test_the_dots_move_and_disappear(monkeypatch):
    monkeypatch.setattr(sys, "stderr", Terminal())
    monkeypatch.setattr(progress, "goal", "Goal, turn 2 of 10")
    with progress.Waiting("Thinking"):
        time.sleep(0.2)
    seen = sys.stderr.getvalue()
    assert all(f"Goal, turn 2 of 10: thinking{dots} 0s" in seen for dots in (".  ", ".. ", "..."))
    assert seen.endswith("\r\x1b[K") and "\n" not in seen


def test_a_problem_also_clears_the_line(monkeypatch):
    monkeypatch.setattr(sys, "stderr", Terminal())
    with pytest.raises(KeyboardInterrupt), progress.Waiting("Thinking"):
        time.sleep(0.1)
        raise KeyboardInterrupt
    assert sys.stderr.getvalue().endswith("\r\x1b[K")


def test_scripts_and_short_waits_see_nothing(monkeypatch):
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    with progress.Waiting("Thinking"):
        time.sleep(0.05)
    assert not sys.stderr.getvalue()
    monkeypatch.setattr(sys, "stderr", Terminal())
    monkeypatch.setattr(progress, "DELAY", 5)
    with progress.Waiting("Thinking"):
        pass
    assert not sys.stderr.getvalue()


def test_a_small_window_gets_one_line(monkeypatch):
    monkeypatch.setattr(sys, "stderr", Terminal())
    monkeypatch.setenv("COLUMNS", "12")
    with progress.Waiting("Running a command"):
        time.sleep(0.05)
    assert all(len(part) <= 11 for part in sys.stderr.getvalue().split("\r\x1b[K"))
