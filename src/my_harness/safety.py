"""Decides which actions need a yes from the user.

There is no list of dangerous commands, because such a list always misses some. There is a short
list of commands that only read. Everything else needs a yes. DESIGN.md explains the rules.
"""

import re
import shlex
import shutil
import unicodedata
from fnmatch import fnmatch
from pathlib import Path

from .provider import HarnessError
from .tools import ToolError

# Files that often hold passwords or keys. Upper and lower case do not matter.
SECRETS = [
    ".env", ".env.*", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.kdbx", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", "_netrc", ".npmrc", ".pypirc",
    ".pgpass", ".htpasswd", ".git-credentials", "credentials", "credentials.*", "secrets",
    "secrets.*", "secret.*", "service-account*.json", ".ssh", ".aws", ".gnupg", ".kube", ".docker",
]  # fmt: skip
NOT_SECRET = [".env.example", ".env.sample", ".env.template"]

# Commands that only read, with the options that keep them that way: letters, then long options.
READ_ONLY = {
    "pwd": ("", ()),
    "ls": ("aAlhrtRSF1d", ("--all",)),
    "cat": ("nbA", ()),
    "head": ("nc", ("--lines",)),
    "tail": ("nc", ("--lines",)),
    "wc": ("lwcm", ()),
    "nl": ("ba", ()),
    "grep": ("inclvwxEFoqshHABCme", ("--color", "--count", "--ignore-case", "--line-number")),
    "sort": ("nruk", ()),
    "cut": ("dfcs", ()),
    "tr": ("dsc", ()),
    "diff": ("uqwbB", ()),
    "cmp": ("s", ()),
    "stat": ("", ()),
    "du": ("shac", ()),
    "tree": ("aLdI", ()),
    "basename": ("", ()),
    "dirname": ("", ()),
    "realpath": ("", ()),
    "find": (
        "",
        ("-name", "-iname", "-path", "-type", "-maxdepth", "-mindepth", "-size", "-mtime", "-not")
        + ("-o", "-a", "-print"),
    ),
}
HARMLESS = {"echo", "true", "false", "whoami", "which"}  # they open no files
VERSIONS = {"python", "python3", "node", "npm", "uv", "git", "pytest", "ruff"}
GIT = {
    "status": ("sb", ("--short", "--branch", "--porcelain")),
    "log": ("n", ("--oneline", "--stat", "--graph", "--all", "--decorate", "--name-only")),
    "diff": ("", ("--stat", "--cached", "--staged", "--name-only", "--name-status")),
    "show": ("", ("--stat", "--name-only", "--oneline")),
    "ls-files": ("", ()),
    "branch": ("avr", ("--show-current", "--all")),
    "rev-parse": ("", ("--show-toplevel", "--abbrev-ref", "--short")),
}
NO_FILES = {"remember", "recall", "forget"}  # they reach only the memory, which has its own checks


class Unclear(Exception):
    """A command that we cannot check part by part."""


