"""The agent's hands: read, write, edit, bash and find.

Each tool is a short manual that the model reads, and a method that the harness runs.
Every error says what to try next, because the model reads the error too.
"""

import fnmatch
import os
import re
import signal
import subprocess
from pathlib import Path

from .provider import KEY_VARIABLE

MAX_OUTPUT = 30_000  # characters returned by one tool call
MAX_LINES = 2_000  # lines returned by one read
MAX_MATCHES = 200  # results returned by one find
MAX_TIMEOUT = 600  # seconds
SKIP_FOLDERS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
JSON_TYPES = {"string": str, "integer": int, "boolean": bool}


class ToolError(Exception):
    """A failure that tells the model what to do next."""


def manual(name, description, required, optional=None):
    """Build the manual. Each input is name=(type, description)."""
    inputs = {**required, **(optional or {})}
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": {k: {"type": t, "description": d} for k, (t, d) in inputs.items()},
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
    "others need a yes from the user, also those with $, > or a pattern such as *. Every command "
    "starts in the project folder, and "
    "nobody can type input. Use it to run programs and tests. Use read, edit and find for files.",
    {"command": ("string", "The command to run")},
    {"timeout": ("integer", f"Seconds before it is stopped. Default: 120. Maximum: {MAX_TIMEOUT}")},
)
FIND = manual(
    "find",
    "Search the project. With files only, list the files with matching names. With text, list "
    "the lines that match, as path:line: content.",
    {},
    {
        "files": ("string", "File name pattern, for example *.py or src/*.md. Default: all files"),
        "text": ("string", "Regular expression to look for inside the files"),
        "path": ("string", "Folder to search. Default: the project folder"),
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
        if kind == "integer" and value < 1:
            raise ToolError(f"Input '{name}' must be 1 or more.")


def shorten(text):
    """Keep the start and the end of a long output."""
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    cut = len(text) - 2 * half
    return f"{text[:half]}\n[{cut} characters cut. Ask for a smaller part.]\n{text[-half:]}"


class Tools:
    def __init__(self, folder=".", private=lambda file, folder: False):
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
        timeout = min(timeout, MAX_TIMEOUT)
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
        return text if process.returncode == 0 else f"{text}\n[Exit code {process.returncode}]"

    def find(self, files="*", text=None, path="."):
        folder = self._path(path)
        if not folder.is_dir():
            raise ToolError(f"{path} is not a folder. To look inside a file, use read.")
        try:
            pattern = re.compile(text) if text else None
        except re.error as error:
            raise ToolError(f"The pattern is not valid: {error}. Put \\ before ( [ . * + ?")
        found, skipped = [], 0
        for file in self._walk(folder):
            name = os.path.relpath(file, self.folder)
            inside = file.relative_to(folder).as_posix()
            globs = {files, files.replace("**/", "")}
            if not any(fnmatch.fnmatch(n, g) for n in (inside, name, file.name) for g in globs):
                continue
            if pattern is None:
                found.append(name)
            elif self.private(file, folder):
                skipped += 1
            else:
                try:
                    lines = file.read_text().splitlines()
                except (OSError, UnicodeDecodeError):
                    continue  # not a readable text file
                found += [
                    f"{name}:{n}: {line[:300]}"
                    for n, line in enumerate(lines, 1)
                    if pattern.search(line)
                ]
            if len(found) > MAX_MATCHES:
                found = found[:MAX_MATCHES] + ["[More matches exist. Use a narrower search.]"]
                break
        if skipped:
            found.append(f"[Did not look inside {skipped} files that can hold secrets.]")
        return shorten("\n".join(found)) or "No matches. Try a shorter pattern or another folder."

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
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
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
