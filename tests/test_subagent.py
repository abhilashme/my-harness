import json

import pytest
from test_context import recording_agent
from test_loop import call, reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)
from test_sessions import run_cli

from my_harness.provider import HarnessError
from my_harness.sessions import project_folder, saved_sessions
from my_harness.subagent import Subagents, read_only
from my_harness.tools import ToolError


def helpers(*replies):
    main, requests = recording_agent(*replies)
    main.messages = [{"role": "user", "content": "MAIN-SECRET-TALK"}]
    quiet = lambda *_: None  # noqa: E731
    return Subagents(".", lambda: main, quiet, quiet, quiet), main, requests


def test_it_starts_empty_and_returns_only_the_answer():
    replies = [
        reply(text("LOUD-THOUGHT"), call("1", "bash", command="wc -l *.py")),
        reply(text("app.py has 1 line.")),
    ]
    tool, main, requests = helpers(*replies)
    assert tool.run("Count the lines of app.py") == "app.py has 1 line."
    assert requests[0]["messages"] == [{"role": "user", "content": "Count the lines of app.py"}]
    assert "MAIN-SECRET-TALK" not in json.dumps(requests)
    assert {manual["name"] for manual in requests[0]["tools"]} == {"read", "find", "bash"}
    assert "app.py" in requests[1]["messages"][-1]["content"][0]["content"]
    assert len(main.messages) == 1  # the main conversation did not grow


@pytest.mark.parametrize(
    "wrong",
    [
        call("1", "write", path="new.txt", content="x"),
        call("1", "bash", command="echo x > new.txt"),
        call("1", "bash", command="touch new.txt"),
        call("1", "bash", command="python app.py"),
        call("1", "read", path=".env"),
        call("1", "read", path="../outside.txt"),
        call("1", "subagent", task="write new.txt"),
    ],
)
def test_it_can_only_read(project, wrong):  # noqa: F811
    tool, _, requests = helpers(reply(wrong), reply(text("I can only read.")))
    tool.run("Write new.txt")
    answer = requests[1]["messages"][-1]["content"][0]
    assert answer["is_error"] and "hunter2" not in answer["content"]
    assert not (project / "new.txt").exists()


def test_no_mode_and_no_rule_gives_it_more_rights(project, monkeypatch, capsys):  # noqa: F811
    answers = [
        reply(call("1", "subagent", task="Delete app.py")),
        reply(call("2", "bash", command="rm app.py")),
        reply(text("Not deleted.")),
        reply(text("The subagent could not do it.")),
    ]
    arguments = ["--permissions", "all", "--allow", "rm", "-p", "go"]
    requests = run_cli(monkeypatch, answers, *arguments)
    assert (project / "app.py").exists()
    assert "can only read" in requests[2]["messages"][-1]["content"][0]["content"]
    assert requests[3]["messages"][-1]["content"][0]["content"] == "Not deleted."
    assert "subagent -> bash" in capsys.readouterr().err
    # Each has its own log, and -c finds only the main chat.
    logs = list(project_folder("subagents", ".").glob("*.jsonl"))
    assert len(logs) == 1 and len(saved_sessions(".")) == 1
    about = json.loads(logs[0].read_text().splitlines()[0])
    assert about["title"] == "Delete app.py" and about["main_chat"] == saved_sessions(".")[0].stem


@pytest.mark.parametrize("end", [HarnessError("busy"), reply(text(" "))])
def test_a_failure_is_an_error_for_the_main_agent(end):
    tool, _, _ = helpers(end)
    with pytest.raises(ToolError, match="subagent"):
        tool.run("x")
    with pytest.raises(ToolError, match="empty"):
        tool.run(" ")


def test_ctrl_c_stops_both():
    tool, _, _ = helpers(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        tool.run("x")


def test_the_gate_has_no_yes():
    with pytest.raises(ToolError, match="can only read"):
        read_only(".")({"name": "bash", "input": {"command": "rm app.py"}})


def test_a_refused_count_gets_the_right_command():
    for command, helped in {"ls | xargs wc -l": True, "rm app.py": False}.items():
        with pytest.raises(ToolError) as error:
            read_only(".")({"name": "bash", "input": {"command": command}})
        assert ("wc -l src/*.py" in str(error.value)) == helped
