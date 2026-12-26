import json
import stat
import sys

import pytest
from test_context import recording_agent
from test_loop import call, manual, reply, text

from my_harness import cli
from my_harness.provider import HarnessError
from my_harness.sessions import Session, describe, saved_sessions


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_HARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)



@pytest.fixture(autouse=True)
def no_lock(monkeypatch):
    """These tests play a crash and the next start in one process. A real crash frees the lock."""
    monkeypatch.setattr("my_harness.sessions.fcntl", None)

def start(*replies, tools=None, session=None):
    agent, requests = recording_agent(*replies, tools=tools)
    agent.session = session or Session.new(".", "first", "Be brief.", "")
    if session:
        agent.resume("[news]")
    return agent, requests


def reopen():
    return Session.load(saved_sessions(".")[0])


def test_a_chat_continues_with_the_same_beginning():
    tools = {"ok": (manual("ok"), lambda: "done")}
    agent, before = start(reply(call("1", "ok")), reply(text("a")), tools=tools)
    agent.run_turn("one")
    assert reopen().messages == agent.messages
    again, after = start(reply(text("b")), tools=tools, session=reopen())
    again.run_turn("two")
    sent = after[0]["messages"]
    assert sent[: len(before[-1]["messages"])] == before[-1]["messages"]
    assert sent[-1]["content"] == "[news]\n\ntwo"
    assert reopen().messages == again.messages


def test_a_crash_during_a_tool_is_answered():
    def crash():
        raise SystemExit  # stands in for a crash: we then read only what the file held

    tools = {"crash": (manual("crash"), crash)}
    agent, _ = start(reply(call("1", "crash")), tools=tools)
    file = agent.session.path
    with pytest.raises(SystemExit):
        agent.run_turn("go")
    # Lines: about, typed words, task, usage, call, result, note. Cut the file inside the result.
    lines = file.read_text().splitlines(keepends=True)
    file.write_text("".join(lines[:5]) + lines[5][:20])
    before = file.read_bytes()
    again, requests = start(reply(text("ok")), session=reopen())
    again.run_turn("continue")
    answer = requests[0]["messages"][2]["content"][0]
    assert answer["tool_use_id"] == "1" and answer["content"].startswith("Not run")
    assert file.read_bytes().startswith(before)  # only added, never rewritten
    assert reopen().messages == again.messages


def test_each_call_logs_its_tokens():
    agent, _ = start(reply(text("a")), reply(text("b")))
    agent.run_turn("one")
    agent.run_turn("two")
    lines = [json.loads(line) for line in agent.session.path.read_text().splitlines()]
    usage = {"usage": {"sent": 1, "cached": 0, "written": 0, "received": 1}, "model": "first"}
    assert [line for line in lines if "usage" in line] == [usage, usage]
    assert start(session=reopen())[0].used == 2


def test_a_dropped_turn_does_not_come_back():
    agent, _ = start(reply(text("a")), KeyboardInterrupt())
    agent.run_turn("one")
    with pytest.raises(KeyboardInterrupt):
        agent.run_turn("two")
    assert reopen().messages == agent.messages and len(agent.messages) == 2


def test_news_is_sent_again_when_its_turn_was_dropped():
    agent, _ = start(reply(text("a")))
    agent.run_turn("one")
    again, requests = start(KeyboardInterrupt(), reply(text("b")), session=reopen())
    with pytest.raises(KeyboardInterrupt):
        again.run_turn("two")
    again.run_turn("three")
    assert requests[-1]["messages"][-1]["content"].startswith("[news]")


def test_the_last_model_is_remembered():
    agent, _ = start(reply(text("a")))
    agent.model = "second"
    agent.run_turn("one")
    assert reopen().model == "second"


def test_only_the_user_can_read_the_file():
    agent, _ = start(reply(text("a")))
    assert not agent.session.path.exists()  # no file for an empty chat
    agent.run_turn("my title")
    assert stat.S_IMODE(agent.session.path.stat().st_mode) == 0o600
    assert describe(agent.session.path).endswith("my title")


def test_chats_belong_to_one_folder(tmp_path, monkeypatch):
    agent, _ = start(reply(text("a")))
    agent.run_turn("one")
    (tmp_path / "other").mkdir()
    monkeypatch.chdir(tmp_path / "other")
    assert saved_sessions(".") == []


def test_damaged_file_gives_a_clear_message(tmp_path):
    (tmp_path / "x.jsonl").write_text("not a chat\n")
    with pytest.raises(HarnessError, match="damaged"):
        Session.load(tmp_path / "x.jsonl")


def run_cli(monkeypatch, agent_replies, *arguments):
    """Run the real program with a fake model. Return the requests that it sent."""
    agent, requests = recording_agent(*agent_replies)
    monkeypatch.setattr(cli, "start_key", lambda *_: agent.client)
    monkeypatch.setattr(sys, "argv", ["my-harness", *arguments])
    cli.main()
    return requests


def test_command_line(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit, match="No saved chats"):
        run_cli(monkeypatch, [], "-c", "-p", "x")
    run_cli(monkeypatch, [reply(text("a"))], "--model", "x/special", "-p", "one")
    (tmp_path / "AGENTS.md").write_text("Speak French")
    sent = run_cli(monkeypatch, [reply(text("b"))], "-c", "-p", "two")[0]
    assert sent["model"] == "x/special" and "French" not in sent["system"]
    assert "Speak French" in sent["messages"][-1]["content"]
    with pytest.raises(SystemExit, match="give -r the ID"):
        run_cli(monkeypatch, [], "-r", "-p", "x")
    assert len(saved_sessions(".")) == 1
    lines = iter(["1", "three", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    sent = run_cli(monkeypatch, [reply(text("c"))], "-r")[0]
    assert len(sent["messages"]) == 5
    assert "Chat saved" in capsys.readouterr().out
