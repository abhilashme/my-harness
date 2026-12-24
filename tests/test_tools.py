import time

import pytest

from my_harness.provider import KEY_VARIABLE
from my_harness.tools import EDIT, READ, ToolError, Tools, check_inputs


@pytest.fixture
def tools(tmp_path):
    (tmp_path / "a.py").write_text("one\ntwo\ntwo\n")
    return Tools(tmp_path)


def test_edit_needs_a_read_first(tools):
    with pytest.raises(ToolError, match="Read it first"):
        tools.edit("a.py", "one", "1")
    with pytest.raises(ToolError, match="Read it first"):
        tools.write("a.py", "new")


def test_edit_replaces_exact_text(tools):
    assert tools.read("a.py") == "1\tone\n2\ttwo\n3\ttwo"
    tools.edit("a.py", "one", "1")
    assert (tools.folder / "a.py").read_text() == "1\ntwo\ntwo\n"
    with pytest.raises(ToolError, match="appears 2 times"):
        tools.edit("a.py", "two", "2")
    with pytest.raises(ToolError, match="Read the file again"):
        tools.edit("a.py", "three", "3")
    tools.edit("a.py", "two", "2", replace_all=True)
    assert (tools.folder / "a.py").read_text() == "1\n2\n2\n"


def test_edit_refuses_a_file_that_changed_after_the_read(tools):
    tools.read("a.py")
    (tools.folder / "a.py").write_text("one, changed by you\n")
    with pytest.raises(ToolError, match="changed after you read it"):
        tools.edit("a.py", "one", "1")


def test_edit_keeps_windows_line_endings(tools):
    file = tools.folder / "w.txt"
    file.write_bytes(b"a\r\nb\r\nc\r\n")
    tools.read("w.txt")
    tools.edit("w.txt", "a\nb", "x\ny")
    assert file.read_bytes() == b"x\r\ny\r\nc\r\n"


def test_read_long_files_in_parts(tools):
    tools.write("long.txt", "\n".join(str(n) for n in range(1, 2501)))
    assert "Use offset=2001 for more" in tools.read("long.txt")
    assert tools.read("long.txt", offset=2500) == "2500\t2500"


def test_read_errors_say_what_to_do(tools):
    (tools.folder / "b.bin").write_bytes(b"\xff\xfe\x00")
    for path, advice in [("no.py", "Use find"), (".", "Use find"), ("b.bin", "Use bash")]:
        with pytest.raises(ToolError, match=advice):
            tools.read(path)


def test_bash_returns_output_and_exit_code(tools):
    assert tools.bash("echo hi") == "hi"
    assert tools.bash("echo no; exit 3") == "no\n[Exit code 3]"
    assert len(tools.bash("yes | head -c 100000")) < 31_000


def test_bash_timeout_stops_everything_it_started(tools):
    start = time.time()
    with pytest.raises(ToolError, match="longer timeout"):
        tools.bash("(sleep 3; touch late) & sleep 30", timeout=1)
    assert time.time() - start < 3
    time.sleep(2.5)
    assert not (tools.folder / "late").exists()


def test_bash_does_not_get_the_api_key(tools, monkeypatch):
    monkeypatch.setenv(KEY_VARIABLE, "secret")
    assert "secret" not in tools.bash("env")


def test_find(tools):
    tools.write("src/deep/b.py", "two = 2\n")
    tools.write("node_modules/c.py", "two\n")
    assert tools.find(files="*.py") == "a.py\nsrc/deep/b.py"
    assert tools.find(files="src/**/*.py") == "src/deep/b.py"
    assert tools.find(text="^two") == "a.py:2: two\na.py:3: two\nsrc/deep/b.py:1: two = 2"
    assert tools.find(text="zzz").startswith("No matches")
    with pytest.raises(ToolError, match="not valid"):
        tools.find(text="(")


@pytest.mark.parametrize(
    "tool, inputs, advice",
    [
        (EDIT, {"path": "a"}, "Missing input 'old_text'"),
        (READ, {"path": "a", "line": 3}, "Unknown input 'line'"),
        (READ, {"path": 5}, "must be of type string"),
        (READ, {"path": "a", "offset": True}, "must be of type integer"),
        (READ, {"path": "a", "offset": 0}, "1 or more"),
    ],
)
def test_strict_inputs(tool, inputs, advice):
    with pytest.raises(ToolError, match=advice):
        check_inputs(tool["input_schema"], inputs)
