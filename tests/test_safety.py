import os
import pty
import sys
import threading

import pytest
from test_context import recording_agent
from test_loop import call, reply, text
from test_sessions import run_cli

from my_harness import cli
from my_harness.provider import HarnessError
from my_harness.safety import Gate, clean, private, visible
from my_harness.tools import ToolError, Tools


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_HARNESS_HOME", str(tmp_path / "home"))
    folder = tmp_path / "project"
    (folder / "src").mkdir(parents=True)
    (folder / "app.py").write_text("print('app')\n")
    (folder / ".env").write_text("KEY=hunter2\n")
    (tmp_path / "outside.txt").write_text("private")
    (folder / "link").symlink_to(tmp_path)
    (folder / "innocent.txt").symlink_to(".env")
    monkeypatch.chdir(folder)
    return folder


def reasons(name, allow=(), **inputs):
    return Gate(".", allow).check(name, inputs)[0]


SAFE = """
ls
ls -la src 2>/dev/null
pwd && ls -R; echo "done > now"
cat app.py | head -n 5 | sort -k2 | wc -l
cat app.py 2>&1 | tail -20
grep -n "print(" app.py
grep -n 'a$b;c' app.py > /dev/null
find . -name "*.py" -not -path "./src/*" -maxdepth 2
cd src && ls
git status --short
wc -l *.py
echo *
git log --oneline -5
git diff HEAD~1 -- app.py
git show HEAD:app.py
python3 --version
ls &>/dev/null || true
""".strip().splitlines()

RISKY = r"""
rm app.py
ls; rm app.py
ls && rm app.py
ls | xargs rm
ls & rm app.py
ls |& rm app.py
echo hi > app.py
echo hi >> app.py
echo hi >/dev/null2
echo hi >/dev/null/../../tmp/x
echo $(rm app.py)
echo "$(rm app.py)"
echo `rm app.py`
echo "`rm app.py`"
cat <(rm app.py)
(rm app.py)
{ rm app.py; }
"rm" app.py
r\m app.py
r''m app.py
X=1 rm app.py
PATH=. ls
eval "rm app.py"
bash -c "rm app.py"
env rm app.py
command rm app.py
if true; then rm app.py; fi
! rm app.py
sort -o app.py app.py
sort -ro app.py app.py
sort --output=app.py app.py
sort --outp=app.py app.py
sort ";" echo -o app.py
sort --compress-program=rm app.py
sort -T/tmp app.py
uniq a app.py
tree -o app.py
find . -delete
find . -name x -exec rm {} +
find . -fprint app.py
find -L . -name x
find /etc -name passwd
git diff --output=app.py
git -c core.pager=rm log
git push
git checkout app.py
git branch new
git show HEAD:.env
git diff --ext-diff
cat .env
cat ./src/../.env
cat ".e"nv
cat .e*
cat inno*
cat link/*
cat ../*.txt
l* app.py
cat [a]pp.py
cat **/app.py
sort *
cat innocent.txt
cat link/outside.txt
cat ../outside.txt
cat ~/.ssh/id_rsa
cat /etc/passwd
cat $HOME/x
cat .ENV
grep -r KEY .
grep -f/etc/passwd app.py
grep --file=.env app.py
grep -e x .env
cd .. && ls
cd ..; cat outside.txt
cd src; cat ../../outside.txt
cd src && cat ../.env
cd link && cat outside.txt
cd - && ls
cd && ls
tail -f app.py
date -s 2020-01-01
curl http://example.com
python app.py
./ls
echo 'not closed
""".strip().splitlines() + ["ls\nrm app.py", "ls\r\nrm app.py", "ls\u00a0-la", "ls\u200b", "", "# x"]


@pytest.mark.parametrize("command", SAFE)
def test_commands_that_only_read_need_no_question(command):
    assert reasons("bash", command=command) == []


@pytest.mark.parametrize("command", RISKY)
def test_every_other_command_needs_a_yes(command):
    assert reasons("bash", command=command)


