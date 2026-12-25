import json

import pytest
from test_goal import CLAIM, goal, said
from test_loop import call, reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)
from test_sessions import run_cli

from my_harness import cli, provider
from my_harness.cost import PRICES, count_tokens, describe, dollars, price, record, total
from my_harness.sessions import Session, saved_sessions

HAIKU = "anthropic/claude-haiku-5.5"


def paid(sent, received, billed=None, **more):
    answer = reply(text("ok"))
    answer.usage.input_tokens, answer.usage.output_tokens = sent, received
    for name, value in more.items():
        setattr(answer.usage, name, value)
    if billed is not None:
        answer.usage.cost = billed
    return answer


def test_prices_of_real_bills():
    """These token counts and amounts come from real replies of OpenRouter."""
    written = {"input_tokens": 4, "cache_creation_input_tokens": 7751, "output_tokens": 222}
    assert price(HAIKU, count_tokens(written)) == pytest.approx(0.001080275)
    read = {"input_tokens": 4, "cache_read_input_tokens": 7751, "output_tokens": 235}
    assert price(HAIKU, count_tokens(read)) == pytest.approx(0.00019541)
    judge = {"input_tokens": 309, "output_tokens": 31}
    assert price(provider.JUDGE_MODEL, count_tokens(judge)) == pytest.approx(0.000006489)


def test_long_requests_cost_more():
    tokens = {"sent": 99_999, "cached": 0, "written": 0, "received": 0}
    assert price(HAIKU, tokens) == pytest.approx(0.0099999)
    assert price(HAIKU, {**tokens, "sent": 100_000}) == pytest.approx(0.05)


def test_our_own_models_are_in_the_list():
    assert {provider.DEFAULT_MODEL, provider.JUDGE_MODEL} <= set(PRICES)
    assert all(len(prices) == 4 for prices in PRICES.values())


def test_a_missing_model_is_never_free():
    calls = [record("agent", HAIKU, {"input_tokens": 10}), record("agent", "new/one", {"input_tokens": 1})]
    assert total(calls)["cost_usd"] is None and total(calls)["not_in_price_list"] == ["new/one"]
    assert "not known, because new/one is not in the price list" in describe(calls)
    assert "did not report" in describe(calls) and "$0" not in describe(calls)
    free = [record("agent", "nvidia/nemotron-3.5-lightning:free", {"input_tokens": 9, "cost": 0})]
    assert describe(free) == "$0.0000 by the price list. OpenRouter billed $0.0000"


def test_a_web_search_is_not_free():
    call = record("agent", HAIKU, {"input_tokens": 1, "server_tool_use": {"web_search_requests": 2}})
    assert call["cost"] is None and total([call])["not_in_price_list"] == ["web search"]


def test_small_amounts():
    assert dollars(0.0000001) == "less than $0.000001"
    assert (dollars(0.000413), dollars(0.0123)) == ("$0.000413", "$0.0123")


def last_json(capsys):
    out, err = capsys.readouterr()
    return json.loads(out.splitlines()[-1]), out, err


def test_json(monkeypatch, project, capsys):  # noqa: F811
    run_cli(monkeypatch, [paid(1000, 100, 0.0003)], "--model", HAIKU, "--json", "-p", "hi")
    line, out, _ = last_json(capsys)
    assert len(out.splitlines()) == 1
    assert line["ok"] and line["answer"] == "ok" and line["model"] == HAIKU
    assert line["cost_usd"] == pytest.approx(0.00015) and line["billed_usd"] == 0.0003
    assert line["tokens"]["sent"] == 1000 and line["session"] == saved_sessions(".")[0].stem


def test_json_for_an_unknown_model(monkeypatch, project, capsys):  # noqa: F811
    run_cli(monkeypatch, [paid(1000, 100)], "--model", "new/one", "--json", "-p", "hi")
    line, _, _ = last_json(capsys)
    assert line["cost_usd"] is None and line["not_in_price_list"] == ["new/one"]


