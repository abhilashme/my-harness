import sys
from types import SimpleNamespace

import anthropic
import pytest
from anthropic._models import construct_type
from anthropic.types import Message
from test_context import recording_agent
from test_loop import call, manual, reply, text

from my_harness import cli
from my_harness.sessions import Session, saved_sessions

BLOCK = {"type": "compaction", "content": "They like 42.", "signature": "abc"}
BIG = {"big": (manual("big"), lambda: "x" * 40_000)}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_HARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


def agent_at(limit, *replies, model="first", tools=BIG):
    if replies and hasattr(replies[0], "usage"):
        replies[0].usage.input_tokens = 100  # a realistic number of tokens per character
    agent, requests = recording_agent(*replies, tools=tools)
    agent.model = agent.told_model = model
    agent.limit = limit
    agent.session = Session.new(".", model, "Be brief.", "")
    return agent, requests


def server_summary():
    """Read the answer as the Anthropic library does. It accepts blocks that it does not know."""
    steps = [{"type": "compaction", "input_tokens": 70, "output_tokens": 5}]
    return construct_type(
        type_=Message,
        value={
            "id": "m", "type": "message", "role": "assistant", "model": "fake",
            "content": [BLOCK], "stop_reason": "compaction",
            "usage": {"input_tokens": 0, "output_tokens": 0, "iterations": steps},
        },
    )


def refused():
    response = SimpleNamespace(status_code=400, headers={}, request=None)
    return anthropic.BadRequestError("compaction is not supported", response=response, body=None)


def check_pairs(messages):
    """Every tool call is followed by its result, and every result has its call."""
    for before, message in zip([None, *messages], [*messages, None]):
        asked = [b["id"] for b in blocks(before, "assistant") if b["type"] == "tool_use"]
        given = [b["tool_use_id"] for b in blocks(message, "user") if b["type"] == "tool_result"]
        assert asked == given


def blocks(message, role):
    if not message or message["role"] != role or isinstance(message["content"], str):
        return []
    return message["content"]


def test_a_long_task_is_summarized_and_still_answered():
    agent, requests = agent_at(
        3000, reply(call("1", "big")), reply(text("They like 42.")), reply(text("42"))
    )
    assert agent.run_turn("Which number?") == "42"
    for request in requests:
        check_pairs(request["messages"])
    assert "Write a summary" in requests[1]["messages"][-1]["content"]
    assert requests[1]["tool_choice"] == {"type": "none"}
    summary, task = requests[2]["messages"]
    assert "They like 42." in summary["content"] and "Which number?" in task["content"]
    assert not task["content"].endswith("Which number?")


def test_a_tiny_limit_does_not_make_the_agent_run_in_circles():
    again = [reply(call(str(n), "big")) for n in range(2, 5)]
    agent, requests = agent_at(
        3000, reply(call("1", "big")), reply(text("They like 42.")), *again, reply(text("42"))
    )
    agent.client.get = lambda path, cast_to: {"data": {"endpoints": [{"context_length": 10**6}]}}
    assert agent.run_turn("Which number?") == "42"
    assert agent.compactions == 1


def test_with_the_normal_limit_nothing_is_summarized():
    agent, requests = agent_at(None, reply(call("1", "big")), reply(text("42")))
    agent.client.get = lambda path, cast_to: {"data": {"endpoints": [{"context_length": 10**6}]}}
    agent.run_turn("Which number?")
    assert len(requests) == 2 and agent.compactions == 0


def test_the_log_keeps_everything_and_continues_from_the_summary():
    agent, _ = agent_at(
        3000, reply(call("1", "big")), reply(text("They like 42.")), reply(text("42"))
    )
    agent.run_turn("Which number?")
    session = Session.load(saved_sessions(".")[0])
    assert session.messages == agent.messages and len(session.messages) == 3
    assert "x" * 40_000 in session.path.read_text()


