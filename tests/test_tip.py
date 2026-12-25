import pytest
from test_loop import reply, text
from test_sessions import run_cli

from my_harness.context import chats_wish, model_wish
from my_harness.sessions import saved_sessions


@pytest.mark.parametrize(
    ("typed", "wish"),
    [
        ("I'd like to run with anthropic's haiku model", "anthropic/claude-haiku-5.5"),
        ("can you use Claude Sonnet instead?", "anthropic/claude-sonnet-5.6"),
        ("switch to the opus model", "anthropic/claude-opus-5.6"),
        ("use another model", ""),
        ("Write a haiku about Mondays", None),
        ("Change the User model in models.py", None),
        ("Add my opus number 5 to the list", None),
    ],
)
def test_the_program_sees_a_wish_for_another_model(typed, wish):
    assert model_wish(typed) == wish


def test_the_tip_reaches_the_user_and_the_model(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    sent = run_cli(monkeypatch, [reply(text("ok"))], "-p", "use the claude haiku model")[0]
    assert "start with: --model anthropic/claude-haiku-5.5" in capsys.readouterr().err
    assert "the user can" in sent["messages"][-1]["content"]
    log = saved_sessions(".")[0].read_text()
    assert '{"typed": "use the claude haiku model"}' in log  # the judge sees only your words


@pytest.mark.parametrize(
    ("typed", "wish"),
    [
        ("chats", True),
        ("list my chats", True),
        ("show me all my chats!", True),
        ("Can you see our previous conversations? show the last chat", True),
        ("open the last session", True),
        ("what chats do I have", True),
        ("Add a chats table to the database", False),
        ("list the files in chats/", False),
        ("fix the session bug in login.py", False),
    ],
)
def test_the_program_sees_a_wish_for_saved_chats(typed, wish):
    assert chats_wish(typed) is wish


def test_chats_command(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    lines = iter(["/chats", "first task", "/chats", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    run_cli(monkeypatch, [reply(text("ok"))])
    out = capsys.readouterr().out
    assert "No saved chats" in out and "first task  (this chat)" in out and "my-harness -r" in out