def test_json_also_after_a_problem(monkeypatch, project, capsys):  # noqa: F811
    empty = reply()
    with pytest.raises(SystemExit) as stop:
        run_cli(monkeypatch, [empty], "--model", HAIKU, "--json", "-p", "hi")
    line, _, _ = last_json(capsys)
    assert stop.value.code == 1 and not line["ok"] and "empty reply" in line["error"]
    assert line["calls"] == 1
    monkeypatch.undo()
    monkeypatch.chdir(project)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr("sys.argv", ["my-harness", "--json", "-p", "hi"])
    with pytest.raises(SystemExit):
        cli.main()
    line, _, _ = last_json(capsys)
    assert "No API key" in line["error"] and line["calls"] == 0


def test_json_needs_a_headless_run(monkeypatch, project, capsys):  # noqa: F811
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, [], "--json")
    assert "only with -p or --goal" in capsys.readouterr().err


def test_json_for_a_goal(monkeypatch, project, capsys):  # noqa: F811
    goal(monkeypatch, [said(CLAIM, 0.01), said("VERDICT: DONE", 0.02)], "--json", code=0)
    line, _, _ = last_json(capsys)
    assert line["ok"] and line["billed_usd"] == 0.03 and line["calls"] == 2


def test_the_log_holds_every_call(monkeypatch, project, capsys):  # noqa: F811
    replies = [reply(call("1", "subagent", task="look")), paid(5, 5, 0.1), paid(7, 7, 0.2)]
    run_cli(monkeypatch, replies, "--model", HAIKU, "-p", "hi")
    entries = [json.loads(line) for line in saved_sessions(".")[0].read_text().splitlines()]
    logged = [entry["call"] for entry in entries if "call" in entry]
    assert [(c["by"], c["billed"]) for c in logged] == [("agent", None), ("subagent", 0.1), ("agent", 0.2)]
    assert "cost of this run: $" in capsys.readouterr().err
    assert len(Session.load(saved_sessions(".")[0]).messages) == 4


def test_a_cost_before_the_first_message_is_not_lost(tmp_path):
    session = Session.new(tmp_path, "m", "i", "")
    session.log_call({"by": "dream"})
    assert not session.path.exists()
    session.save([{"role": "user", "content": "x"}], "m")
    assert '"dream"' in session.path.read_text()
    assert len(Session.load(session.path).messages) == 1


def test_effort(monkeypatch, project, capsys):  # noqa: F811
    monkeypatch.setattr(cli, "effort_levels", lambda client, model: [] if model == "new/one" else ["low"])
    sent = run_cli(monkeypatch, [paid(1, 1)], "--effort", "low", "--model", HAIKU, "-p", "x")[0]
    assert sent["extra_body"] == {"output_config": {"effort": "low"}} and sent["max_tokens"] == 8000
    capsys.readouterr()
    sent = run_cli(monkeypatch, [paid(1, 1)], "--effort", "max", "--model", "new/one", "-p", "x")[0]
    assert sent["max_tokens"] == 20_000 and "no effort levels" in capsys.readouterr().err
    assert "extra_body" not in run_cli(monkeypatch, [paid(1, 1)], "-p", "x")[0]


def test_effort_and_cost_in_chat(monkeypatch, project, capsys):  # noqa: F811
    monkeypatch.setattr(cli, "effort_levels", lambda client, model: ["high", "low"])
    typed = ["/effort", "/effort huge", "/effort high", "a", "/effort normal", "b", "/cost", "/exit"]
    lines = iter(typed)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    sent = run_cli(monkeypatch, [paid(1, 1, 0.25), paid(1, 1, 0.5)], "--model", HAIKU)
    assert "extra_body" in sent[0] and "extra_body" not in sent[1]
    out, err = capsys.readouterr()
    assert "Not changed" in out and "Effort: high" in out and "2 calls" in out
    assert "This session until now: $0.7500" in err


def test_the_judge_keeps_its_own_effort():
    from test_loop import agent_with

    client = agent_with(paid(1, 1, 0.1)).client
    client.effort = "max"
    provider.ask_model(client, "m", "", [], [], max_tokens=50, by="judge")
    assert provider.calls(client)[0]["by"] == "judge" and "effort" not in provider.calls(client)[0]
