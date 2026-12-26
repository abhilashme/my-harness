"""The agent's hands: read, write, edit, bash and find.

Each tool is a short manual that the model reads, and a method that the harness runs.
Every error says what to try next, because the model reads the error too.
"""

import fnmatch
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from .progress import Waiting
from .provider import KEY_VARIABLE

MAX_OUTPUT = 30_000  # characters returned by one tool call
MAX_LINES = 2_000  # lines returned by one read
MAX_MATCHES = 200  # results returned by one find
MAX_SEARCH_TIME = 10  # seconds for one find
MAX_SEARCH_FILE = 5_000_000  # bytes. find does not look inside larger files
MAX_TIMEOUT = 600  # seconds
SKIP_FOLDERS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
JSON_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list}


class ToolError(Exception):
    """A failure that tells the model what to do next."""


def manual(name, description, required, optional=None):
    """Build the manual. Each input is name=(type, description). An array holds strings."""
    inputs = {**required, **(optional or {})}
    properties = {k: {"type": t, "description": d} for k, (t, d) in inputs.items()}
    for entry in properties.values():
        if entry["type"] == "array":
            entry["items"] = {"type": "string"}
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


READ = manual(
    "read",
    "Read a text file. Each line starts with its number and a tab. These are not part of the "
    "file. Read a file before you edit it. For a long file, use offset and limit.",
    {"path": ("string", "File to read, relative to the project folder or absolute")},
    {
        "offset": ("integer", "First line to read, starting at 1. Default: 1"),
        "limit": ("integer", f"Number of lines to read. Default and maximum: {MAX_LINES}"),
    },
)
WRITE = manual(
    "write",
    "Create a file, or replace all of its content. Missing folders are created. To replace an "
    "existing file, read it first. To change part of a file, use edit.",
    {
        "path": ("string", "File to write"),
        "content": ("string", "The complete new content of the file"),
    },
)
EDIT = manual(
    "edit",
    "Replace exact text in a file that you have read. old_text must match the file exactly, "
    "including spaces, and must appear only once. Do not include line numbers.",
    {
        "path": ("string", "File to change"),
        "old_text": ("string", "The exact text to replace"),
        "new_text": ("string", "The text to put in its place. Empty deletes old_text"),
    },
    {"replace_all": ("boolean", "Replace every match, not only one. Default: false")},
)
BASH = manual(
    "bash",
    "Run a bash command and return its output. Simple commands that only read run at once. All "
    "others need a yes from the user, also those with $, > or &, and loops. Every command "
    "starts in the project folder, and nobody can type input. Use it to run programs and tests. Do "
    "not use it for files: use read, edit and write. To try some Python code, make no file in /tmp: "
    "send python3 - <<'EOF' with the code. Do not search with grep, rg, find or ls: use "
    "the find tool.",
    {"command": ("string", "The command to run")},
    {"timeout": ("integer", f"Seconds before it is stopped. Default: 120. Maximum: {MAX_TIMEOUT}")},
)
FIND = manual(
    "find",
    "Search the project. Always search with this tool, not with shell commands such as grep, rg, find "
    "or ls. It never needs a yes from the user inside the project. With files only, it lists the "
    "files with matching names. With text, it lists the lines that match, as path:line: content, "
    "and counts them. To find something in many files, for example every function, search with text "
    "and do not read the files one by one. "
    f"It stops at {MAX_MATCHES} results or {MAX_SEARCH_TIME} seconds. If it says that the list is not "
    "complete, search again with a smaller path, files or text. It never shows what is inside files "
    "that can hold secrets, such as .env.",
    {},
    {
        "files": ("string", "File name pattern, for example *.py or src/*.md. Default: all files"),
        "text": ("string", "Regular expression to look for inside the files"),
        "path": ("string", "Folder or file to search. Default: the project folder"),
    },
)


def check_inputs(schema, inputs):
    """Refuse inputs that do not fit the manual."""
    known = schema["properties"]
    for name in schema["required"]:
        if name not in inputs:
            raise ToolError(f"Missing input '{name}'. Send the call again with it.")
    for name, value in inputs.items():
        if name not in known:
            raise ToolError(f"Unknown input '{name}'. Use only: {', '.join(known)}.")
        kind = known[name]["type"]
        # In Python, True is also an integer, so check for that mistake.
        if not isinstance(value, JSON_TYPES[kind]) or (kind == "integer" and value is True):
            raise ToolError(f"Input '{name}' must be of type {kind}.")
        if kind == "array" and not all(isinstance(item, str) for item in value):
            raise ToolError(f"Input '{name}' must be a list of strings.")
        if kind == "integer" and value < 1:
            raise ToolError(f"Input '{name}' must be 1 or more.")


def count_files(number):
    return f"{number} file{'' if number == 1 else 's'}"


class TimeIsUp(BaseException):
    """Not an Exception, so that no other code catches it by accident."""


