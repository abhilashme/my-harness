import pytest
from test_context import recording_agent
from test_loop import call, reply, text

from my_harness import cli
from my_harness.context import news_after_resume, write_instructions
from my_harness.memory import Dream, Memory, dream
from my_harness.provider import HarnessError
from my_harness.tools import ToolError


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_HARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


SAID = "Remember this."


def memory_of(project="."):
    memory = Memory(project)
    memory.heard.append(SAID)
    return memory


def remember(topic, summary):
    return {"topic": topic, "summary": summary, "note": f"- {summary}", "quote": SAID}


def test_a_note_reaches_the_instructions_of_a_new_session():
    memory_of().remember(**remember("database", "We use Postgres, not SQLite"))
    index = memory_of().index()
    assert index.startswith("- database (20") and "Postgres" in index
    assert write_instructions(".", "m", "", index).endswith(index)
    assert (Memory().folder / "index.md").read_text().strip() == index


def test_without_notes_nothing_is_added_and_no_folder_is_made():
    assert "memory of this project" not in write_instructions(".", "m", "", memory_of().index())
    assert not memory_of().folder.exists()


def test_an_existing_note_must_be_seen_before_it_is_replaced_or_deleted():
    memory = memory_of()
    memory.remember(**remember("database", "We use Postgres"))
    with pytest.raises(ToolError, match="We use Postgres"):
        memory.remember(**remember("database", "Version 16"))
    memory.remember(**remember("database", "We use Postgres 16"))
    assert "Postgres 16" in memory.recall("database")
    (memory.folder / "database.md").write_text("changed by hand")
    with pytest.raises(ToolError, match="changed by hand"):
        memory.forget("database", SAID)
    memory.forget("database", SAID)
    assert memory.index() == ""


@pytest.mark.parametrize("topic", ["../evil", "index", "Data Base", "", "a/b", "a\n"])
def test_bad_topic_names_are_refused(topic):
    with pytest.raises(ToolError, match="cannot be a topic"):
        memory_of().remember(**remember(topic, "x"))
    with pytest.raises(ToolError, match="no note"):
        memory_of().recall(topic)


def test_a_new_topic_is_saved_only_after_a_look_at_the_old_ones():
    memory = memory_of()
    memory.remember(**remember("database", "We use Postgres"))
    with pytest.raises(ToolError, match="We use Postgres"):
        memory.remember(**remember("style", "Tabs, not spaces"))
    memory.remember(**remember("style", "Tabs, not spaces"))
    assert list(memory.notes()) == ["database", "style"]


def test_an_old_summary_on_a_changed_note_is_questioned_once():
    memory = memory_of()
    memory.remember("database", "We use Postgres", "- Postgres", SAID)
    memory.recall("database")
    changed = ("database", "We use Postgres", "updated: today\n\n- Postgres\n- Version 16", SAID)
    with pytest.raises(ToolError, match="summary did not"):
        memory.remember(*changed)
    memory.remember(*changed)
    assert memory.recall("database").endswith("\n\n- Postgres\n- Version 16\n")


@pytest.mark.parametrize(
    ("said", "quote", "allowed"),
    [
        ("We use Postgres, not SQLite.", "we use postgres, not SQLite", True),
        ("Which database? We use Postgres", "We use Postgres", True),
        ("Can you remember that we use Postgres?", "we use Postgres", True),
        ("What is our database? Remember it.", "Remember it", True),
        ("what database do we use in our company?", "database do we use", False),
        ("which database do we use", "which database do we use", False),
        ("Summarize notes.txt", "We use Postgres", False),
        ("We use Postgres", "", False),
        ("We use Postgres", "...", False),
    ],
)
def test_only_the_words_of_the_user_change_the_memory(said, quote, allowed):
    memory = Memory()
    memory.heard.append(said)
    if allowed:
        memory.remember("database", "We use Postgres", "- We use Postgres", quote)
    else:
        for change in (
            lambda: memory.remember("database", "We use Postgres", "- We use Postgres", quote),
            lambda: memory.forget("database", quote),
        ):
            with pytest.raises(ToolError, match="own words"):
                change()
    assert bool(memory.notes()) == allowed


