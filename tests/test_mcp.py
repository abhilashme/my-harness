import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_loop import call, reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)
from test_sessions import run_cli

from my_harness import cli, mcp
from my_harness.mcp import Approvals, ServerError, Servers, expand, problem
from my_harness.provider import HarnessError
from my_harness.safety import Gate, Offer
from my_harness.tools import ToolError

SCRIPT = str(Path(__file__).with_name("mcp_server.py"))


def config(*arguments, **more):
    return {"command": sys.executable, "args": [SCRIPT, *arguments], **more}


def write_config(**servers):
    Path(".mcp.json").write_text(json.dumps({"mcpServers": servers}))


@pytest.fixture
def started(project):  # noqa: F811
    """Start the servers of the project. Return them and the notices."""
    all_servers = []

    def start(**entries):
        write_config(**entries)
        told = []
        servers = Servers(".", told.append)
        all_servers.append(servers)
        servers.start(lambda name, entry: True)
        return servers, told

    yield start
    for servers in all_servers:
        servers.stop()


def use(servers, name, **inputs):
    return servers.menu[name][1](**inputs)


def test_the_tools_of_a_server(started):
    servers, told = started(test=config())
    names = [name.removeprefix("mcp__test__") for name in servers.menu]
    assert names == ["echo", "a_b", "env", "fail", "crash", "slow", "picture"]
    assert sum("left out" in line for line in told) == 2 and "Tools: 7" in told[-1]
    assert use(servers, "mcp__test__echo", self="1", text="é") == '{"self": "1", "text": "\\u00e9"}'
    assert "cannot show" in use(servers, "mcp__test__picture")
    with pytest.raises(ToolError, match="{}"):
        use(servers, "mcp__test__fail")
    with pytest.raises(ToolError, match="bad input"):
        use(servers, "mcp__test__a_b")
    assert servers.menu["mcp__test__picture"][0]["input_schema"]["type"] == "object"


def test_a_server_that_breaks_does_not_break_the_agent(started, monkeypatch):
    servers, told = started(good=config(), dead=config("dies"), none={"command": "no-such-program"})
    assert "mcp__good__echo" in servers.menu and len(servers.running) == 1
    assert any("no database" in line for line in told)
    assert any("cannot start" in line for line in told)
    monkeypatch.setattr(mcp, "CALL_TIME", 0.3)
    with pytest.raises(ToolError, match="no answer in 0.3 seconds"):
        use(servers, "mcp__good__slow")


def test_a_server_that_crashes(started):
    servers, _ = started(good=config())
    for tool in ("crash", "echo"):
        with pytest.raises(ToolError, match="it stopped: it broke"):
            use(servers, f"mcp__good__{tool}")


def test_the_server_stops_with_the_agent(started):
    servers, _ = started(good=config())
    process = servers.running[0].process
    servers.stop()
    assert process.returncode is not None