class Gate:
    """Call it with a tool call. It returns if the call may run, and raises ToolError if not."""

    def __init__(self, folder=".", allow=(), ask=None, tell=lambda text: None):
        self.folder = Path(folder).resolve()
        # In the home folder, "inside the project" would mean all of your files.
        self.too_wide = Path.home().resolve().is_relative_to(self.folder)
        self.allowed = [read_rule(rule) for rule in allow]
        self.ask = ask  # shows the action to the user and returns True for yes. None: nobody there
        self.tell = tell  # shows a refusal to the user

    def __call__(self, call):
        name, inputs = call["name"], call["input"]
        reasons, ways = self.check(name, inputs)
        if not reasons:
            return
        if self.ask:
            if self.ask(self.describe(name, inputs), reasons):
                return
            raise ToolError(
                "The user said no. Do not try to do the same thing in another way. Tell the user "
                "what is not done, and wait for the next message."
            )
        how = (
            "To allow it next time, the user can add: " + " ".join(f"--allow {w}" for w in ways)
            if ways
            else "It cannot be allowed in advance. The user can do this task in chat instead: "
            "start my-harness without -p, and it will ask."
        )
        why = " ".join(visible(reason) for reason in reasons)
        self.tell(f"[Refused, because nobody is here to say yes. {why} {how}]")
        raise ToolError(
            f"Refused: this action needs a yes from the user, and nobody is here to answer. {why} "
            f"{how} Do not try to do the same thing in another way. Finish what you can, then "
            "tell the user what is not done and how to allow it."
        )

    def check(self, name, inputs):
        """Return the reasons to ask, and how to allow the action in advance."""
        if name in NO_FILES:
            return [], []
        if name == "bash":
            return self._check_command(inputs["command"])
        if name not in ("read", "find", "write", "edit"):
            return [f"'{name}' is a tool that the safety check does not know."], []
        path = inputs.get("path", ".")
        reasons = [self._check_path(path, [self.folder])]
        if name in ("write", "edit"):
            reasons += [self._check_change(path), self._check_emptied(name, path, inputs)]
        return [reason for reason in reasons if reason], []

    def describe(self, name, inputs):
        """The exact action, with nothing hidden."""
        if name == "bash":
            return f"Run this command:\n\n{box(inputs['command'])}"
        lines = [f"Use the tool '{visible(name)}':"]
        for key, value in inputs.items():
            lines.append(f"\n{visible(key)}:\n{box(str(value))}")
        if "path" in inputs:
            # The real place, also when the path goes through a link or contains "..".
            lines.append(f"\nThe real path is:\n{box(str(self._resolve(inputs['path'])))}")
        return "\n".join(lines)

    # Files

    def _resolve(self, path, base=None):
        try:
            return ((base or self.folder) / Path(path).expanduser()).resolve()
        except (OSError, RuntimeError, ValueError):
            return None

    def _check_path(self, path, bases):
        """Is this path in the project and not a secret? It must hold for each start folder."""
        for base in bases:
            full = self._resolve(path, base)
            if full is None:
                return "The path is not clear."
            if full == Path("/dev/null"):
                continue
            if self.too_wide:
                return "You started the agent in your home folder or above it, so it always asks."
            if not full.is_relative_to(self.folder):
                return f"This is outside the project: {full}."
            if is_secret(full.relative_to(self.folder)) or is_secret(Path(path)):
                return f"This file can hold passwords or keys: {path}."
        return None

    def _check_change(self, path):
        """Some files in the project can run commands or change the agent itself."""
        full = self._resolve(path)
        if full is None or not full.is_relative_to(self.folder):
            return None  # already refused above
        parts = [part.casefold() for part in full.relative_to(self.folder).parts]
        if ".git" in parts:
            return "Files in .git can make git run commands."
        if parts == ["agents.md"]:
            return "AGENTS.md gives orders to the agent in every later session."
        return None

    def _check_emptied(self, name, path, inputs):
        """To empty a file is to delete its content."""
        full = self._resolve(path)
        try:
            old = full.read_text(encoding="utf-8") if full and full.is_file() else ""
        except (OSError, UnicodeDecodeError):
            old = "?"
        if name == "write":
            new = inputs["content"]
        else:
            new = old.replace(inputs["old_text"], inputs["new_text"]) if inputs["old_text"] else old
        return "This empties the file." if old.strip() and not new.strip() else None

    # Commands

    def _check_command(self, command):
        notes = strange_letters(command)
        try:
            parts = split_command(command)
        except Unclear as error:
            return [f"{error} So I cannot check each part of the command."] + notes, []
        reasons, ways = list(notes), []
        folders = [self.folder]  # where the command can be. A cd adds a folder
        for words, patterns in parts:
            if any(words[: len(rule)] == rule for rule in self.allowed):
                continue
            reason = self._check_words(words, patterns, folders)
            if reason:
                reasons.append(reason)
                ways.append(shlex.quote(visible(shlex.join(words))))
        return reasons, ways if len(reasons) == len(ways) else []

    def _check_words(self, words, patterns, folders):
        """Return why one simple command is not safe, or None."""
        name, rest = words[0], words[1:]
        program = shutil.which(name)
        if program and Path(program).resolve().is_relative_to(self.folder):
            return f"'{name}' is a program from the project itself."
        if name in VERSIONS and rest == ["--version"]:
            return None
        if patterns:
            return f"'{name}' gets a pattern such as *, which can match any file."
        if name == "cd":
            if len(rest) != 1 or rest[0].startswith("-"):
                return "This cd can leave the project."
            reason = self._check_path(rest[0], folders)
            folders += [f for f in (self._resolve(rest[0], b) for b in list(folders)) if f]
            return reason
        if name in HARMLESS:
            return None
        if name == "git" and rest and rest[0] in GIT:
            letters, options = GIT[rest[0]]
            name, rest = f"git {rest[0]}", rest[1:]
            if name == "git branch" and any(not word.startswith("-") for word in rest):
                return "This can create a branch."
        elif name in READ_ONLY:
            letters, options = READ_ONLY[name]
        else:
            name = " ".join(words[:2]) if name == "git" else name
            return f"'{name}' is not on the list of commands that only read."
        for word in rest:
            if word in ("-", "--") or (name == "find" and re.fullmatch(r"-\d+", word)):
                continue
            if word.startswith("-"):
                option, _, value = word.partition("=")
                short = name != "find" and not word.startswith("--")
                used = re.findall(r"[A-Za-z]", word)
                if option not in options and not (short and all(c in letters for c in used)):
                    return f"'{name}' has an option that is not on the safe list: {word}."
                word = value or "."
            # Git writes a file in an older version as VERSION:FILE.
            for path in {word, word.rpartition(":")[2]} if name.startswith("git") else {word}:
                if reason := self._check_path(path or ".", folders):
                    return reason
        return None


