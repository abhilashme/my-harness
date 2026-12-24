from types import SimpleNamespace

import anthropic
import pytest
from anthropic.types import Message

from my_harness import provider
from my_harness.loop import Agent
from my_harness.provider import HarnessError


INT = {"type": "integer"}


def manual(name, **inputs):
    return {"name": name, "input_schema": {"properties": inputs, "required": list(inputs)}}


def reply(*content, stop="end_turn"):
    return Message.model_validate(
        {
            "id": "m", "type": "message", "role": "assistant", "model": "fake",
            "content": list(content), "stop_reason": stop,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
    )


def text(value):
    return {"type": "text", "text": value}


def call(id, name, **inputs):
    return {"type": "tool_use", "id": id, "name": name, "input": inputs}


def agent_with(*replies, tools=None):
    queue = list(replies)

    def create(**request):
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    return Agent(client, "fake", tools=tools)


def test_runs_tools_until_the_model_stops_asking():
    tools = {"add": (manual("add", a=INT, b=INT), lambda a, b: str(a + b))}
    agent = agent_with(reply(call("1", "add", a=2, b=3)), reply(text("5")), tools=tools)
    assert agent.run_turn("2+3?") == "5"
    assert agent.messages[1]["content"] == [call("1", "add", a=2, b=3)]
    assert agent.messages[2]["content"][0]["content"] == "5"


def test_every_call_gets_an_answer_even_when_it_fails():
    tools = {"boom": (manual("boom"), lambda: 1 / 0)}
    agent = agent_with(reply(call("1", "boom"), call("2", "nope")), reply(text("ok")), tools=tools)
    agent.run_turn("go")
    results = agent.messages[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["1", "2"]
    assert all(r["is_error"] for r in results)


def test_cut_off_call_is_answered_but_not_run():
    ran = []
    tools = {"act": (manual("act"), lambda: ran.append(1))}
    agent = agent_with(reply(call("1", "act"), stop="max_tokens"), reply(text("ok")), tools=tools)
    agent.run_turn("go")
    assert not ran and agent.messages[2]["content"][0]["is_error"]


@pytest.mark.parametrize("problem", [KeyboardInterrupt(), reply()])
def test_unfinished_turn_is_dropped(problem):
    agent = agent_with(reply(text("one")), problem)
    agent.run_turn("first")
    before = list(agent.messages)
    with pytest.raises((KeyboardInterrupt, HarnessError)):
        agent.run_turn("second")
    assert agent.messages == before


def test_stopped_tool_is_answered_and_the_turn_is_kept():
    def stop():
        raise KeyboardInterrupt

    tools = {"ok": (manual("ok"), lambda: "done"), "stop": (manual("stop"), stop)}
    agent = agent_with(reply(call("1", "ok"), call("2", "stop"), call("3", "ok")), tools=tools)
    with pytest.raises(KeyboardInterrupt):
        agent.run_turn("go")
    results = agent.messages[2]["content"]
    assert [(r["tool_use_id"], r["is_error"]) for r in results] == [
        ("1", False), ("2", True), ("3", True),
    ]
    assert "stopped" in agent.messages[3]["content"]


def test_missing_key_explains_the_setup(monkeypatch):
    monkeypatch.delenv(provider.KEY_VARIABLE, raising=False)
    with pytest.raises(HarnessError, match="openrouter.ai/keys"):
        provider.connect()


def test_anthropic_key_is_not_sent_to_openrouter(monkeypatch):
    monkeypatch.setenv(provider.KEY_VARIABLE, "right")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "wrong")
    client = provider.connect()
    assert "wrong" not in str(client.auth_headers)
    assert "right" in str(client.auth_headers)


@pytest.mark.parametrize(
    "status, kind, body, expected",
    [
        (400, anthropic.BadRequestError, "x is not a valid model ID", "does not exist"),
        (404, anthropic.NotFoundError, "Function not found", "not available right now"),
        (429, anthropic.RateLimitError, "slow down", "busy"),
        (429, anthropic.RateLimitError, "free-models-per-day", "today's free requests"),
        (401, anthropic.AuthenticationError, "no", "refused the API key"),
    ],
)
def test_provider_errors_become_clear_messages(status, kind, body, expected):
    response = SimpleNamespace(status_code=status, headers={}, request=None)
    with pytest.raises(HarnessError, match=expected):
        agent_with(kind(body, response=response, body=None)).run_turn("hi")
