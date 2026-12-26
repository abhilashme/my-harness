import os
import pty
import sys
import threading

import pytest
from test_context import recording_agent
from test_loop import call, reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)

from my_harness import cli
from my_harness.safety import Gate, start_of
from my_harness.tools import ToolError


def chooser(pick, **options):
    """A gate whose user picks an answer from the offers. Return it and all that it asked."""
    asked = []

    def ask(action, reasons, offers):
        asked.append([offer.text for offer in offers])
        return pick(offers)

    return Gate(".", ask=ask, **options), asked


def run(gate, *commands):
    for command in commands:
        gate({"name": "bash", "input": {"command": command}})


def test_one_answer_covers_the_kind_of_command(project):  # noqa: F811
    gate, asked = chooser(lambda offers: offers[0])
    run(gate, "python3 app.py")
    assert asked == [["all commands that start with: python3", "exactly this command"]]
    run(gate, "python3 other.py -v", "cd src && python3 -m pytest | tail -3", "python3 *.py")
    assert len(asked) == 1
    run(gate, "node app.js")
    assert len(asked) == 2


def test_one_answer_for_exactly_this_command(project):  # noqa: F811
    gate, asked = chooser(lambda offers: offers[-1])
    gate.sent_back = ['echo "$HOME" > a.txt']  # the agent had its chance to write it in a simple way
    run(gate, "rm app.py", "rm app.py ")
    gate.sent_back = ['echo "$HOME" > a.txt']
    run(gate, 'echo "$HOME" > a.txt', 'echo "$HOME" > a.txt')
    assert asked == [["exactly this command"]] * 2
    run(gate, "rm app.py src")
    assert len(asked) == 3


def test_a_plain_yes_is_only_for_one_time(project):  # noqa: F811
    gate, asked = chooser(lambda offers: True)
    run(gate, "python3 app.py", "python3 app.py")
    assert len(asked) == 2


@pytest.mark.parametrize(
    "command",
    [
        "python3 .env",
        "python3 -c \"print(open('.env').read())\"",
        "python3 --file=.env",
        "python3 innocent.txt",  # a link to a secret
        "python3 ../outside.txt",
        "python3 --out=/etc/x",
        "python3 app.py; cat .env",
        "python3 app.py && rm app.py",
        "python3 .e*",
        "python3 -c 'import os; os.environ'",
        "python3x app.py",
    ],
)
def test_an_allowed_start_is_no_yes_for_the_rest(project, command):  # noqa: F811
    gate, asked = chooser(lambda offers: False)
    run_first = Gate(".", ask=lambda *_: True)
    gate.starts = [("python3",)]
    run(gate, "python3 app.py")
    with pytest.raises(ToolError):
        run(gate, command)
    assert len(asked) == 1
    run(run_first, command)  # the same command runs after a yes


@pytest.mark.parametrize(
    "command", ["cat .env", "cp .env x", "python3 $(echo .env)", "env", "cat ~/.zshrc", "l\u0455 x"]
)
def test_secrets_and_special_files_are_asked_each_time(project, command):  # noqa: F811
    gate, asked = chooser(lambda offers: True)
    run(gate, command)
    assert asked == [[]]


def test_only_commands_have_offers(project):  # noqa: F811
    gate, asked = chooser(lambda offers: True)
    gate({"name": "write", "input": {"path": "../x", "content": "x"}})
    assert asked == [[]]


def test_the_judge_is_not_asked_again(project):  # noqa: F811
    judged = []
    judge = lambda action: judged.append(action) or ("unsure", "?")  # noqa: E731
    gate, asked = chooser(lambda offers: offers[0], mode="judge", judge=judge)
    run(gate, "npm test", "npm test -- -v")
    assert len(judged) == len(asked) == 1


@pytest.mark.parametrize(
    ("command", "start"),
    [
        ("python3 a.py", "python3"),
        ("npm test", "npm test"),
        ("npm run build", "npm run build"),
        ("uv run pytest -q", "uv run pytest"),
        ("git commit -m x", "git commit"),
        ("pytest tests", "pytest"),
        ("make test", "make test"),
        ("./run.sh now", "./run.sh now"),
        ("git push origin", None),
        ("git -C x push", None),
        ("rm a", None),
        ("/bin/rm a", None),
        ("sudo ls", None),
        ("uv run bash -c x", None),
        ("npm run", None),
        ("A=1 python3 x", None),
    ],
)
def test_what_is_useful_to_allow(command, start):
    assert start_of(command.split()) == (tuple(start.split()) if start else None)


def test_slash_allow(project, capsys):  # noqa: F811
    gate = Gate(".")
    cli.allow(gate, "")
    assert "Nothing extra" in capsys.readouterr().out
    cli.allow(gate, "python3")
    assert "start with: python3" in capsys.readouterr().out
    run(gate, "python3 app.py")
    cli.allow(gate, "a > b")
    assert "/allow 'a > b' does not work" in capsys.readouterr().out
    cli.allow(gate, "clear")
    with pytest.raises(ToolError):
        run(gate, "python3 app.py")