def test_claude_writes_the_summary_on_the_server():
    agent, requests = agent_at(
        None, reply(text("ok")), server_summary(), reply(text("42")), model="anthropic/claude-x"
    )
    agent.run_turn("I like 42")
    shown = []
    agent.show_usage = shown.append
    assert agent.compact()
    assert shown == [{"sent": 70, "cached": 0, "written": 0, "received": 5}]
    agent.run_turn("Which number?")
    assert requests[1]["extra_body"] == {"compaction": {"type": "summarize"}}
    assert requests[2]["messages"][0] == {"role": "assistant", "content": [BLOCK]}
    assert "compact" in requests[2]["extra_headers"]["anthropic-beta"]


def test_a_refused_server_summary_becomes_a_normal_one():
    agent, _ = agent_at(
        None, reply(text("ok")), refused(), reply(text("They like 42.")),
        model="anthropic/claude-x",
    )
    agent.run_turn("I like 42")
    assert agent.compact()
    assert "They like 42." in agent.messages[0]["content"]


def test_another_model_gets_the_summary_as_text():
    agent, requests = agent_at(
        None, reply(text("ok")), server_summary(), reply(text("42")), model="anthropic/claude-x"
    )
    agent.run_turn("I like 42")
    agent.compact()
    agent.model = "other"
    agent.run_turn("Which number?")
    assert "They like 42." in requests[2]["messages"][0]["content"]
    assert "extra_headers" not in requests[2]
    assert Session.load(agent.session.path).messages == agent.messages


@pytest.mark.parametrize(
    "bad", [reply(text("half"), stop="max_tokens"), reply(call("9", "big"), stop="tool_use")]
)
def test_a_failed_summary_changes_nothing(bad):
    agent, _ = agent_at(3000, reply(call("1", "big")), bad, reply(text("42")))
    assert agent.run_turn("Which number?") == "42"
    assert agent.compactions == 0 and len(agent.messages) == 4


def test_ctrl_c_during_the_summary_keeps_the_chat():
    agent, _ = agent_at(3000, reply(call("1", "big")), KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        agent.run_turn("Which number?")
    check_pairs(agent.messages)
    assert Session.load(agent.session.path).messages == agent.messages


def test_an_error_after_the_summary_keeps_the_summary():
    agent, _ = agent_at(
        3000, reply(call("1", "big")), reply(text("They like 42.")), KeyboardInterrupt()
    )
    with pytest.raises(KeyboardInterrupt):
        agent.run_turn("Which number?")
    assert "They like 42." in agent.messages[0]["content"]
    assert "stopped" in agent.messages[-1]["content"]


def test_default_limit_follows_the_window(monkeypatch):
    agent, _ = agent_at(None)
    agent.client.get = lambda path, cast_to: {"data": {"endpoints": [{"context_length": 40_000}]}}
    assert agent.current_limit() == 30_000
    agent.model = "large"
    agent.client.get = lambda path, cast_to: {"data": {"endpoints": [{"context_length": 10**6}]}}
    assert agent.current_limit() == 100_000


def test_command(monkeypatch, capsys):
    agent, requests = agent_at(None, reply(text("ok")), reply(text("They like 42.")))
    monkeypatch.setattr(cli, "start_key", lambda *_: agent.client)
    monkeypatch.setattr(sys, "argv", ["my-harness", "--model", "x/fake"])
    lines = iter(["/compact", "I like 42", "/compact", "/compact", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    cli.main()
    shown = capsys.readouterr()
    assert shown.out.count("nothing new to summarize") == 2 and "Summary done" in shown.err
    assert len(requests) == 2


def test_limit_changes_in_chat(capsys):
    agent, _ = agent_at(None)
    agent.client.get = lambda path, cast_to: {"data": {"endpoints": [{"context_length": 10**6}]}}
    for value, limit in [("5,000", 5000), ("", 5000), ("100", 5000), ("no", 5000), ("normal", None)]:
        cli.command(agent, f"/compact-at {value}".strip(), None, None)
        assert agent.limit == limit
    shown = capsys.readouterr().out
    assert shown.count("at 5,000 tokens") == 4 and shown.count("Not changed") == 2
    assert "at 100,000 tokens" in shown


def test_limit_that_is_too_small_is_refused(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["my-harness", "--compact-at", "100"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "2000 or more" in capsys.readouterr().err
