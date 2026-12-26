import sys
from datetime import datetime, timedelta, timezone

import pytest
from test_loop import reply, text
from test_modes import program
from test_safety import project  # noqa: F401

from my_harness import cli, key
from my_harness.provider import KEY_VARIABLE, HarnessError

GOOD, OLD = "sk-or-v1-" + "a" * 40, "sk-or-v1-" + "b" * 40
KEYCHAIN = """#!/usr/bin/env python3
import pathlib, shlex, sys
store = pathlib.Path(__file__).with_name("store")
words = sys.argv[1:]
with open(store.with_name("arguments"), "a") as log:
    log.write(" ".join(words) + "\\n")
if words == ["-i"]:
    words = shlex.split(sys.stdin.read())
    store.write_text(words[words.index("-w") + 1])
elif store.exists():
    print(store.read_text())
else:
    sys.exit(44)
"""


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A Mac with an empty Keychain, and an OpenRouter that knows only the good key."""
    (tmp_path / "bin").mkdir()
    tool = tmp_path / "bin" / "security"
    tool.write_text(KEYCHAIN)
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/local/bin:/usr/bin:/bin")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    monkeypatch.setattr(key, "check", lambda c: ("ok" if c.auth_token == GOOD else "refused", None))
    return tmp_path / "bin"


def types(monkeypatch, *keys):
    left = iter(keys)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(left))


def test_the_key_is_asked_only_once(mac, monkeypatch):
    said = []
    types(monkeypatch, "two words", OLD, GOOD)
    assert key.start(True, said.append).auth_token == GOOD
    types(monkeypatch)
    assert key.start(True, said.append).auth_token == GOOD
    assert key.start(False, said.append).auth_token == GOOD
    assert GOOD not in " ".join(said) and GOOD not in (mac / "arguments").read_text()


def test_a_key_that_ended_is_replaced(mac, monkeypatch):
    key.save(OLD)
    with pytest.raises(HarnessError, match="without -p"):
        monkeypatch.setenv(KEY_VARIABLE, OLD + "c")
        key.start(False, print)
    said = []
    types(monkeypatch, GOOD)
    assert key.start(True, said.append).auth_token == GOOD
    assert "ended or was removed" in said[0] and key.saved_key() == GOOD
    assert key.start(True, said.append).auth_token == GOOD  # the old one in the window does not block it
    assert "from Keychain" in said[-1]


def test_no_key_and_nobody_there(mac):
    with pytest.raises(HarnessError, match="No API key found"):
        key.start(False, print)


def test_a_warning_before_the_key_ends(mac, monkeypatch):
    key.save(GOOD)
    soon = datetime.now(timezone.utc) + timedelta(days=3, hours=1)
    monkeypatch.setattr(key, "check", lambda c: ("ok", soon))
    said = []
    key.start(True, said.append)
    assert "in 3 days" in said[0] and "/key" in said[0]


def test_other_computers_do_not_save(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(key, "check", lambda c: ("ok", None))
    said = []
    types(monkeypatch, GOOD)
    assert key.ask(said.append).auth_token == GOOD and "only on a Mac" in said[-1]


def test_a_new_key_in_the_chat_stays_out_of_the_chat(monkeypatch, project, capsys):  # noqa: F811
    new = type("Client", (), {"auth_token": GOOD})
    monkeypatch.setattr(cli, "ask_key", lambda tell: new)
    requests, _ = program(monkeypatch, [reply(text("ok"))], typed=["/key", f"my key is {GOOD}", "hi"])
    assert len(requests) == 1 and GOOD not in str(requests)
    assert "did not send it" in capsys.readouterr().out