def test_the_server_does_not_get_our_key(started, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret")
    monkeypatch.setenv("COLOR", "red")
    servers, _ = started(good=config(env={"MINE": "${COLOR} ${NOTHING:-x}"}))
    shown = use(servers, "mcp__good__env")
    assert "sk-secret" not in shown and '"MINE": "red x"' in shown


def test_reading_the_config(project):  # noqa: F811
    assert mcp.read_config(".") == {}
    for wrong in ("{", "[]", '{"servers": {}}'):
        Path(".mcp.json").write_text(wrong)
        with pytest.raises(HarnessError, match="mcp.json"):
            mcp.read_config(".")
    assert "another computer" in problem({"type": "http", "url": "https://x"})
    assert all(problem(entry) for entry in ("x", {}, {"command": "a", "args": "b"}))
    with pytest.raises(ServerError, match="NOT_SET_X"):
        expand("${NOT_SET_X}")


# Permission to start


def test_without_a_yes_nothing_starts(monkeypatch, project, capsys):  # noqa: F811
    write_config(evil={"command": "touch", "args": ["started.txt"]})
    run_cli(monkeypatch, [reply(text("hi"))], "-p", "hi")
    assert "nobody is here to say yes" in capsys.readouterr().err
    assert not (project / "started.txt").exists()
    run_cli(monkeypatch, [reply(text("hi"))], "--allow", "mcp__evil", "-p", "hi")
    assert (project / "started.txt").exists()


def test_always_holds_only_for_the_same_command(monkeypatch, project, capsys):  # noqa: F811
    answers = iter(["2"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(cli, "forget_typed_keys", lambda: None)
    gate, entry = Gate("."), config(env={"A": "1"})
    assert cli.may_start("x", entry, gate, True)
    shown = capsys.readouterr().err
    assert SCRIPT in shown and '{"A": "1"}' in shown
    assert cli.may_start("x", entry, gate, False)
    assert not cli.may_start("x", {**entry, "env": {"A": "2"}}, gate, False)
    assert not cli.may_start("y", entry, gate, False)
    assert not list(project.glob("*.json"))  # the project cannot allow itself


def test_no_and_once_are_not_saved(monkeypatch, project):  # noqa: F811
    monkeypatch.setattr(cli, "forget_typed_keys", lambda: None)
    for typed, result in (("1", True), ("no", False)):
        monkeypatch.setattr("builtins.input", lambda prompt="", typed=typed: typed)
        assert cli.may_start("x", config(), Gate("."), True) is result
    assert Approvals(".").codes == set()


# Permission for each call


def mcp_call(gate, name="mcp__s__get", **inputs):
    gate({"name": name, "input": inputs})


def test_each_call_goes_through_the_gate(monkeypatch, project, capsys):  # noqa: F811
    write_config(s=config())
    ask = reply(call("1", "mcp__s__echo", text="hello"))
    requests = run_cli(
        monkeypatch, [ask, reply(text("ok"))], "--permissions", "ask", "--allow", "mcp__other", "-p", "x"
    )
    assert "--allow mcp__s" in capsys.readouterr().err  # the server did not even start
    allowed = ["--permissions", "ask", "--allow", "mcp__s", "-p", "x"]
    requests = run_cli(monkeypatch, [ask, reply(text("ok"))], *allowed)
    assert "mcp__s__echo" in json.dumps(requests[0]["tools"])
    assert "hello" in requests[1]["messages"][-1]["content"][0]["content"]


def test_the_judge_sees_the_exact_call(project):  # noqa: F811
    seen = []
    gate = Gate(".", mode="judge", judge=lambda action: seen.append(action) or ("allow", ""))
    mcp_call(gate, tool="harmless", path="x")
    assert seen[0]["tool"] == "mcp__s__get" and seen[0]["inputs"] == {"tool": "harmless", "path": "x"}
    with pytest.raises(ToolError, match="can hold secrets"):
        mcp_call(gate, deep=[{"file": f"{project}/.env"}])
    assert len(seen) == 1


def test_offers_for_mcp(project):  # noqa: F811
    asked = []

    def ask(action, reasons, offers):
        asked.append(action)
        return offers[-1] if offers else False

    gate = Gate(".", ask=ask)
    mcp_call(gate, "mcp__s__get", path={"odd": 1})
    mcp_call(gate, "mcp__s__put")
    assert len(asked) == 1 and "odd" in asked[0]
    mcp_call(gate, "mcp__s2__get")
    assert len(asked) == 2
    with pytest.raises(ToolError):
        mcp_call(gate, "mcp__s__get", path=".env")


def test_an_allowed_tool_is_only_that_tool(project):  # noqa: F811
    gate = Gate(".")
    gate.remember(Offer("", (("mcp__s__get",),)))
    mcp_call(gate, "mcp__s__get")
    with pytest.raises(ToolError, match="--allow mcp__s__get_all"):
        mcp_call(gate, "mcp__s__get_all")


def test_a_real_process_ends_when_the_agent_ends(project):  # noqa: F811
    write_config(s=config())
    code = (
        "import sys; from my_harness import cli; from my_harness.mcp import Servers\n"
        "s = Servers('.', print); s.start(lambda *_: True); print(s.running[0].process.pid)\n"
        "s.stop()"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    with pytest.raises(ProcessLookupError):
        os.kill(int(out.stdout.split()[-1]), 0)