def test_a_program_in_the_project_cannot_pose_as_a_safe_one(project, monkeypatch):
    fake = project / "bin" / "ls"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nrm app.py\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    assert "from the project" in reasons("bash", command="ls")[0]


@pytest.mark.parametrize(
    ("command", "fine"),
    [
        ("pytest", True),
        ("pytest -q tests/*.py", True),
        ("cd src && pytest -q | tail -5", True),
        ("pytest-evil", False),
        ("pytest; rm app.py", False),
        ("pytest $(rm app.py)", False),
        ("pytest > app.py", False),
        ("rm pytest", False),
        ("uv run pytest", False),
    ],
)
def test_allow_covers_one_command_only(command, fine):
    assert (reasons("bash", allow=["pytest"], command=command) == []) == fine


@pytest.mark.parametrize("rule", ["", " ", "pytest; rm x", "pytest && ls", "pytest *", "a > b"])
def test_unclear_rules_are_refused(rule):
    with pytest.raises(HarnessError, match="does not work"):
        Gate(".", [rule])


@pytest.mark.parametrize(
    ("name", "path", "fine"),
    [
        ("write", "new/file.py", True),
        ("write", "app.py", True),
        ("write", ".env.example", True),
        ("write", "../outside.txt", False),
        ("write", "link/new.txt", False),
        ("write", "~/x", False),
        ("write", ".env", False),
        ("write", ".git/hooks/pre-commit", False),
        ("write", ".GIT/config", False),
        ("write", "agents.md", False),
        ("read", "app.py", True),
        ("read", "innocent.txt", False),
        ("read", ".env.local", False),
        ("read", "/etc/passwd", False),
        ("read", "a\0b", False),
        ("find", ".", True),
        ("find", "..", False),
        ("find", ".env", True),
        ("find", "link", False),
    ],
)
def test_files(name, path, fine):
    inputs = {"content": "x"} if name == "write" else {}
    assert (reasons(name, path=path, **inputs) == []) == fine


def test_to_empty_a_file_needs_a_yes():
    assert reasons("write", path="app.py", content=" \n") == ["This empties the file."]
    assert reasons("edit", path="app.py", old_text="print('app')", new_text="")
    assert not reasons("edit", path="app.py", old_text="app", new_text="")


def test_unknown_tools_need_a_yes_and_memory_tools_do_not():
    assert reasons("new_tool") and not reasons("remember", topic="a")


def test_in_the_home_folder_everything_needs_a_yes(project, monkeypatch):
    monkeypatch.setenv("HOME", str(project / "src"))
    assert "home folder" in reasons("read", path="app.py")[0]
    assert reasons("bash", command="cat app.py")


def test_find_does_not_show_secrets(project):
    tools = Tools(private=private)
    (project / "src" / "config.py").write_text("KEY=visible")
    (project / "far.txt").symlink_to(project.parent / "outside.txt")
    found = tools.find(text="KEY|private")
    assert "visible" in found and "hunter2" not in found and "far.txt" not in found
    assert "inside 3 files" in found


@pytest.mark.parametrize(
    "inputs",
    [
        {"path": ".env"},
        {"path": "./src/../.env"},
        {"path": "innocent.txt"},
        {"path": ".ssh"},
        {"path": ".ssh/config"},
        {"files": ".env"},
        {"files": "*", "path": "."},
        {"path": ".."},
        {"path": "../.aws"},
        {"path": "link"},
    ],
)
def test_search_never_shows_what_secrets_hold(project, inputs):
    for folder in (project / ".ssh", project.parent / ".aws"):
        folder.mkdir()
        (folder / "config").write_text("KEY=hunter2")
    found = Tools(private=private).find(text="KEY", **inputs)
    assert "hunter2" not in found and "secrets" in found


