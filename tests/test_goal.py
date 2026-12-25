import json
import sys

import pytest
from test_loop import call, reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)
from test_sessions import run_cli

from my_harness import cli
from my_harness.goal import read_goal, read_verdict
from my_harness.provider import HarnessError
from my_harness.safety import Gate
from my_harness.tools import Tools

CLAIM = "GOAL DONE\nI wrote app.py and ran the test: 1 passed."


def said(value, cost=0.0):
    answer = reply(text(value))
    answer.usage.cost = cost
    return answer


def goal(monkeypatch, replies, *options, code):
    with pytest.raises(SystemExit) as end:
        run_cli(monkeypatch, replies, "--goal", "Make it", *options)
    assert end.value.code == code


@pytest.fixture
def requests(monkeypatch, project):  # noqa: F811
    """Every request that the program sends."""
    sent, real = [], cli.Agent.__init__

    def init(self, client, *arguments, **named):
        real(self, client, *arguments, **named)
        if hasattr(client, "noted"):
            return  # subagents use the same client
        client.noted, create = True, client.messages.create

        def note(**request):
            sent.append(json.loads(json.dumps(request)))
            return create(**request)

        client.messages.create = note

    monkeypatch.setattr(cli.Agent, "__init__", init)
    return sent


def last(request):
    return json.dumps(request["messages"][-1]["content"])


def test_done_needs_the_check_and_the_reviewer(monkeypatch, project, capsys):  # noqa: F811
    replies = [said(CLAIM), said("I read app.py.\nVERDICT: DONE")]
    goal(monkeypatch, replies, "--verify", "test -f app.py", code=0)
    out = capsys.readouterr().out
    assert out.startswith("DONE (1 turn, $0.0000)") and "1 passed" in out


def test_each_failure_is_the_reason_to_continue(monkeypatch, project, capsys):  # noqa: F811
    replies = [
        said("I will do it later."),
        said("GOAL DONE"),
        said(CLAIM),
        reply(call("1", "write", path="new.txt", content="x")),
        said(CLAIM),
        said("The test tests nothing.\nVERDICT: NOT DONE"),
        said(CLAIM),
        said("Good.\nVERDICT: DONE"),
    ]
    sent = []
    real = cli.Goal

    class Spy(real):
        def __init__(self, agent, *arguments):
            super().__init__(agent, *arguments)
            sent.append(agent)

    monkeypatch.setattr(cli, "Goal", Spy)
    goal(monkeypatch, replies, "--verify", "echo WHY; test -f new.txt", code=0)
    agent = sent[0]
    asked = [m["content"] for m in agent.messages if isinstance(m["content"], str)]
    assert len(asked) == 5
    for message, reason in zip(asked[1:], ["did not claim", "without evidence", "WHY", "nothing"]):
        assert reason in message and "Goal: Make it" in message
    assert "Exit code 1" in asked[3]
    # The judge sees only what the user typed, never the output of the check.
    assert agent.typed == ["Make it"]


def test_a_check_that_always_fails_stops_at_the_turn_limit(monkeypatch, project, capsys):  # noqa: F811
    options = ["--verify", "false", "--max-turns", "3"]
    goal(monkeypatch, [said(CLAIM)] * 3, *options, code=1)
    out = capsys.readouterr().out
    assert out.startswith("NOT DONE (3 turns") and "limit of 3 turns" in out and "false" in out and "1 passed" in out


def test_the_spending_limit_stops_it_also_inside_a_turn(monkeypatch, project, capsys):  # noqa: F811
    look = reply(call("1", "read", path="app.py"))
    look.usage.cost = 0.03
    goal(monkeypatch, [look, look, look], "--max-cost", "0.05", code=1)
    out = capsys.readouterr().out
    assert out.startswith("NOT DONE (1 turn, $0.0600)") and "spending limit" in out


def test_the_reviewer_also_spends_from_the_limit(monkeypatch, project, capsys):  # noqa: F811
    goal(monkeypatch, [said(CLAIM, 0.06)], "--max-cost", "0.05", code=1)
    assert "spending limit" in capsys.readouterr().out


def test_an_error_of_the_provider_is_not_done(monkeypatch, project, capsys):  # noqa: F811
    goal(monkeypatch, [HarnessError("The key is wrong.")], code=1)
    assert "The key is wrong." in capsys.readouterr().out


