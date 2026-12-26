"""What happens when something goes wrong."""

import json
import os
import shutil
import sys

import pytest
from test_loop import call, reply, text
from test_modes import program, says, words
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)

from my_harness import cli
from my_harness.goal import read_goal
from my_harness.provider import HarnessError
from my_harness.sessions import Session, saved_sessions
from my_harness.tools import Tools, replace_file
from my_harness.undo import Copies


def write(path, content, key="w"):
    return reply(call(key, "write", path=path, content=content))


def look(path, key="r"):
    return reply(call(key, "read", path=path))


# Undo


def test_undo_takes_back_one_task_at_a_time(monkeypatch, project, capsys):  # noqa: F811
    old = (project / "app.py").read_bytes()
    replies = [look("app.py"), write("app.py", "one"), write("app.py", "two"), write("new.txt", "n"), *says("a")]
    replies += [look("app.py"), write("app.py", "three"), *says("b"), *says("c")]
    seen = []

    def typed():
        yield "first"
        yield "second"
        yield "/undo"
        yield "no"
        seen.append((project / "app.py").read_text())
        yield "/undo"
        yield "yes"
        seen.append((project / "app.py").read_text())
        yield "/undo"
        yield "y"
        seen.append((project / "app.py").read_bytes())
        yield "/undo"
        yield "go on"

    requests, _ = program(monkeypatch, replies, typed=typed())
    assert seen == ["three", "two", old] and not (project / "new.txt").exists()
    assert "nothing to take back" in capsys.readouterr().out
    assert "took back your changes" in words(requests[-1])


def test_undo_works_after_a_restart_and_leaves_newer_work(monkeypatch, project, capsys):  # noqa: F811
    program(monkeypatch, [write("a.txt", "a"), write("b.txt", "b"), *says("ok")], ["-p", "make two files"])
    (project / "a.txt").write_text("mine")
    program(monkeypatch, [], typed=["/undo", "yes"])
    assert (project / "a.txt").read_text() == "mine" and not (project / "b.txt").exists()
    out = capsys.readouterr().out
    assert "make two files" in out and "changed again after that" in out


def test_secrets_are_not_copied(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_HARNESS_HOME", str(tmp_path / "home"))
    copies = Copies(tmp_path, lambda file: file.name == ".env")
    Tools(tmp_path, copies=copies).write(".env", "KEY=abc123")
    path, record = copies.last()
    assert "abc123" not in path.read_text()
    assert "secrets" in copies.plan(record)[str(tmp_path.resolve() / ".env")]
    assert path.stat().st_mode & 0o077 == 0


def test_no_copy_no_change(tmp_path, monkeypatch):
    (tmp_path / "home").write_text("a file where the folder should be")
    monkeypatch.setenv("MY_HARNESS_HOME", str(tmp_path / "home"))
    tools = Tools(tmp_path, copies=Copies(tmp_path))
    with pytest.raises(Exception, match="cannot keep a copy"):
        tools.write("new.txt", "x")
    assert not (tmp_path / "new.txt").exists()


# Saving


def test_a_full_disk_keeps_the_old_file(tmp_path, monkeypatch):
    folder = tmp_path / "full"
    folder.mkdir()
    file = folder / "a.txt"
    file.write_text("old")

    def full(handle):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError):
        replace_file(file, "new")
    assert file.read_text() == "old" and os.listdir(folder) == ["a.txt"]


def test_a_swap_keeps_the_rights_and_both_names(tmp_path):
    script, one, two = tmp_path / "run.sh", tmp_path / "one", tmp_path / "two"
    script.write_text("old")
    script.chmod(0o755)
    replace_file(script, "new")
    assert script.read_text() == "new" and script.stat().st_mode & 0o777 == 0o755
    one.write_text("old")
    os.link(one, two)
    replace_file(one, "new")
    assert two.read_text() == "new"


# Two windows


