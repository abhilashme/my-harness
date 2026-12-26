import json
import sys
from itertools import chain

import pytest
from test_context import recording_agent
from test_loop import call, reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)

from my_harness import cli
from my_harness.sessions import saved_sessions


def program(monkeypatch, replies, arguments=(), typed=()):
    """Run the real program with a fake model. Return its requests and its exit code."""
    lines = chain(typed, ["/exit"])  # one by one, because typed can do something in between
    agent, requests = recording_agent(*replies)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    monkeypatch.setattr(cli, "forget_typed_keys", lambda: None)
    monkeypatch.setattr(cli, "start_key", lambda *_: agent.client)
    monkeypatch.setattr(sys, "argv", ["my-harness", *arguments])
    try:
        cli.main()
    except SystemExit as stop:
        return requests, stop.code
    return requests, 0


def says(*answers):
    return [reply(text(answer)) for answer in answers]


def words(request):
    return json.dumps(request["messages"])


def test_new_starts_empty_and_resume_goes_back(monkeypatch, project, capsys):  # noqa: F811
    typed = ["apples", "/new", "pears", "/sessions", "/resume 2", "more apples", "/resume 1", "more pears"]
    requests, _ = program(monkeypatch, says("a", "b", "c", "d"), typed=typed)
    assert "apples" not in words(requests[1])
    assert "apples" in words(requests[2]) and "pears" not in words(requests[2])
    assert "pears" in words(requests[3]) and "apples" not in words(requests[3])
    out = capsys.readouterr().out
    assert "1  " in out and out.index("pears  (this chat)") < out.index("apples\n")
    assert out.count("Continuing: ") == 2
    assert len(saved_sessions(".")) == 2


def test_numbers_belong_to_the_list_that_you_saw(monkeypatch, project, capsys):  # noqa: F811
    typed = ["one", "/new", "two", "/new", "/sessions", "three", "/resume 2", "again"]
    requests, _ = program(monkeypatch, says("a", "b", "c", "d"), typed=typed)
    assert '"one' in words(requests[3]) and "three" not in words(requests[3])


def test_resume_without_a_number_asks(monkeypatch, project, capsys):  # noqa: F811
    typed = ["/resume", "one", "/new", "/resume", "", "two", "/resume", "2", "again", "/resume 9", "/resume 1"]
    requests, _ = program(monkeypatch, says("a", "b", "c"), typed=typed)
    assert "one" not in words(requests[1]) and "one" in words(requests[2])
    out = capsys.readouterr().out
    assert "No saved chats" in out and "There is no chat '9'" in out


def test_a_damaged_chat_changes_nothing(monkeypatch, project, capsys):  # noqa: F811
    program(monkeypatch, says("a"), ["-p", "broken"])
    saved_sessions(".")[0].write_text("{}\n")
    requests, _ = program(monkeypatch, says("b", "c"), typed=["good", "/resume 2", "still"])
    assert "good" in words(requests[1]) and "damaged" in capsys.readouterr().out


def test_a_chat_keeps_its_model_and_its_log(monkeypatch, project, capsys):  # noqa: F811
    program(monkeypatch, says("a"), ["--model", "x/old", "-p", "first"])
    requests, _ = program(monkeypatch, says("b", "c"), typed=["second", "/resume 2", "third"])
    assert requests[1]["model"] == "x/old"
    newest, other = (file.read_text() for file in saved_sessions("."))
    assert "third" in newest and "first" in newest and '"call"' in newest
    assert "third" not in other


def test_new_reads_the_instructions_again(monkeypatch, project, capsys):  # noqa: F811
    seen = iter(["one", "/new", "two"])

    def typed():
        yield next(seen)
        (project / "AGENTS.md").write_text("Speak French")
        yield from seen

    requests, _ = program(monkeypatch, says("a", "b"), typed=typed())
    assert "Speak French" in requests[1]["system"]


# Exit codes


def test_the_turn_limit_gives_an_error_code(monkeypatch, project, capsys):  # noqa: F811
    look = reply(call("1", "read", path="app.py"))
    requests, code = program(monkeypatch, [look] * 9, ["-p", "x", "--max-turns", "2"])
    assert len(requests) == 2 and "limit of 2 turns" in str(code)  # Python turns a text into code 1
    _, code = program(monkeypatch, [look] * 9, ["-p", "x", "--max-turns", "1", "--json"])
    line = json.loads(capsys.readouterr().out)
    assert code == 1 and not line["ok"] and "limit of 1 turn," in line["error"]


@pytest.mark.parametrize(
    ("last", "code", "words"),
    [
        (reply(text("done")), 0, ""),
        (reply(text("half of"), stop="max_tokens"), 1, "length limit"),
        (reply(text("")), 1, "empty answer"),
        (reply(text("I tried.\n\n**NOT FINISHED:** rm was refused.")), 1, "rm was refused"),
        (reply(text("The task list says NOT FINISHED for two rows.")), 0, ""),
    ],
)
def test_exit_codes(monkeypatch, project, capsys, last, code, words):  # noqa: F811
    assert program(monkeypatch, [last], ["-p", "x"])[1] == code
    assert words in capsys.readouterr().err


def test_refused_actions_are_counted(monkeypatch, project, capsys):  # noqa: F811
    replies = [reply(call("1", "bash", command="rm app.py")), reply(text("I could not"))]
    _, code = program(monkeypatch, replies, ["-p", "x", "--permissions", "ask", "--json"])
    line = json.loads(capsys.readouterr().out)
    assert code == 0 and line["refused"] == 1


def test_ctrl_c_has_its_own_code(monkeypatch, project, capsys):  # noqa: F811
    assert program(monkeypatch, [KeyboardInterrupt()], ["-p", "x"])[1] == 130
