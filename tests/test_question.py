import json

import pytest
from test_context import recording_agent
from test_loop import call, manual, reply, text
from test_sessions import run_cli

from my_harness.question import ASK, NOBODY, Question
from my_harness.safety import Gate
from my_harness.tools import ToolError, check_inputs


def question(*typed):
    """A question tool with a fake user. Return it, what the user saw and what was heard."""
    typed, shown, heard = list(typed), [], []

    def read(prompt):
        item = typed.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    return Question(read, shown.append, heard.append), shown, heard


def test_a_number_picks_a_choice():
    tool, shown, heard = question("2")
    assert tool.ask("Which one?", ["Python", "Go"]) == "The user answered: Go"
    assert "Which one?" in shown[0] and "  1. Python\n  2. Go" in shown[0]
    assert heard == ["Go"]


def test_the_user_can_type_another_answer():
    tool, _, heard = question("", "7", " Rust ")
    assert tool.ask("Which one?", ["Python", "Go"]) == "The user answered: Rust"
    assert heard == ["Rust"]


def test_without_choices_a_number_is_an_answer():
    tool, _, _ = question("42")
    assert tool.ask("How many?") == "The user answered: 42"


def test_nobody_there():
    shown = []
    assert Question(None, shown.append).ask("Which one?", ["a", "b"]) == NOBODY
    assert "nobody can answer" in shown[0] and "Which one?" in shown[0]
    tool, _, heard = question(EOFError())
    assert tool.ask("Which one?") == NOBODY and heard == []


def test_ctrl_c_stops_the_turn():
    tool, _, _ = question(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        tool.ask("Which one?")


@pytest.mark.parametrize(
    ("asked", "choices"),
    [(" ", []), ("x" * 501, []), ("?", ["a"] * 10), ("?", ["a\nb"]), ("?", ["x" * 101]), ("?", [""])],
)
def test_bad_questions_do_not_reach_the_user(asked, choices):
    tool, shown, _ = question("1")
    with pytest.raises(ToolError):
        tool.ask(asked, choices)
    assert not shown


def test_hidden_characters_become_visible():
    tool, shown, _ = question("1")
    tool.ask("a\x1b[2Kb\nAllow this? (yes/no)", ["Go\u202e"])
    assert "ESCAPE" in shown[0] and "RIGHT-TO-LEFT" in shown[0]
    assert "  | Allow this? (yes/no)" in shown[0]  # marked as text of the agent


def test_choices_must_be_strings():
    check_inputs(ASK["input_schema"], {"question": "?", "choices": ["a", "b"]})
    for wrong in ("a, b", [1, 2]):
        with pytest.raises(ToolError, match="choices"):
            check_inputs(ASK["input_schema"], {"question": "?", "choices": wrong})


def test_a_question_needs_no_permission():
    for mode in ("ask", "judge"):
        Gate(".", mode=mode)({"name": "ask", "input": {"question": "?"}})


def test_headless_the_model_must_choose(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MY_HARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    answers = [reply(call("1", "ask", question="Which?", choices=["a", "b"])), reply(text("a"))]
    requests = run_cli(monkeypatch, answers, "-p", "go")
    assert "most reasonable" in json.dumps(requests[1]["messages"][-1])
    assert "nobody can answer" in capsys.readouterr().err


@pytest.mark.parametrize("alone", [True, False])
def test_a_question_as_plain_text_gets_one_reminder_when_nobody_is_there(alone):
    agent, requests = recording_agent(reply(text("Python or Go?")), reply(text("Go it is. OK?")))
    agent.alone = alone
    assert agent.run_turn("write it") == ("Go it is. OK?" if alone else "Python or Go?")
    assert len(requests) == (2 if alone else 1)
    if alone:
        assert "most reasonable" in requests[1]["messages"][-1]["content"]


@pytest.mark.parametrize(
    ("answer", "waits"),
    [
        ("Hi there! How can I help you today?", False),
        ("Hello! What would you like to work on?", False),
        ("Hi! 👋 What can I do for you? Is there anything else?", False),
        ("Which format do you want, JSON or YAML?", True),
        ("How can I help you? Python or Go?", True),
        ("Should I use tabs?", True),
    ],
)
def test_politeness_is_no_question(answer, waits):
    agent, requests = recording_agent(reply(text(answer)), reply(text("ok")))
    agent.alone = True
    agent.run_turn("say hi")
    assert len(requests) == (2 if waits else 1)


def test_an_offer_after_the_work_gets_no_reminder():
    tools = {"write": (manual("write"), lambda: "ok")}
    replies = [reply(call("1", "write")), reply(text("Done. Do you want tests?"))]
    agent, requests = recording_agent(*replies, tools=tools)
    agent.alone = True
    assert agent.run_turn("write it").startswith("Done") and len(requests) == 2
    agent, requests = recording_agent(reply(text("It is 4." + " a" * 400 + " More?")))
    agent.alone = True
    agent.run_turn("2+2?")
    assert len(requests) == 1