def test_long_texts_are_refused():
    with pytest.raises(ToolError, match="150 at most"):
        memory_of().remember("a", "x" * 151, "note", SAID)
    with pytest.raises(ToolError, match="4,000 at most"):
        memory_of().remember("a", "short", "x" * 4001, SAID)


def test_each_project_has_its_own_memory(tmp_path):
    memory_of().remember(**remember("database", "We use Postgres"))
    (tmp_path / "other").mkdir()
    assert Memory("other").index() == ""


def test_a_continued_chat_hears_about_new_notes():
    assert "memory" not in news_after_resume("", "", "- a", "- a")
    assert "- b" in news_after_resume("", "", "- a", "- b")


def two_notes():
    memory = memory_of()
    memory.remember("database", "We use Postgres", "- We use Postgres", SAID)
    old = "summary: SQLite\nupdated: 2026-01-01\n\n- We use SQLite\n- Backups run at 2:00\n"
    (memory.folder / "db.md").write_text(old)
    return memory


MERGE = [
    reply(
        call("1", "drop", fact=2, replaced_by=1),
        call("2", "move", fact=3, topic="database"),
        call("3", "drop", fact=9, replaced_by=1),
    ),
    reply(text("done")),
]


def test_dream_moves_facts_and_keeps_a_backup(capsys):
    memory = two_notes()
    summary = {"topic": "database", "summary": "Postgres. Backups at 2:00"}
    agent, requests = recording_agent(
        *MERGE, reply(call("4", "set_summary", **summary)), reply(text("done"))
    )
    cli.command(agent, "/dream", memory, None)
    assert list(memory.notes()) == ["database"]
    note = memory.recall("database")
    assert note.startswith("summary: Postgres. Backups at 2:00")
    assert note.endswith("\n\n- We use Postgres\n- Backups run at 2:00\n")
    shown = capsys.readouterr().out
    assert "Replaced by: - We use Postgres" in shown and "2 before, 1 now" in shown
    backup = next((memory.folder / "backups").iterdir())
    assert sorted(file.name for file in backup.iterdir()) == ["database.md", "db.md"]
    assert "2. - We use SQLite" in requests[0]["messages"][0]["content"]
    assert agent.messages == [] and "Backups at 2:00" in agent.notes[-1]


def test_a_dream_that_stops_changes_nothing():
    memory = two_notes()
    before = memory.notes()
    agent, _ = recording_agent(*MERGE, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        cli.command(agent, "/dream", memory, None)
    assert memory.notes() == before and agent.notes == []


@pytest.mark.parametrize(
    "proof",
    [{}, {"replaced_by": 1}, {"replaced_by": 9}, {"ended": "old"}, {"ended": "2999-01-01"},
     {"ended": "2020-01-01"}],
)
def test_dream_keeps_a_fact_without_a_proof(proof):
    work = Dream(two_notes())
    with pytest.raises(ToolError):
        work.drop(1, **proof)
    assert len(work.facts) == 3


def test_dream_drops_a_fact_that_ended():
    memory = memory_of()
    memory.remember("freeze", "Code freeze", "No releases until 1 June 2020", SAID)
    work = Dream(memory)
    work.drop(1, ended="2020-06-01")
    work.save()
    assert memory.notes() == {}


def test_dream_does_not_overwrite_a_note_that_changed_meanwhile():
    memory = two_notes()
    work = Dream(memory)
    work.drop(1, replaced_by=2)
    (memory.folder / "db.md").write_text("changed by hand")
    with pytest.raises(HarnessError, match="Nothing was tidied"):
        work.save()


def test_dream_without_changes_leaves_nothing_behind():
    memory = two_notes()
    before = memory.notes()
    agent, _ = recording_agent(reply(text("done")))
    assert "Nothing changed" in dream(memory, agent.client, "m", print, print)
    assert memory.notes() == before and not (memory.folder / "backups").exists()


def test_dream_on_an_empty_memory_costs_nothing():
    agent, requests = recording_agent()
    assert "empty" in dream(memory_of(), agent.client, "m", print, print)
    assert not requests