@contextmanager
def time_limit(seconds):
    """Stop the work inside after this time, also in the middle of one slow pattern."""
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        yield  # Windows has no such timer
        return

    def stop(number, frame):
        raise TimeIsUp

    before = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def shorten(text):
    """Keep the start and the end of a long output."""
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    cut = len(text) - 2 * half
    return f"{text[:half]}\n[{cut} characters cut. Ask for a smaller part.]\n{text[-half:]}"


OUTSIDE_PROJECT = (
    "[uvx runs pytest without this project, so the tests cannot import its code or its packages. "
    "Use: uv run pytest -q]"
)


def misses_project(command, folder):
    """Does this run the tests of a Python project with uvx, but without the project?"""
    uvx = re.search(r"\b(?:uvx|uv\s+tool\s+run)\b[^;&|\n]*\bpytest\b", command)
    if not uvx or re.search(r"--(?:with|from)", uvx[0]):
        return False
    return (Path(folder) / "pyproject.toml").is_file()


def replace_file(file, content):
    """Write the new text into a second file, then swap. So a full disk cannot destroy the old one."""
    data = content.encode()
    old = file.stat() if file.exists() else None
    if old and not os.access(file, os.W_OK):
        raise PermissionError(f"{file} is read-only")
    # A swap would break a file with two names, or change its owner.
    if old and (not file.is_file() or old.st_nlink > 1 or old.st_uid != os.getuid()):
        return _overwrite(file, data)
    new = file.with_name(f".{file.name[:50]}.{secrets.token_hex(4)}.new")
    try:
        handle = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except PermissionError:  # we may change this file, but not add one to its folder
        if old:
            return _overwrite(file, data)
        raise
    try:
        with open(handle, "wb") as opened:
            opened.write(data)
            opened.flush()
            os.fsync(opened.fileno())
        if old:
            shutil.copymode(file, new)
        os.replace(new, file)
    except BaseException:
        new.unlink(missing_ok=True)
        raise


def _overwrite(file, data):
    before = file.read_bytes() if file.is_file() else None
    try:
        file.write_bytes(data)
    except OSError:
        if before is not None:
            file.write_bytes(before)  # the old text had room before
        raise


