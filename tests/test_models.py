from types import SimpleNamespace

import anthropic
import pytest
from test_context import recording_agent
from test_loop import reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)

from my_harness import cli
from my_harness.models import find_model, label
from my_harness.provider import DEFAULT_MODEL, HarnessError

HAIKU, SONNET = "anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.6"
NEMO = "nvidia/nemotron-3.5-lightning"


def row(name, tools=True, price="0.000001"):
    pricing = {"prompt": price, "completion": price}
    return {"id": name, "supported_parameters": ["tools"] if tools else [], "pricing": pricing}


ONLINE = [
    row(HAIKU), row(SONNET), row(NEMO), row(NEMO + ":free"), row("mistralai/mistral-nemo"),
    row("moonshotai/kimi-k3"), row("some/painter", tools=False), row("openrouter/auto", price="-1"),
    row("moonshotai/kimi-k3:batch"),
]  # fmt: skip


def client_with(*replies, online=ONLINE):
    agent, requests = recording_agent(*replies)

    def get(path, cast_to, options):
        assert anthropic.omit in options["headers"].values()  # or OpenRouter leaves out the prices
        if online is None:
            raise anthropic.APIConnectionError(request=None)
        return {"data": online}

    agent.client.get = get
    return agent.client, requests


@pytest.mark.parametrize(
    ("typed", "model"),
    [
        (HAIKU, HAIKU),
        ("Haiku", HAIKU),
        ("claude sonnet", SONNET),
        ("anthropic haiku model", HAIKU),
        ("kimi", "moonshotai/kimi-k3"),
        ("moonshotai/kimi-k3", "moonshotai/kimi-k3"),
        ("nemotron lightning free", NEMO + ":free"),
    ],
)
def test_clear_names(typed, model):
    assert find_model(client_with()[0], typed).model == model


def test_unclear_and_wrong_names():
    client, _ = client_with()
    assert find_model(client, "nemo").choices == [NEMO, NEMO + ":free", "mistralai/mistral-nemo"]
    assert find_model(client, "heiku").model is None and HAIKU in find_model(client, "heiku").choices
    assert "moonshotai/kimi-k3" in find_model(client, "kimmi").choices
    assert find_model(client, "zzzzzz")[:2] == (None, []) == find_model(client, "-")[:2]
    painter = find_model(client, "some/painter")
    assert painter.model is None and "cannot use tools" in painter.why
    assert find_model(client, "typesafe/jev-1.16").model is None  # the judge cannot chat


def test_without_an_answer_from_openrouter():
    client, _ = client_with(online=None)
    assert find_model(client, "haiku").model == HAIKU
    assert find_model(client, "new/one").model == "new/one"
    assert find_model(client, "nemo").model is None and NEMO in find_model(client, "nemo").choices


def test_labels():
    client, _ = client_with()
    find_model(client, "kimi")
    assert label(HAIKU, client).endswith("($0.1 in, $0.5 out)")
    assert "free" in label(NEMO + ":free", client) and "$1 in" in label("moonshotai/kimi-k3", client)
    assert "changes" in label("openrouter/auto", client) and "not known" in label("a/b", client)


def chat(monkeypatch, client, *typed, arguments=()):
    lines = iter([*typed, "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    monkeypatch.setattr(cli, "forget_typed_keys", lambda: None)
    monkeypatch.setattr(cli, "start_key", lambda *_: client)
    monkeypatch.setattr("sys.argv", ["my-harness", *arguments])
    cli.main()


def test_a_wrong_name_keeps_the_model(monkeypatch, project, capsys):  # noqa: F811
    client, requests = client_with(reply(text("a")), reply(text("b")), reply(text("c")))
    typed = ["/model nemo", "", "one", "/model zzzzzz", "--model haiku", "two", "/model nemo", "1", "three"]
    chat(monkeypatch, client, *typed)
    assert [r["model"] for r in requests] == [DEFAULT_MODEL, DEFAULT_MODEL, NEMO]
    out = capsys.readouterr().out
    assert "3 models match 'nemo'" in out and out.count("(not changed)") == 2
    assert "--model works only when you start" in out


def test_a_list_without_a_name(monkeypatch, project, capsys):  # noqa: F811
    client, requests = client_with(reply(text("a")))
    chat(monkeypatch, client, "/model", "99", "/model", "1", "hi")
    assert f"Model now: {DEFAULT_MODEL}" in capsys.readouterr().out
    assert requests[0]["model"] == NEMO  # the cheapest one


def test_a_model_that_disappears(monkeypatch, project, capsys):  # noqa: F811
    response = SimpleNamespace(status_code=404, headers={}, request=None)
    gone = anthropic.NotFoundError("gone", response=response, body=None)
    client, requests = client_with(reply(text("a")), gone, reply(text("b")))
    chat(monkeypatch, client, "one", "/model kimi", "two", "two")
    assert [r["model"] for r in requests] == [DEFAULT_MODEL, "moonshotai/kimi-k3", DEFAULT_MODEL]
    assert "I went back to" in capsys.readouterr().out


def test_the_model_at_the_start(monkeypatch, project, capsys):  # noqa: F811
    client, requests = client_with(reply(text("a")))
    chat(monkeypatch, client, arguments=["--model", "kimi", "-p", "x"])
    assert requests[0]["model"] == "moonshotai/kimi-k3"
    with pytest.raises(SystemExit, match="Not started. 3 models match"):
        chat(monkeypatch, client, arguments=["--model", "nemo", "-p", "x"])
    assert len(requests) == 1


def test_helper_errors_are_plain():
    with pytest.raises(HarnessError, match="--model haiku"):
        cli.model_at_start(client_with()[0], "zzzzzz")


def test_a_warning_for_a_model_that_we_did_not_test(monkeypatch, project, capsys):  # noqa: F811
    chat(monkeypatch, client_with()[0], "/model kimi")
    assert "not tested" in capsys.readouterr().err
    chat(monkeypatch, client_with()[0], "/model nemotron lightning free")
    assert "not tested" not in capsys.readouterr().err


@pytest.mark.parametrize("word", ["exit", "Quit", "/quit"])
def test_leaving_without_the_slash(monkeypatch, project, word):  # noqa: F811
    client, requests = client_with()
    chat(monkeypatch, client, word)
    assert requests == []
