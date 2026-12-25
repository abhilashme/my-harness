import json
from types import SimpleNamespace

import pytest
from test_loop import call, manual, reply, text

from my_harness import context
from my_harness.context import read_project_instructions, report, write_instructions
from my_harness.loop import Agent


def recording_agent(*replies, tools=None):
    """An agent with a fake model that keeps a copy of every request."""
    queue, requests = list(replies), []

    def create(**request):
        requests.append(json.loads(json.dumps(request)))
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    return Agent(client, "first", "Be brief.", tools), requests


def test_instructions_include_agents_md_when_it_exists(tmp_path):
    plain = write_instructions(tmp_path, "some/model", "")
    assert str(tmp_path) in plain and "some/model" in plain and "AGENTS.md" not in plain
    assert read_project_instructions(tmp_path) == ""
    (tmp_path / "AGENTS.md").write_text("Always answer in French")
    project = read_project_instructions(tmp_path)
    assert write_instructions(tmp_path, "some/model", project).endswith("Always answer in French")


def test_nothing_already_sent_ever_changes():
    tools = {"ok": (manual("ok"), lambda: "done")}
    agent, requests = recording_agent(
        reply(call("1", "ok")), reply(text("a")),
        reply(call("2", "ok")), KeyboardInterrupt(),  # stopped after a tool ran
        reply(text("b")), reply(text("c")),
        tools=tools,
    )
    agent.run_turn("one")
    with pytest.raises(KeyboardInterrupt):
        agent.run_turn("two")
    agent.run_turn("three")
    agent.model = "second"
    agent.run_turn("four")
    for before, after in zip(requests, requests[1:]):
        assert after["system"] == before["system"] and after["tools"] == before["tools"]
        assert after["messages"][: len(before["messages"])] == before["messages"]
        assert len(after["messages"]) > len(before["messages"])
    assert requests[-1]["messages"][-1]["content"] == "[The model is now second.]\n\nfour"


def test_model_note_is_sent_again_when_its_turn_was_dropped():
    agent, requests = recording_agent(KeyboardInterrupt(), reply(text("ok")))
    agent.model = "second"
    with pytest.raises(KeyboardInterrupt):
        agent.run_turn("one")
    agent.run_turn("two")
    assert requests[-1]["messages"] == [
        {"role": "user", "content": "[The model is now second.]\n\ntwo"}
    ]


def test_usage_counts_cached_tokens(monkeypatch):
    answer = reply(text("ok"))
    answer.usage.input_tokens = 10
    answer.usage.cache_read_input_tokens = 990
    answer.usage.output_tokens = 5
    agent, _ = recording_agent(answer)
    shown = []
    agent.show_usage = shown.append
    monkeypatch.setattr(context, "context_window", lambda client, model: 10_050)
    assert "Total (about)" in report(agent)
    agent.run_turn("hi")
    assert shown == [{"sent": 1000, "cached": 990, "written": 0, "received": 5}]
    assert "1,005" in report(agent) and "10.0% used" in report(agent)


def test_estimates_follow_a_model_change(monkeypatch):
    first, second = reply(text("ok")), reply(text("ok"))
    first.usage.input_tokens, second.usage.input_tokens = 1000, 500
    agent, _ = recording_agent(first, second)
    monkeypatch.setattr(context, "context_window", lambda client, model: None)
    agent.run_turn("hi " * 50)
    agent.model = "second"
    agent.run_turn("hi " * 50)
    conversation = report(agent).splitlines()[2].split()[-1]
    assert int(conversation) > 300
