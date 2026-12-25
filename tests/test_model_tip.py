import pytest
from test_loop import reply, text
from test_sessions import run_cli

from my_harness.context import model_wish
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