def test_the_choice_in_the_terminal(project, monkeypatch, capsys):  # noqa: F811
    keyboard, terminal = pty.openpty()
    monkeypatch.setattr(sys, "stdin", os.fdopen(terminal))
    twice = [reply(call(str(n), "bash", command=f"touch {n}.txt")) for n in (1, 2)]
    agent, _ = recording_agent(*twice, reply(text("ok")))
    monkeypatch.setattr(cli, "start_key", lambda *_: agent.client)
    monkeypatch.setattr(sys, "argv", ["my-harness", "--permissions", "ask"])
    os.write(keyboard, b"go\n")
    real, questions = cli.termios.tcflush, []

    def flush(*arguments):
        real(*arguments)
        questions.append(1)
        threading.Timer(0.1, os.write, (keyboard, b"9\n2\n/exit\n")).start()

    monkeypatch.setattr(cli.termios, "tcflush", flush)
    cli.main()
    assert len(questions) == 1 and (project / "1.txt").exists() and (project / "2.txt").exists()
    assert "2. Yes, and do not ask again until I exit: all commands that start with: touch" in (
        capsys.readouterr().err
    )


def after_yes(command):
    """Does it still need a yes, after the user allowed python3?"""
    gate = Gate(".")
    gate.starts = [("python3",)]
    return bool(gate.check("bash", {"command": command})[0])


@pytest.mark.parametrize(
    "command",
    [
        "timeout 5 python3 app.py",
        "TERM=xterm COLUMNS=80 python3 app.py",
        "env TERM=xterm python3 app.py",
        "PYTHONPATH=. python3 app.py",
        "python app.py",
        "script -q /dev/null python3 app.py",
        "python3 - <<'EOF'\nx = {1: '$HOME'}\nprint(\"a'b\")\nEOF",
        "python3 << EOF | tail -3\nprint(1)\nEOF\necho ok",
        'python3 app.py; echo "exit=$?"; echo $?',
        'python3 -c "print(\'\\033[31m\', \\"x\\")"',
        "python3 -c \"import os; print(os.environ.get('TERM'))\"",
        "printf 'q' | python3 app.py",
        "mkdir -p a/b && test -d a/b && python3 app.py",
    ],
)
def test_what_only_surrounds_an_allowed_command_does_not_ask(project, command):  # noqa: F811
    assert not after_yes(command)


@pytest.mark.parametrize(
    "command",
    [
        "PATH=. python3 app.py",
        "LD_PRELOAD=x python3 app.py",
        "TERM=x rm app.py",
        "timeout 5 rm app.py",
        "env -i rm app.py",
        "env",
        "TERM=x",
        "PYTHONPATH=/tmp python3 app.py",
        "PYTHONPATH=. pytest --version",
        "python3 - <<'EOF'\nopen('.env')\nEOF",
        "python3 - <<'EOF'\nx\nEOF\nrm app.py",
        "python3 - <<'EOF'; rm app.py\nx\nEOF",
        "python3 - <<EOF\n$(rm app.py)\nEOF",
        "python3 - <<EOF\n`rm app.py`\nEOF",
        "python3 - <<-EOF\nx\n\tEOF\nrm app.py\nEOF",
        "python3 - <<'EOF'\nx",
        "bash <<'EOF'\nrm app.py\nEOF",
        'python3 -c "open(\\".env\\")"',
        'python3 -c "$(rm app.py)"',
        "python3 -c \"import os; print(os.environ.get('TERM'), os.environ)\"",
        "python3 -c \"import os; print(os.environ['AWS_KEY'])\"",
        "test -v 'a[$(rm app.py)]'",
        "printf -v PATH .",
        "mkdir ../x",
        "mkdir -p .git/hooks/pre-commit",
        "if python3 app.py; then rm app.py; fi",
        "for i in 1 2; do rm app.py; done",
    ],
)
def test_what_does_more_than_the_allowed_command_asks(project, command):  # noqa: F811
    assert after_yes(command)


HELPER = "cat > /tmp/search.py <<'EOF'\nimport app\nEOF\ntimeout 500 python3 /tmp/search.py"


def test_a_complicated_form_goes_back_to_the_agent_first(project):  # noqa: F811
    gate, asked = chooser(lambda offers: True)
    with pytest.raises(ToolError, match="use the write or edit tool"):
        run(gate, HELPER)
    assert not asked
    run(gate, HELPER)  # the same again, so the user decides
    assert len(asked) == 1
    gate.starts = [("python3",)]
    for _ in range(3):  # each new helper gets a simple form, and no question
        with pytest.raises(ToolError, match="The user allowed commands that start with: python3"):
            run(gate, HELPER)
        run(gate, "python3 - <<'EOF'\nimport app\nEOF")
    assert len(asked) == 1


def test_a_named_secret_goes_to_the_user_at_once(project):  # noqa: F811
    gate, asked = chooser(lambda offers: False)
    for command in ("cat .env > /tmp/a", "cat $(echo .env)", "env > /tmp/a"):
        with pytest.raises(ToolError, match="user said no"):
            run(gate, command)
    assert len(asked) == 3


def test_an_agent_that_finds_no_simple_way_reaches_the_user(project):  # noqa: F811
    gate, asked = chooser(lambda offers: True)
    for name in "ab":
        with pytest.raises(ToolError):
            run(gate, f"echo x > /tmp/{name}")
    run(gate, "echo x > /tmp/c")
    assert len(asked) == 1