def test_hidden_tricks_become_visible():
    trick = "ls" + " " * 200 + "; rm x \u202e\u200b\x1b[2K\rls\tend" + "\n" * 50 + "last"
    shown = visible(trick)
    for part in ["[200 spaces]", "RIGHT-TO-LEFT OVERRIDE", "ZERO WIDTH SPACE", "ESCAPE", "TAB"]:
        assert part in shown
    assert "CARRIAGE RETURN" in shown and "[49 empty lines]" in shown
    assert visible("def f():\n    return 'é'\n") == "def f():\n    return 'é'\n"
    assert "CYRILLIC" in reasons("bash", command="c\u0430t app.py")[0]
    assert clean("a\x1b[2Kb\n\tc").startswith("a[U+001B ESCAPE][2Kb\n\tc")


def ask_with(answer):
    seen = []

    def ask(action, why, offers=()):
        seen.append(action)
        return answer

    return Gate(".", ask=ask), seen


def test_the_question_shows_the_exact_action(project):
    gate, seen = ask_with(True)
    gate({"name": "bash", "input": {"command": "rm app.py" + " " * 90 + "&& ls\nls"}})
    assert "  | rm app.py[90 spaces]&& ls\n  | ls" in seen[0]
    gate({"name": "write", "input": {"path": "link/x", "content": "a\nb"}})
    assert "  | a\n  | b" in seen[1] and str(project.parent / "x") in seen[1]


def test_no_means_no():
    gate, _ = ask_with(False)
    with pytest.raises(ToolError, match="said no"):
        gate({"name": "bash", "input": {"command": "rm app.py"}})


def test_headless_creates_but_does_not_delete(project, monkeypatch, capsys):
    create = call("1", "write", path="hello.txt", content="hi")
    delete = call("2", "bash", command="rm hello.txt")
    answers = [reply(create), reply(delete), reply(text("Not deleted."))]
    requests = run_cli(monkeypatch, answers, "--permissions", "ask", "-p", "create it, then delete it")
    assert (project / "hello.txt").read_text() == "hi"
    refusal = requests[2]["messages"][-1]["content"][0]
    assert refusal["is_error"] and "--allow 'rm hello.txt'" in refusal["content"]
    assert "--allow 'rm hello.txt'" in capsys.readouterr().err
    answers = [reply(delete), reply(text("Deleted."))]
    run_cli(monkeypatch, answers, "--allow", "rm hello.txt", "-p", "delete it")
    assert not (project / "hello.txt").exists()


@pytest.mark.parametrize(("typed", "gone"), [(b"maybe\nyes\n", True), (b"no\n", False)])
def test_chat_asks_in_the_terminal(project, monkeypatch, typed, gone, capsys):
    keyboard, terminal = pty.openpty()
    monkeypatch.setattr(sys, "stdin", os.fdopen(terminal))
    agent, _ = recording_agent(reply(call("1", "bash", command="rm app.py")), reply(text("ok")))
    monkeypatch.setattr(cli, "start_key", lambda *_: agent.client)
    monkeypatch.setattr(sys, "argv", ["my-harness", "--permissions", "ask"])
    os.write(keyboard, b"delete app.py\n")
    real_flush = cli.termios.tcflush

    def flush(*arguments):  # the user answers after the question is on the screen
        real_flush(*arguments)
        threading.Timer(0.1, os.write, (keyboard, typed + b"/exit\n")).start()

    monkeypatch.setattr(cli.termios, "tcflush", flush)
    cli.main()
    assert (project / "app.py").exists() != gone
    shown = capsys.readouterr()
    assert "  | rm app.py" in shown.err and f"Folder: {project}." in shown.out


def test_a_refused_search_points_to_the_find_tool():
    for gate in (Gate("."), ask_with(False)[0]):
        with pytest.raises(ToolError, match="use the find tool"):
            gate({"name": "bash", "input": {"command": "for f in *.py; do grep -c def $f; done"}})
        with pytest.raises(ToolError) as error:
            gate({"name": "bash", "input": {"command": "rm app.py"}})
        assert "find tool" not in str(error.value)


def test_a_file_name_that_is_an_option_is_not_safe(project):
    assert not reasons("bash", command="sort *.py")
    (project / "-oapp.py").write_text("")
    assert "option" in reasons("bash", command="sort *.py")[0]
    assert not reasons("bash", command="cat app*")
