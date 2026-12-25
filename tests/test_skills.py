import json

import pytest
from test_loop import reply, text
from test_safety import project  # noqa: F401  (a folder with app.py, .env and links)
from test_sessions import run_cli

from my_harness.safety import Gate
from my_harness.skills import MAX_DESCRIPTION, find_skills, list_skills, read_frontmatter


def add(project, place, head, body="BODY"):  # noqa: F811
    folder = project / place
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\n{head}\n---\n\n{body}\n")


@pytest.mark.parametrize(
    ("block", "description"),
    [
        ("description: Use it: for poems", "Use it: for poems"),
        ('description: "Say \\"hi\\""  ', 'Say "hi"'),
        ("description: 'It''s'", "It's"),
        ("description: a # comment", "a"),
        ("description: >-\n  two\n  lines\nother: x", "two lines"),
        ("description: |\n  two\n\n  lines", "two  lines"),
        ("description: one\n  two", "one two"),
        ("description:\n  below", "below"),
        ("metadata:\n  description: inner\ndescription: outer", "outer"),
    ],
)
def test_frontmatter(block, description):
    fields = read_frontmatter(f"---\nname: x\n{block}\n---\nBODY")
    assert fields["description"] == description and fields["name"] == "x"
    assert read_frontmatter(f"---\r\n{block}\r\n---\r\n".replace("\n\n", "\n"))["description"]


def test_all_three_places(project):  # noqa: F811
    add(project, "skills/b", "name: b\ndescription: one")
    add(project, ".claude/skills/a", "description: two")
    add(project, ".agents/skills/c", "name: b\ndescription: not the first")
    found = find_skills(project)
    assert [(s.name, s.description) for s in found] == [("a", "two"), ("b", "one")]
    shown = list_skills(found)
    assert "- a: two (file: .claude/skills/a/SKILL.md)" in shown and "BODY" not in shown


def test_skills_that_do_not_load(project):  # noqa: F811
    add(project, "skills/empty", "name: empty")
    add(project, "skills/user-only", "description: x\ndisable-model-invocation: true")
    (project / "skills/plain").mkdir()
    (project / "skills/plain/SKILL.md").write_text("no block")
    for name, target in (("link", ".env"), ("out", "../outside.txt")):
        (project / "skills" / name).mkdir()
        (project / "skills" / name / "SKILL.md").symlink_to(project / target)
    told = []
    assert find_skills(project, told.append) == [] and list_skills([]) == ""
    assert len(told) == 4 and "hunter2" not in str(told)


def test_long_and_hidden_text(project):  # noqa: F811
    add(project, "skills/a", "description: " + "x" * 5000)
    add(project, "skills/b", "description: hi\u202e\x1b there")
    a, b = find_skills(project)
    assert len(a.description) == MAX_DESCRIPTION and "ESCAPE" in b.description
    told = []
    assert list_skills([a] * 100, told.append).count("\n- ") < 100 and "Too many" in told[0]


def test_the_instructions_hold_only_the_list(monkeypatch, project):  # noqa: F811
    add(project, "skills/haiku", "name: haiku\ndescription: Use for poems.", "SECRET-BODY")
    sent = run_cli(monkeypatch, [reply(text("a"))], "-p", "one")[0]
    assert "- haiku: Use for poems." in sent["system"] and "SECRET-BODY" not in json.dumps(sent)
    add(project, "skills/rap", "name: rap\ndescription: Use for songs.")
    sent = run_cli(monkeypatch, [reply(text("b"))], "-c", "-p", "two")[0]
    assert "rap" not in sent["system"] and "- rap: Use for songs." in sent["messages"][-1]["content"]
    sent = run_cli(monkeypatch, [reply(text("c"))], "-c", "-p", "three")[0]
    assert "system" in sent


def test_the_agent_may_read_a_skill_but_asks_before_it_writes_one(project):  # noqa: F811
    for place in ("skills/x", ".claude/skills/x", ".agents/skills/x"):
        gate = Gate(project)
        assert not gate.check("read", {"path": f"{place}/SKILL.md"})[0]
        assert gate.check("write", {"path": f"{place}/SKILL.md", "content": "x"})[0]