def test_one_window_for_each_chat(monkeypatch, project, capsys):  # noqa: F811
    program(monkeypatch, says("a"), ["-p", "one"])
    file = saved_sessions(".")[0]
    window = Session.open(file)
    with pytest.raises(HarnessError, match="another window"):
        Session.open(file)
    assert "another window" in program(monkeypatch, [], ["-c", "-p", "two"])[1]
    program(monkeypatch, says("b"), typed=["mine", "/resume 2"])
    assert "another window" in capsys.readouterr().out
    window.release()
    assert program(monkeypatch, says("c"), ["-r", file.stem, "-p", "two"])[1] == 0


def test_a_new_chat_is_held_and_left_again(monkeypatch, project, capsys):  # noqa: F811
    held = []

    def typed():
        yield "one"
        try:
            Session.open(saved_sessions(".")[0])
        except HarnessError:
            held.append(True)
        yield "/new"
        Session.open(saved_sessions(".")[0]).release()

    program(monkeypatch, says("a"), typed=typed())
    assert held == [True]


# Limits


def dear(answer):
    """A reply that costs 30 cents."""
    answer.usage.to_dict = lambda: {"input_tokens": 1, "output_tokens": 1, "cost": 0.3}
    return answer


def test_a_chat_asks_before_it_costs_more(monkeypatch, project, capsys):  # noqa: F811
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    replies = [dear(reply(text(name))) for name in "abcdef"]
    typed = ["1", "2", "3", "yes", "4", "5", "no", "6", "no"]
    requests, _ = program(monkeypatch, replies, typed=typed)
    assert len(requests) == 4
    seen = capsys.readouterr()
    assert "This session cost $0.60" in seen.err and seen.out.count("did not want to spend more") == 2


def test_a_headless_run_stops_at_the_limit(monkeypatch, project, capsys):  # noqa: F811
    replies = [dear(look("app.py", str(n))) for n in range(9)]
    requests, code = program(monkeypatch, replies, ["-p", "x"])
    assert len(requests) == 2 and "--max-cost" in str(code)
    requests, code = program(monkeypatch, replies, ["-p", "x", "--max-cost", "1"])
    assert len(requests) == 4


def test_the_same_failure_stops_the_work(monkeypatch, project, capsys):  # noqa: F811
    requests, code = program(monkeypatch, [look("nope.py", str(n)) for n in range(9)], ["-p", "x"])
    assert len(requests) == 3 and "failed 3 times" in str(code)
    assert "Do not send it again" in words(requests[2]) and "Do not send it again" not in words(requests[1])
    requests, code = program(monkeypatch, [look("app.py", str(n)) for n in range(9)], ["-p", "x"])
    assert len(requests) == 6 and "same thing 6 times" in str(code)


def test_a_change_between_two_failures_counts(monkeypatch, project, capsys):  # noqa: F811
    replies = []
    for n in range(4):
        replies += [look("nope.py", f"r{n}"), write(f"n{n}.txt", "x", f"w{n}")]
    assert program(monkeypatch, [*replies, *says("done")], ["-p", "x"])[1] == 0


def only_plans():
    return reply(text(""), stop="max_tokens")


def test_a_model_that_only_plans_gets_a_push(monkeypatch, project, capsys):  # noqa: F811
    replies = [only_plans(), only_plans(), write("game.py", "x"), *says("done")]
    requests, code = program(monkeypatch, replies, ["-p", "make a game"])
    assert code == 0 and "Stop planning" in words(requests[1])
    requests, code = program(monkeypatch, [only_plans() for _ in range(9)], ["-p", "make a game"])
    assert len(requests) == 3 and code == 1


def test_calls_that_were_cut_off_are_not_failures(monkeypatch, project, capsys):  # noqa: F811
    replies = [reply(call(str(n), "write"), stop="max_tokens") for n in range(4)]
    assert program(monkeypatch, [*replies, *says("done")], ["-p", "x"])[1] == 0