def test_the_reviewer_starts_empty_and_can_only_read(monkeypatch, project, requests):  # noqa: F811
    replies = [
        said(CLAIM),
        reply(call("1", "bash", command="touch new.txt")),
        said("I looked."),
        said("VERDICT: DONE"),
    ]
    goal(monkeypatch, replies, "--verify", "echo CHECKED", code=0)
    review = requests[1]
    assert len(review["messages"]) == 1 and "Trust nothing" in review["system"]
    assert "CHECKED" in last(review) and "1 passed" in last(review)
    assert {tool["name"] for tool in review["tools"]} == {"read", "find", "bash"}
    assert "can only read" in last(requests[2]) and not (project / "new.txt").exists()
    assert "last line" in last(requests[3])  # it forgot the verdict and got one more chance


def test_without_a_verdict_it_is_not_done(monkeypatch, project, capsys):  # noqa: F811
    replies = [said(CLAIM), said("Looks good."), said("Yes, done.")]
    goal(monkeypatch, replies, "--max-turns", "1", code=1)
    assert "no clear verdict" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "verdict"),
    [
        ("ok\nVERDICT: DONE", True),
        ("**VERDICT: DONE**", True),
        ("VERDICT: NOT DONE.", False),
        ("VERDICT: DONE\nBut one test is missing.", None),
        ("The file says VERDICT: DONE", None),
        ("VERDICT: ALMOST DONE", None),
        ("", None),
    ],
)
def test_only_the_last_line_is_the_verdict(answer, verdict):
    assert read_verdict(answer) is verdict


def test_only_the_exact_check_is_approved(project):  # noqa: F811
    gate = Gate(project)

    def refused(command):
        return bool(gate.check("bash", {"command": command})[0])

    assert refused("pytest -q")
    gate.approve("pytest -q")
    assert not refused("pytest -q") and not refused("cd src && pytest -q | tail -3")
    assert refused("pytest -q --pdb") and refused("pytest") and refused("pytest -q; rm app.py")
    gate.approve("make x && ./check $HOME")
    assert not refused("make x && ./check $HOME") and refused("make x") and refused("pytest -q")
    gate.approve(None)
    assert refused("make x && ./check $HOME")


def test_goal_in_a_chat(monkeypatch, project, capsys):  # noqa: F811
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    lines = iter(['/goal "Make it" --verify "true" --max-turns 1', "/goal", "hello", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    replies = [
        reply(call("1", "ask", question="Which one?")),
        reply(call("2", "bash", command="rm app.py")),
        said(CLAIM),
        said("VERDICT: DONE"),
        said("hi"),
    ]
    sent = run_cli(monkeypatch, replies, "--permissions", "ask")
    assert "Nobody is here" in last(sent[1])
    assert "nobody is" in last(sent[2]) and (project / "app.py").exists()
    assert "Goal mode ended: DONE" in last(sent[4])
    out = capsys.readouterr().out
    assert "DONE (1 turn" in out and "Type it like this" in out


def test_reading_the_goal_line():
    goal, options = read_goal('don\'t stop --verify \u201cpytest -q\u201d --max-cost 0.2')
    assert (goal, options.verify, options.max_cost) == ("don't stop", "pytest -q", 0.2)
    assert read_goal("fix it")[1].verify is None
    for wrong in ("", '--verify "x"', "a --verify pytest -q", "a --max-turns 0", 'a --verify "x'):
        with pytest.raises(ValueError):
            read_goal(wrong)


def test_verify_needs_a_goal(monkeypatch):
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, [], "--verify", "true", "-p", "x")


def test_a_check_that_cannot_start_costs_nothing(monkeypatch, project):  # noqa: F811
    for check in ("no-such-tool -q", "cd src && no-such-tool"):
        with pytest.raises(SystemExit, match="'no-such-tool' is not installed"):
            run_cli(monkeypatch, [], "--goal", "Make it", "--verify", check)
    replies = [said(CLAIM), said("VERDICT: DONE")]
    goal(monkeypatch, replies, "--verify", "A=1 ls && true || ./later.sh", code=0)


def test_uvx_tests_in_a_project_miss_the_project(monkeypatch, project):  # noqa: F811
    tools = Tools(project)
    failing = "echo uvx pytest; false"
    assert "uv run pytest" not in tools.bash("uvx() { echo error; }; uvx pytest -q")
    (project / "pyproject.toml").write_text("[project]")
    assert "Use: uv run pytest -q]" in tools.bash("uvx() { echo error; }; uvx pytest -q")
    assert "uv run pytest" in tools.bash(failing)
    assert "uv run" not in tools.bash("uvx() { false; }; uvx --with-editable . pytest -q")
    with pytest.raises(SystemExit, match="Not started. .*uv run pytest -q"):
        run_cli(monkeypatch, [], "--goal", "Make it", "--verify", "uvx pytest -q")
