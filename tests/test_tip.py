import pytest
from test_loop import reply, text
from test_modes import program, says, words
from test_safety import project  # noqa: F401
from test_sessions import run_cli

from my_harness import cli
from my_harness.context import chats_wish, cost_wish, model_wish, web_wish
from my_harness.sessions import Session, saved_sessions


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
        ("I want to go to a previous chat", True),
        ("go back to the chat about the game", True),
        ("take me to our conversation on taxes", True),
        ("can we continue where we left off yesterday?", True),
        ("open the session from Monday", True),
        ("find the chat where we fixed calc.py", True),
        ("write a chat program", False),
        ("start a session with the database", False),
        ("explain what a session is", False),
        ("Add a chats table to the database", False),
        ("list the files in chats/", False),
        ("fix the session bug in login.py", False),
    ],
)
def test_the_program_sees_a_wish_for_saved_chats(typed, wish):
    assert chats_wish(typed) is wish


def test_chats_command(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    lines = iter(["/sessions", "first task", "/sessions", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    run_cli(monkeypatch, [reply(text("ok"))])
    out = capsys.readouterr().out
    assert "No saved chats" in out and "first task  (this chat)" in out


def old_chats(monkeypatch):
    program(monkeypatch, says("a"), ["-p", "make a platform game"])
    program(monkeypatch, says("b"), ["-p", "fix my taxes"])


def test_plain_words_open_the_right_chat(monkeypatch, project, capsys):  # noqa: F811
    old_chats(monkeypatch)
    typed = ["go back to the chat about the game", "1", "faster"]
    requests, _ = program(monkeypatch, says("ok"), typed=typed)
    out = capsys.readouterr().out
    assert "Continuing: make a platform game" in out and "fix my taxes" not in out
    assert len(requests) == 1 and "platform game" in words(requests[0]) and "go back" not in words(requests[0])


def test_enter_sends_the_message_to_the_agent(monkeypatch, project, capsys):  # noqa: F811
    old_chats(monkeypatch)
    requests, _ = program(monkeypatch, says("ok"), typed=["rename our session class", ""])
    assert "no chat with these words" in capsys.readouterr().out
    assert "rename our session class" in words(requests[0]) and "/sessions" not in words(requests[0])


def test_a_chat_of_another_folder_opens_there(monkeypatch, project, capsys):  # noqa: F811
    old_chats(monkeypatch)
    (project / "other").mkdir()
    monkeypatch.chdir(project / "other")
    moves = []
    monkeypatch.setattr(cli, "start_in", lambda folder, chat: moves.append((folder, chat)))
    typed = ["go back to the chat about the game", "1", "this comes too late"]
    requests, _ = program(monkeypatch, [], typed=typed)
    game = next(f for f in saved_sessions(project) if "platform game" in f.read_text())
    assert moves == [(str(project.resolve()), game.stem)] and not requests
    Session.open(game).release()  # the lock is free for the new program
    program(monkeypatch, [], typed=["/sessions", "/sessions here", "/resume 7"])
    out = capsys.readouterr().out
    assert f"[{project.resolve()}]" in out and "No saved chats in this folder" in out and len(moves) == 1


def test_a_chat_of_a_deleted_folder_stays_closed(monkeypatch, project, capsys):  # noqa: F811
    (project / "gone").mkdir()
    monkeypatch.chdir(project / "gone")
    old_chats(monkeypatch)
    monkeypatch.chdir(project)
    (project / "gone").rmdir()
    program(monkeypatch, says("still here"), typed=["/resume 1", "hi"])
    out = capsys.readouterr().out
    assert "does not exist any more" in out and "still here" in out


def test_the_model_knows_the_commands(monkeypatch, project):  # noqa: F811
    requests, _ = program(monkeypatch, says("ok"), typed=["how do I use this?"])
    assert "/undo" in requests[0]["system"]


@pytest.mark.parametrize(
    ("typed", "wish"),
    [
        ("how do i find the cost of a previous session", True),
        ("what did the last goal cost?", True),
        ("how much did I spend yesterday", True),
        ("add a cost column to the table", False),
        ("open my last chat", False),
    ],
)
def test_the_program_sees_a_question_about_costs(typed, wish):
    assert cost_wish(typed) is wish


def test_the_cost_of_older_chats(monkeypatch, project, capsys):  # noqa: F811
    def dear(answer):
        answer.usage.to_dict = lambda: {"input_tokens": 1, "output_tokens": 1, "cost": 0.3}
        return answer

    program(monkeypatch, [dear(reply(text("a")))], ["-p", "make a game"])
    program(monkeypatch, [dear(reply(text("b")))], ["-c", "-p", "more"])
    (project / "other").mkdir()
    monkeypatch.chdir(project / "other")
    program(monkeypatch, [dear(reply(text("c")))], ["-p", "small"])
    capsys.readouterr()
    typed = ["what did my last session cost?", "1", "/cost 7", "/cost"]
    requests, _ = program(monkeypatch, [], typed=typed)
    out = capsys.readouterr().out
    assert not requests and "$0.3000" in out.split("small")[0]
    assert f"$0.6000  {project.resolve()}" in out and "$0.9000  all folders" in out
    assert "This chat: " in out and "OpenRouter billed $0.3000" in out and "no chat '7'" in out


def test_the_way_back_names_the_folder(monkeypatch, project, capsys):  # noqa: F811
    monkeypatch.setenv("PWD", str(project))
    program(monkeypatch, says("a"), typed=["hi"])
    monkeypatch.setenv("PWD", "/")
    program(monkeypatch, says("a"), typed=["hi"])
    first, second = capsys.readouterr().out.split("To continue it, run: ")[1:]
    assert first.startswith("my-harness -c") and second.startswith(f"cd {project.resolve()} && my-harness -c")


@pytest.mark.parametrize(
    ("typed", "wish"),
    [
        ("search the web for the newest Python version", True),
        ("can you look up online who won?", True),
        ("find me the opening hours on the internet", True),
        ("google it", True),
        ("do a web search about bees", True),
        ("write a script that searches the web", False),
        ("search for the word web in the files", False),
        ("read the file on web pages", False),
        ("add online help", False),
    ],
)
def test_the_program_sees_a_wish_for_the_web(typed, wish):
    assert web_wish(typed) is wish


def has_web(request):
    return any("web_search" in str(tool.get("type")) for tool in request["tools"])


def test_web_search_in_a_chat(monkeypatch, project, capsys):  # noqa: F811
    typed = ["a", "/web", "web on", "b", "/web off", "c", "search the web for x", "no", "google it", "yes", "/web maybe"]
    requests, _ = program(monkeypatch, says(*"12345"), typed=typed)
    assert [has_web(request) for request in requests] == [False, True, False, False, True]
    assert "turned web search on" in words(requests[1]) and "turned web search off" in words(requests[2])
    assert "stays off" in words(requests[3])
    out = capsys.readouterr().out
    assert "To turn it on, type /web on" in out and "Type /web on or /web off." in out


def test_the_user_sees_each_search(monkeypatch, project, capsys):  # noqa: F811
    answer = reply(text("Here."))
    search = {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "newest python"}}
    answer.content.insert(0, type("Block", (), {"type": "server_tool_use", "to_dict": lambda self: search})())
    program(monkeypatch, [answer], ["--web"], typed=["hi"])
    shown = capsys.readouterr()
    assert '-> web_search {"query": "newest python"}' in shown.err and "Web search: on" in shown.out