# Errors


def test_rare_errors_do_not_close_the_chat(monkeypatch, project, capsys):  # noqa: F811
    requests, _ = program(monkeypatch, [ValueError("bad json"), *says("fine")], typed=["one", "two"])
    out = capsys.readouterr().out
    assert "was damaged (ValueError)" in out and "fine" in out and len(requests) == 2


def test_a_mistake_in_the_program(monkeypatch, project, capsys):  # noqa: F811
    monkeypatch.setattr(cli, "report", lambda agent: 1 / 0)
    program(monkeypatch, says("fine"), typed=["/context", "two"])
    out = capsys.readouterr().out
    assert "ZeroDivisionError" in out and "errors.log" in out and "fine" in out
    monkeypatch.setattr(cli, "run_typed", lambda *a, **k: 1 / 0)
    assert program(monkeypatch, [], ["-p", "x", "--json"])[1] == 1
    assert not json.loads(capsys.readouterr().out.splitlines()[-1])["ok"]


def test_the_folder_disappears(monkeypatch, project, capsys):  # noqa: F811
    def typed():
        yield "one"
        shutil.rmtree(project)
        yield "two"

    requests, _ = program(monkeypatch, says("a"), typed=typed())
    assert len(requests) == 1 and "does not exist any more" in capsys.readouterr().out


# Command words


@pytest.mark.parametrize(
    ("typed", "asked", "command"),
    [
        ("help", False, "/help"),
        ("New", False, "/new"),
        ("new", True, "new"),
        ("exit", True, "/exit"),
        ("resume 2", False, "/resume 2"),
        ("/ help", False, "/help"),
        ("/Model Haiku", False, "/model Haiku"),
        ("new file please", False, "new file please"),
        ("dream", False, "dream"),
        ("/Users/me/A.txt what is this", False, "/Users/me/A.txt what is this"),
    ],
)
def test_small_slips(typed, asked, command):
    assert cli.read_command(typed, asked) == command


def test_a_typing_error_gets_a_hint(monkeypatch, project, capsys):  # noqa: F811
    requests, _ = program(monkeypatch, says("a"), typed=["/sesions", "/resume2", "/xyzzy", "/tmp/a.txt read it"])
    out = capsys.readouterr().out
    assert "Did you mean /sessions?" in out and "Did you mean /resume?" in out and "Type /help" in out
    assert len(requests) == 1


def test_a_goal_names_its_files(monkeypatch, project, capsys):  # noqa: F811
    done = says("I did it. The file is there.\nGOAL DONE", "I looked.\nVERDICT: DONE")
    program(monkeypatch, [write("game.py", "x"), *done], typed=["/goal make a game"])
    assert "game.py" in capsys.readouterr().out.split("Files that the agent wrote")[1]
    done = says("I did it. The file is there.\nGOAL DONE", "I looked.\nVERDICT: DONE")
    program(monkeypatch, done, typed=["/goal make a game"])
    assert "The agent wrote no files" in capsys.readouterr().out


def test_one_long_dash_still_starts_the_check():
    assert read_goal(" make a game \u2014verify \u201cpytest -q\u201d")[1].verify == "pytest -q"


def test_a_long_pasted_line_is_not_cut():
    pty = pytest.importorskip("pty")
    code = "from my_harness import cli; print(); print('GOT', len(input('> ')))"
    child, screen = pty.fork()
    if child == 0:
        os.execv(sys.executable, [sys.executable, "-c", code])
    seen = b""
    while b"> " not in seen:
        seen += os.read(screen, 1000)
    for _ in range(12):
        os.write(screen, b"x" * 500)
        os.read(screen, 5000)
    os.write(screen, b"\n")
    try:
        while b"GOT" not in seen or not seen.endswith(b"\n"):
            seen += os.read(screen, 9000)
    except OSError:  # the program ended
        pass
    os.waitpid(child, 0)
    assert b"GOT 6000" in seen