class Tools:
    def __init__(self, folder=".", private=lambda file, folder, project: False, copies=None):
        self.copies = copies  # keeps the old text of each file, for /undo
        self.private = private  # tells find which files it may not look into
        self.folder = Path(folder).resolve()
        self.seen = {}  # path -> the content the model last saw
        self.menu = {
            "read": (READ, self.read),
            "write": (WRITE, self.write),
            "edit": (EDIT, self.edit),
            "bash": (BASH, self.bash),
            "find": (FIND, self.find),
        }

    def read(self, path, offset=1, limit=MAX_LINES):
        file = self._path(path)
        content = self._load(file)
        self.seen[file] = content
        if not content:
            return "[The file is empty.]"
        lines = content.splitlines()
        if offset > len(lines):
            raise ToolError(f"The file has only {len(lines)} lines. Use a smaller offset.")
        part = lines[offset - 1 : offset - 1 + min(limit, MAX_LINES)]
        shown = "\n".join(f"{n}\t{line}" for n, line in enumerate(part, offset))
        last = offset + len(part) - 1
        if last < len(lines):
            shown += f"\n[Lines {offset} to {last} of {len(lines)}. Use offset={last + 1} for more.]"
        return shorten(shown)

    def write(self, path, content):
        file = self._path(path)
        if file.exists():
            self._must_be_seen(file, path)
        self._save(file, content)
        return f"Wrote {path}."

    def edit(self, path, old_text, new_text, replace_all=False):
        file = self._path(path)
        content = self._must_be_seen(file, path)
        if not old_text:
            raise ToolError("old_text is empty. Send the text to replace, or use write.")
        if old_text == new_text:
            raise ToolError("old_text and new_text are the same. Change new_text.")
        if "\r\n" in content:  # Windows line endings, which the model does not see
            old_text, new_text = (
                t.replace("\r\n", "\n").replace("\n", "\r\n") for t in (old_text, new_text)
            )
        count = content.count(old_text)
        if count == 0:
            raise ToolError(
                f"That text is not in {path}. Read the file again and copy the text exactly, "
                "without line numbers."
            )
        if count > 1 and not replace_all:
            raise ToolError(
                f"That text appears {count} times. Add more surrounding lines to old_text, "
                "or set replace_all to true."
            )
        self._save(file, content.replace(old_text, new_text))
        return f"Replaced {count} match{'es' if count > 1 else ''} in {path}."

    def bash(self, command, timeout=120):
        text, code = self.run(command, min(timeout, MAX_TIMEOUT))
        if code == 0 and "error" not in text:
            return text
        hint = f"\n{OUTSIDE_PROJECT}" if misses_project(command, self.folder) else ""
        return f"{text}{hint}" + (f"\n[Exit code {code}]" if code else "")

    def run(self, command, timeout):
        """Run a command and return its output and its exit code."""
        # Commands do not need the API key, so they do not get it.
        env = {k: v for k, v in os.environ.items() if k != KEY_VARIABLE}
        process = subprocess.Popen(
            ["bash", "-c", command],
            cwd=self.folder,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # lets us stop the command and everything it started
        )
        try:
            with Waiting("Running a command"):
                output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._stop(process)
            raise ToolError(
                f"Stopped after {timeout} seconds. Set a longer timeout, or send the output of "
                "a background program to a file."
            )
        except BaseException:  # Ctrl-C
            self._stop(process)
            raise
        text = shorten(output.decode(errors="replace").rstrip()) or "[No output]"
        return text, process.returncode

    def find(self, files="*", text=None, path="."):
        place = self._path(path)
        if not place.exists():
            raise ToolError(f"{path} does not exist. Search without path to look everywhere.")
        try:
            pattern = re.compile(text) if text else None
        except re.error as error:
            raise ToolError(f"The pattern is not valid: {error}. Put \\ before ( [ . * + ?")
        found, skipped, stopped = [], {"secret": 0, "large": 0}, None
        per_file = Counter()
        try:
            with time_limit(MAX_SEARCH_TIME):
                for name, match in self._search(place, files, pattern, skipped):
                    if len(found) == MAX_MATCHES:
                        stopped = f"{MAX_MATCHES} results"
                        break
                    if sum(map(len, found)) + len(match) > MAX_OUTPUT:
                        stopped = f"{MAX_OUTPUT:,} characters"
                        break
                    found.append(match)
                    per_file[name] += 1
        except TimeIsUp:
            stopped = f"{MAX_SEARCH_TIME} seconds"
        if not found and not stopped:
            found.append("No matches. Try a shorter pattern or another folder.")
        elif pattern and not stopped and len(found) > 1:
            # Models count long lists badly, so count for them.
            counts = ", ".join(f"{name} {count}" for name, count in per_file.items())
            found.append(f"[{len(found)} matches: {counts}]")
        elif not pattern and not stopped and len(found) > 1:
            found.append(
                f"[{len(found)} files. To find or count something inside them, do not read them one "
                "by one: call find again with text.]"
            )
        if stopped:
            found.append(
                f"[Stopped at {stopped}, so this list is not complete. Narrow the search: use a "
                "smaller folder in path, a name pattern in files, or a more exact and simple text.]"
            )
        if skipped["secret"]:
            found.append(
                f"[Did not look inside {count_files(skipped['secret'])} that can hold secrets. Search never "
                "shows their content. Do not try another way. Tell the user.]"
            )
        if skipped["large"]:
            found.append(f"[Did not look inside {count_files(skipped['large'])} over 5 MB.]")
        return "\n".join(found)

    def _search(self, place, files, pattern, skipped):
        """Give the results one by one, so that a limit can stop the work at any time."""
        folder = place if place.is_dir() else place.parent
        globs = {files, files.replace("**/", "")}
        for file in self._walk(folder) if place.is_dir() else [place]:
            name = os.path.relpath(file, self.folder)
            inside = file.relative_to(folder).as_posix()
            if not any(fnmatch.fnmatch(n, g) for n in (inside, name, file.name) for g in globs):
                continue
            if pattern is None:
                yield name, name
            elif self.private(file, folder, self.folder):
                skipped["secret"] += 1
            else:
                try:
                    if not file.is_file():
                        continue  # for example a pipe, which would wait forever
                    if file.stat().st_size > MAX_SEARCH_FILE:
                        skipped["large"] += 1
                        continue
                    lines = file.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeDecodeError):
                    continue  # not a readable text file
                for n, line in enumerate(lines, 1):
                    if pattern.search(line):
                        yield name, f"{name}:{n}: {line[:300]}"

    def _path(self, path):
        return (self.folder / Path(path).expanduser()).resolve()

    def _walk(self, folder):
        for root, folders, names in os.walk(folder):
            folders[:] = sorted(set(folders) - SKIP_FOLDERS)
            yield from (Path(root) / name for name in sorted(names))

    def _load(self, file):
        if file.is_dir():
            raise ToolError(f"{file} is a folder. Use find to list its files.")
        try:
            with open(file, encoding="utf-8", newline="") as handle:
                return handle.read()
        except FileNotFoundError:
            raise ToolError(f"{file} does not exist. Use find to look for the right path.")
        except UnicodeDecodeError:
            raise ToolError(f"{file} is not a text file. Use bash to inspect it.")

    def _save(self, file, content):
        if self.copies:
            self.copies.keep(file, self._load(file) if file.exists() else None, content)
        file.parent.mkdir(parents=True, exist_ok=True)
        replace_file(file, content)
        self.seen[file] = content

    def _must_be_seen(self, file, path):
        content = self._load(file)
        if file not in self.seen:
            raise ToolError(f"You have not read {path} yet. Read it first, then try again.")
        if self.seen[file] != content:
            raise ToolError(f"{path} changed after you read it. Read it again, then try again.")
        return content

    def _stop(self, process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        process.stdout.close()