def read_rule(rule):
    """Turn --allow "pytest -q" into words."""
    try:
        parts = split_command(rule)
    except Unclear as error:
        raise HarnessError(f"--allow {rule!r} does not work. {error}")
    if len(parts) != 1 or parts[0][1]:
        raise HarnessError(f"--allow {rule!r} does not work. Give the start of one command.")
    return parts[0][0]


def is_secret(path):
    for part in path.parts:
        part = part.casefold()
        if part not in NOT_SECRET and any(fnmatch(part, pattern) for pattern in SECRETS):
            return True
    return False


def private(file, folder):
    """Files that find must not look into: secrets, and links that leave the folder."""
    real = file.resolve()
    if not real.is_relative_to(folder):
        return True
    return is_secret(file.relative_to(folder)) or is_secret(real.relative_to(folder))


def split_command(command):
    """Split a bash command into simple commands: (words, does it have a pattern such as *).

    Raise Unclear for everything that can hide another action, such as $(...) or > file.
    """
    parts, words, word, patterns, quote = [], [], None, False, ""
    i = 0

    def end_word():
        nonlocal word
        if word is not None:
            words.append(word)
        word = None

    def end_command():
        nonlocal words, patterns
        end_word()
        if words:
            parts.append((words, patterns))
        words, patterns = [], False

    while i < len(command):
        char, rest = command[i], command[i:]
        if char != "\n" and char != "\t" and visible(char) != char:
            raise Unclear("It contains hidden characters.")
        if quote:
            if char == quote:
                quote = ""
            elif quote == '"' and char in "$`\\":
                raise Unclear(f"It contains {char}, which can hide another action.")
            else:
                word += char
        elif char in "'\"":
            quote, word = char, word or ""
        elif char in " \t":
            end_word()
        elif match := re.match(r"&?>\s*/dev/null(?=[\s;|&]|$)|>&[12](?=[\s;|&]|$)", rest):
            if word in ("1", "2") and command[i - 1] in "12":
                word = None  # the number belongs to the >
            end_word()
            i += len(match[0])
            continue
        elif match := re.match(r"&&|\|\||[;\n]|\|(?!&)", rest):
            end_command()
            i += len(match[0])
            continue
        elif char == "&":
            raise Unclear("It starts something in the background with &.")
        elif char in "<>":
            raise Unclear(f"It writes or reads a file with {char}.")
        elif char in "$`\\(){}" or (char == "#" and word is None):
            raise Unclear(f"It contains {char}, which can hide another action.")
        elif char == "~" and (not word or word[-1] in "=:"):
            raise Unclear("It contains ~, which means a home folder.")
        else:
            patterns = patterns or char in "*?["
            word = (word or "") + char
        i += 1
    if quote:
        raise Unclear("A quote is not closed.")
    end_command()
    if not parts:
        raise Unclear("It is empty.")
    return parts


# Hidden tricks

BLANK = set("\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")  # letters that show nothing


def visible(text):
    """Write hidden characters, long runs of spaces and many empty lines as words."""
    shown = "".join(char if is_plain(char) else name_of(char) for char in text)
    shown = re.sub(r" {9,}", lambda m: f"[{len(m[0])} spaces]", shown)
    return re.sub(r"\n(?: *\n){3,}", lambda m: f"\n[{m[0].count(chr(10)) - 1} empty lines]\n", shown)


def is_plain(char):
    if char in "\n ":
        return True
    selector = "\ufe00" <= char <= "\ufe0f" or "\U000e0100" <= char <= "\U000e01ef"
    return unicodedata.category(char)[0] in "LMNPS" and char not in BLANK and not selector


def name_of(char):
    known = {"\t": "TAB", "\r": "CARRIAGE RETURN", "\x1b": "ESCAPE"}
    name = known.get(char) or unicodedata.name(char, "CONTROL CHARACTER")
    return f"[U+{ord(char):04X} {name}]"


def strange_letters(command):
    """Letters from other alphabets can look like English ones."""
    letters = sorted({c for c in command if ord(c) > 127 and is_plain(c)})[:5]
    if not letters:
        return []
    names = ", ".join(f"{c} is {unicodedata.name(c, 'unknown')}" for c in letters)
    return [f"Look closely, it contains unusual characters: {names}."]


def box(text):
    """Mark each line, so that text from the model cannot look like text from the program."""
    return "\n".join(f"  | {line}" for line in visible(text).split("\n"))


def clean(text):
    """Remove the power of control characters in an answer. They could change what you see."""
    return "".join(
        name_of(c) if unicodedata.category(c) == "Cc" and c not in "\n\t" else c for c in text
    )
