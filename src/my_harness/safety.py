"""Decides which actions need a yes, and who gives it: the user or the AI judge.

There is no list of dangerous commands, because such a list always misses some. There is a short
list of commands that only read. Everything else needs a yes. DESIGN.md explains the rules.
"""

import os
import re
import shlex
import shutil
import unicodedata
from fnmatch import fnmatch
from itertools import islice
from pathlib import Path
from typing import NamedTuple

from .provider import HarnessError
from .tools import SKIP_FOLDERS, ToolError

# Files that often hold passwords or keys. Upper and lower case do not matter.
SECRETS = [
    ".env", ".env.*", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.kdbx", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", "_netrc", ".npmrc", ".pypirc",
    ".pgpass", ".htpasswd", ".git-credentials", "credentials", "credentials.*", "secrets",
    "secrets.*", "secret.*", "service-account*.json", ".ssh", ".aws", ".gnupg", ".kube", ".docker",
]  # fmt: skip
NOT_SECRET = [".env.example", ".env.sample", ".env.template"]

# Files that other programs run or obey later, often without a word to you.
RUN_LATER = [
    ".git", ".github", ".gitlab-ci.yml", ".circleci", ".husky", ".githooks", ".gitconfig",
    ".pre-commit-config.yaml", ".vscode", ".idea", ".devcontainer", ".claude", ".cursor", ".mcp.json",
    ".agents", "skill.md",
    "agents.md", "claude.md", "makefile", "gnumakefile", "justfile", "package.json", "conftest.py",
    "setup.py", "sitecustomize.py", "usercustomize.py", "*.pth", ".bashrc", ".bash_profile",
    ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zshenv", ".zprofile", ".zlogin", ".zlogout",
    "config.fish", "launchagents", "launchdaemons", "autostart", "crontab", "cron.*", "systemd",
]  # fmt: skip
# Commands that show secrets or set up something that runs later, without the name of a file.
SPECIAL = re.compile(
    r"(?:^|[;&|(\n]\s*)(?:(?:env|set|export|declare)\s*(?:$|[;&|>)\n])"
    r"|(?:printenv|security|crontab|at|batch|launchctl|systemctl)\b)"
    r"|\b(?:environ|getenv|process\.env|auth\s+token|hookspath)\b|\bgit\b[^;&|\n]*\sconfig\b",
    re.IGNORECASE,
)
# Searches that read a whole folder, also when the command does not name it.
WHOLE_FOLDER = re.compile(r"\b(?:rg|ag|ack)\s|\bgrep\b[^;&|\n]*\s-(?:\w*[rR]|-\w*recursive)")
MAX_FILES = 5_000

MODES = {
    "ask": "you decide about every risky action",
    "judge": "an AI judge decides, and asks you when it is not sure",
    "all": "every action runs without a question",
}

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
HARMLESS = {"echo", "true", "false", "whoami", "which", "sleep"}  # they open no files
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
SEARCH = re.compile(r"\b(?:grep|rg|find)\b")
USE_FIND = " To search or count in the project, use the find tool with text. It needs no yes."
# They reach only the memory, which has its own checks, the user, or a helper that can only read.
NO_FILES = {"remember", "recall", "forget", "ask", "subagent"}


# TERM=xterm python3 game.py or timeout 5 python3 game.py runs only python3. PATH and others are not
# here, because they can make another program run.
SETTINGS = re.compile(
    r"(?:TERM|COLUMNS|LINES|LANG|LC_ALL|NO_COLOR|CI|PYTHONUNBUFFERED|PYTHONDONTWRITEBYTECODE"
    r"|PYTHONIOENCODING|SDL_VIDEODRIVER|SDL_AUDIODRIVER)=[\w.:-]*"
)
OWN_CODE = re.compile(r"PYTHONPATH=(?:\.|src|\./src)")  # only with a command that the user allowed
SAFE_NAMES = r"['\"](?:TERM|COLUMNS|LINES|LANG|NO_COLOR|SDL_VIDEODRIVER|SDL_AUDIODRIVER)['\"]"
SAFE_ENVIRON = re.compile(rf"\benviron(?:\.(?:get|setdefault|pop)\(|\[)\s*{SAFE_NAMES}")
KEYWORDS = set("if then else elif fi for while until do done case esac select function time coproc [[ !".split())


def unwrap(words):
    """Take away what only surrounds a command. Return the command, and if its own code gets a path."""
    rest, own = list(words), False
    if rest[0] == "env" and len(rest) > 1 and "=" in rest[1]:
        rest = rest[1:]
    while rest:
        if SETTINGS.fullmatch(rest[0]) or OWN_CODE.fullmatch(rest[0]):
            own = own or bool(OWN_CODE.fullmatch(rest[0]))
            rest = rest[1:]
        elif rest[0] in ("timeout", "gtimeout") and len(rest) > 2 and re.fullmatch(r"[\d.]+[smh]?", rest[1]):
            rest = rest[2:]
        elif rest[:3] == ["script", "-q", "/dev/null"]:
            rest = rest[3:]
        else:
            return rest, own
    return list(words), False


def is_special(command):
    """os.environ.get('TERM') shows no secret, but os.environ can."""
    return SPECIAL.search(SAFE_ENVIRON.sub(" ", command))


# "All commands that start with rm" is too much to allow with one key. For these, the user can allow
# only the exact command. A user who really wants it can type /allow rm.
TOO_BROAD = set(
    "rm rmdir mv cp dd ln tee truncate shred sudo su doas bash sh zsh fish dash ksh eval exec source "
    ". env xargs parallel nohup nice time timeout watch command builtin find sed awk curl wget ssh scp "
    "sftp rsync nc telnet ftp kill killall pkill chmod chown chgrp crontab at launchctl osascript open "
    "security defaults diskutil systemctl docker podman kubectl terraform aws gcloud az gh brew apt "
    "apt-get".split()
)
RISKY_PARTS = set(
    "push reset clean checkout restore switch rebase filter-branch stash rm publish deploy login "
    "logout unpublish config remote".split()
)
FILES_FOLLOW = {"mkdir", "touch", "pytest", "python", "python3", "node", "ruby"}  # no subcommands
RUNNERS = {("uv", "run"), ("npm", "run"), ("pnpm", "run"), ("yarn", "run"), ("poetry", "run")}


class Offer(NamedTuple):
    """Something that the user can allow until the program ends."""

    text: str
    starts: tuple = ()  # commands that start with these words
    exact: str = ""  # or only this command


class Unclear(Exception):
    """A command that we cannot check part by part."""


class Gate:
    """Call it with a tool call. It returns if the call may run, and raises ToolError if not."""

    def __init__(
        self, folder=".", allow=(), ask=None, tell=lambda text: None, mode="ask", judge=None
    ):
        self.folder = Path(folder).resolve()
        # In the home folder, "inside the project" would mean all of your files.
        self.too_wide = Path.home().resolve().is_relative_to(self.folder)
        self.allowed = [read_rule(rule) for rule in allow]
        self.starts, self.commands = [], set()  # what the user allowed for this session
        self.approve(None)
        self.ask = ask  # shows the action to the user and returns True for yes. None: nobody there
        self.tell = tell  # shows a refusal, or what the judge said
        self.mode = mode  # one of MODES
        self.judge = judge  # gets the action and returns a verdict and a reason
        self.sent_back = []  # commands that the agent can write in a simple way
        self.refused = {}  # what goal mode could not do: the action, and what the user can allow

    def __call__(self, call):
        try:
            self._decide(call)
        except ToolError:
            if not self.ask:
                name, inputs = call["name"], call["input"]
                action = inputs["command"] if name == "bash" else f"{name} {inputs.get('path', '')}"
                self.refused[action.strip()] = self._ways(name, inputs)
            raise

    def _decide(self, call):
        if self.mode == "all":
            return
        name, inputs = call["name"], call["input"]
        hint = USE_FIND if name == "bash" and SEARCH.search(inputs["command"]) else ""
        reasons, ways = self.check(name, inputs)
        if not reasons:
            if name == "bash":
                self.sent_back = []
            return
        if self.mode == "judge":
            if personal := self.only_user(name, inputs):
                reasons.append(f"The judge may not decide this: {personal}")
            else:
                verdict, why = self._ask_judge(name, inputs)
                if verdict == "allow":
                    return
                reasons.append(f"The judge does not decide this. {why}")
        elif self.ask:
            reasons.append("The AI judge is off. To turn it on, type /permissions judge.")
        unclear = any("So I cannot check each part" in reason for reason in reasons)
        known = [start for start in self.starts if name == "bash" and start[0] in inputs["command"]]
        command = inputs.get("command", "")
        again = command in self.sent_back or len(self.sent_back) > 1
        if self.ask and unclear and not again and not self._names_secret(command):
            # A complicated form should not cost the user a question, if a simple one does the same.
            self.sent_back.append(command)
            allowed = "".join(
                f"The user allowed commands that start with: {visible(shlex.join(start))}. " for start in known[:1]
            )
            raise ToolError(
                f"Not run yet. {' '.join(visible(reason) for reason in reasons)} "
                f"{allowed}Do the same in a simple way:\n"
                "- To make or change a file, use the write or edit tool, in the project and not in /tmp.\n"
                "- To try some Python code, no file is necessary: python3 - <<'EOF' ... EOF\n"
                "- Send simple commands, one for each call. The output and the exit code come back to "
                "you anyway.\nIf the user wants exactly this command, or if there is no simple way, send "
                f"the same command again now. Then the user gets a question.{hint}"
            )
        self.sent_back = []
        if self.ask:
            if known:
                reasons.append(f"You allowed {visible(shlex.join(known[0]))}, but this command does more.")
            answer = self.ask(self.describe(name, inputs), reasons, self.offers(name, inputs))
            if isinstance(answer, Offer):
                self.remember(answer)
            if answer:
                return
            raise ToolError(
                "The user said no. Do not try to do the same thing in another way. Tell the user "
                f"what is not done, and wait for the next message.{hint}"
            )
        how = (
            "To allow it next time, the user can add: " + " ".join(f"--allow {w}" for w in ways)
            if ways
            else "It cannot be allowed in advance. The user can do this task in chat instead: "
            "start my-harness without -p, and it will ask."
        )
        why = " ".join(visible(reason) for reason in reasons)
        self.tell(f"[Refused, because nobody is here to say yes. {why} {how}]")
        if unclear:
            # Only the form is the problem. Simple commands go through the same check.
            raise ToolError(
                f"Refused: {why} Send it again as simple commands, one for each call, without this "
                f"part. The safety check then looks at each of them.{hint}"
            )
        raise ToolError(
            f"Refused: this action needs a yes from the user, and nobody is here to answer. {why} "
            f"{how} Do not try to do the same thing in another way. Finish what you can, then "
            f"tell the user what is not done and how to allow it.{hint}"
        )

    # What the user allowed for this session

    def remember(self, offer):
        self.starts += [start for start in offer.starts if start not in self.starts]
        if offer.exact:
            self.commands.add(offer.exact)

    def forget(self):
        self.starts, self.commands = [], set()

    def offers(self, name, inputs):
        """What the user can allow with one answer, so that this question does not come again."""
        if is_mcp(name) and self._harmless_inputs(inputs):
            server = name.rpartition("__")[0]
            return [
                Offer(f"all calls of {name}", ((name,),)),
                Offer(f"all tools of this server: {server}", ((server,),)),
            ]
        if name != "bash" or not self._harmless_names(inputs["command"]):
            return []
        command, found = inputs["command"].strip(), []
        try:
            parts, folders = split_command(command), [self.folder]
            asked = [unwrap(w)[0] for w, patterns in parts if self._check_part(command, w, patterns, folders)]
        except Unclear:
            asked = []
        starts = tuple(dict.fromkeys(start_of(words) for words in asked))
        if starts and all(starts):
            before = list(self.starts)
            self.starts += starts
            if not self._check_command(command)[0]:  # does it really answer this question?
                names = " or ".join(visible(shlex.join(start)) for start in starts)
                found.append(Offer(f"all commands that start with: {names}", starts))
            self.starts = before
        return [*found, Offer("exactly this command", exact=command)]

    def _names_secret(self, command):
        """The user must see such a command at once. A pattern such as .* is often only a search text."""
        if self.too_wide or strange_letters(command) or is_special(command):
            return True
        words, used, folders = self._names(command)
        found = (self._sensitive(word, folders, inside=False) for word in words | used)
        return any(reason and not reason.startswith("the pattern") for reason in found)

    def _ways(self, name, inputs):
        """What the user can type after /allow, so that this action runs. Empty if nothing is enough."""
        starts = [start for offer in self.offers(name, inputs)[:1] for start in offer.starts]
        if not starts and name == "bash" and self._harmless_names(inputs["command"]):
            # Not a whole kind of command, such as all of bash, but exactly these ones.
            before = list(self.starts)
            exact = [tuple(shlex.split(shlex.split(way)[0])) for way in self.check(name, inputs)[1]]
            self.starts += exact
            if not self.check(name, inputs)[0]:
                starts = exact
            self.starts = before
        return [shlex.join(start) for start in starts]

    def _harmless_names(self, command):
        """May the user allow this for longer? Not if it names a secret or a file that runs later."""
        if self.too_wide or strange_letters(command) or is_special(command):
            return False
        words, used, folders = self._names(command)
        return not any(self._sensitive(word, folders, inside=False) for word in words | used)

    def _ask_judge(self, name, inputs):
        """Return "allow" or "unsure" with the reason. Raise ToolError for deny and for errors."""
        # A command starts in the project folder, so the folder is part of the action.
        folder = {"project_folder": str(self.folder)}
        action = {"tool": name, "inputs": inputs} if is_mcp(name) else {"tool": name, **inputs}
        action |= folder
        if "path" in inputs and not is_mcp(name):
            action["real_path"] = str(self._resolve(inputs["path"]))
        try:
            verdict, why = self.judge(action)
        except Exception as error:
            verdict, why = "error", f"The judge did not work, so the answer is no: {error}."
        why = visible(why)
        if verdict in ("allow", "unsure"):
            self.tell(f"[Judge: {verdict}. {why}]")
            return verdict, why
        self.tell(f"[Judge: no. {why} To decide yourself, type /permissions ask.]")
        raise ToolError(
            f"An AI judge refused this action. {why} Do not try to do the same thing in another "
            "way. Finish what you can, then tell the user what is not done and why."
        )

    def only_user(self, name, inputs):
        """Return why the judge may not decide about this action, or None."""
        if self.too_wide:
            return "you started the agent in your home folder or above it."
        if name == "bash":
            return self._only_user_command(inputs["command"])
        if is_mcp(name):
            return None if self._harmless_inputs(inputs) else "it names a file that can hold secrets."
        if name == "edit":
            return "the text to replace comes from a file, and the judge may not see files."
        if name not in ("read", "find", "write"):
            return "this tool is not known to the safety check."
        path = inputs.get("path", ".")
        full = self._resolve(path)
        if name == "write" and not (full and full.is_relative_to(self.folder)):
            return "it writes a file outside the project."
        return self._sensitive(path, [self.folder], inside=name == "find")

    def _only_user_command(self, command):
        if strange_letters(command):
            return "it contains unusual characters."
        try:
            split_command(command, strict=False)
        except Unclear as error:
            return f"{error} So it can hide the name of a file."
        if is_special(command):
            return "it can show secrets, or set up something that runs later."
        words, used, folders = self._names(command)
        for word in sorted(words | used):
            if reason := self._sensitive(word, folders, inside=word in used):
                return reason
        return None

    def _names(self, command):
        """All words that can name a file, those that can mean a whole folder, and the folders."""
        # Look for names of files everywhere, also inside quotes: python -c "open('.env')".
        joined = re.sub(r"['\"]", "", command)
        # "open(\\".env\\")" names .env too.
        plain = joined.replace("\\", "")
        words = {w for text in (joined, command, plain) for w in re.split(r"[\s;|&<>()'\",=:@]+", text)}
        words |= {w for word in words for w in re.split(r"[\[\]]", word)}
        moves = re.findall(r"\bcd\s+([^\s;|&<>()]+)", joined)
        folders = [self.folder]
        for move in moves:
            folders += [f for f in (self._resolve(move, base) for base in list(folders)) if f]
        # To enter a folder reads nothing, so only the other words can mean the whole folder.
        used = set(re.split(r"[\s;|&<>()=:@]+", re.sub(r"\bcd\s+[^\s;|&<>()]+", " ", joined)))
        if WHOLE_FOLDER.search(command):
            used.add(".")
        return words - {""}, used - {""}, folders

    def _sensitive(self, path, folders, inside):
        """Does this path name a secret or a file that runs later? inside: also look in folders."""
        names = [Path(path)]
        for folder in folders:
            full = self._resolve(path, folder)
            if full is None:
                return "a path is not clear."
            names.append(full)
            if set(path) & set("*?["):
                found = matches(path, folder)
                names += found + [file.resolve() for file in found if file.is_symlink()]
        for name in names:
            if name.is_relative_to(self.folder):
                name = name.relative_to(self.folder)  # the name of the project itself is no sign
            if is_secret(name):
                return f"it touches a file that can hold passwords or keys: {path}."
            if runs_later(name):
                return f"it touches a file that can run later or give orders: {path}."
        if any(part.startswith(".") and set(part) & set("*?[") for part in Path(path).parts):
            return f"the pattern {path} can match hidden files."
        for name in names[1:] if inside else []:
            try:
                if name.is_dir() and holds_secrets(name):
                    return f"the folder {path} holds secrets, or is too large to check."
            except OSError:
                return "a path is not clear."
        return None

    def check(self, name, inputs):
        """Return the reasons to ask, and how to allow the action in advance."""
        if name in NO_FILES:
            return [], []
        if name == "bash":
            return self._check_command(inputs["command"])
        if is_mcp(name):
            return self._check_mcp(name, inputs)
        if name not in ("read", "find", "write", "edit"):
            return [f"'{name}' is a tool that the safety check does not know."], []
        path = inputs.get("path", ".")
        # A search in the project cannot change anything, and it never shows what secrets hold.
        reasons = [self._check_path(path, [self.folder], secrets_too=name == "find")]
        if name in ("write", "edit"):
            reasons += [self._check_change(path), self._check_emptied(name, path, inputs)]
        return [reason for reason in reasons if reason], []

    def _check_mcp(self, name, inputs):
        """A server is a foreign program, so each call needs a yes. Also what it calls read-only."""
        rules = [rule[0] for rule in [*self.allowed, *self.starts] if len(rule) == 1]
        allowed = any(name == rule or name.startswith(f"{rule}__") for rule in rules)
        if not allowed:
            return ["This tool belongs to an MCP server, which is another program."], [name]
        if not self._harmless_inputs(inputs):
            return ["You allowed this tool, but this call names a file that can hold secrets."], []
        return [], []

    def _harmless_inputs(self, inputs):
        """Look for the names of secrets in all inputs of an MCP tool."""
        text = "\n".join(texts_in(inputs))
        if self.too_wide or strange_letters(text):
            return False
        words, used, folders = self._names(text)
        return not any(self._sensitive(word, folders, inside=False) for word in words | used)

    def describe(self, name, inputs):
        """The exact action, with nothing hidden."""
        if name == "bash":
            return f"Run this command:\n\n{box(inputs['command'])}"
        lines = [f"Use the tool '{visible(name)}':"]
        for key, value in inputs.items():
            lines.append(f"\n{visible(key)}:\n{box(str(value))}")
        if "path" in inputs and not is_mcp(name):
            # The real place, also when the path goes through a link or contains "..".
            lines.append(f"\nThe real path is:\n{box(str(self._resolve(inputs['path'])))}")
        return "\n".join(lines)

    # Files

    def _resolve(self, path, base=None):
        try:
            return ((base or self.folder) / Path(path).expanduser()).resolve()
        except (OSError, RuntimeError, ValueError):
            return None

    def _check_path(self, path, bases, secrets_too=False):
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
            if secrets_too:
                continue
            if is_secret(full.relative_to(self.folder)) or is_secret(Path(path)):
                return f"This file can hold passwords or keys: {path}."
        return None

    def _check_change(self, path):
        """Some files in the project can run commands or change the agent itself."""
        full = self._resolve(path)
        if full is None or not full.is_relative_to(self.folder):
            return None  # already refused above
        if runs_later(full.relative_to(self.folder)) or runs_later(Path(path)):
            return "Other programs can run this file later, or take orders from it."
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

    def approve(self, command):
        """Let the agent run exactly this command, which the user typed. None takes it back."""
        self.approved, self.exact = command, None
        try:
            parts = split_command(command) if command else []
        except Unclear:
            return
        if len(parts) == 1 and not parts[0][1]:
            self.exact = parts[0][0]  # also as one part of a longer command

    def _check_command(self, command):
        if self.approved and command.strip() == self.approved.strip():
            return [], []
        if command.strip() in self.commands:
            return [], []
        notes = strange_letters(command)
        try:
            parts = split_command(command)
        except Unclear as error:
            return [f"{error} So I cannot check each part of the command."] + notes, []
        reasons, ways = list(notes), []
        folders = [self.folder]  # where the command can be. A cd adds a folder
        for words, patterns in parts:
            if reason := self._check_part(command, words, patterns, folders):
                reasons.append(reason)
                ways.append(shlex.quote(visible(shlex.join(unwrap(words)[0]))))
        return reasons, ways if len(reasons) == len(ways) else []

    def _check_part(self, command, words, patterns, folders):
        """Return why one simple command needs a yes, or None."""
        inner, own_code = unwrap(words)
        for form in (words, inner):
            if form == self.exact or any(form[: len(rule)] == rule for rule in self.allowed):
                return None
        for form in (words, inner):
            # python and python3 are the same program for this: both run any code.
            names = {form[0], "python3" if form[0] == "python" else form[0]}
            if any(start[0] in names and tuple(form[1 : len(start)]) == start[1:] for start in self.starts):
                return self._check_allowed(command, form, patterns, folders)
        if own_code:
            return f"'{visible(words[0])}' can change which code runs."
        return self._check_words(inner, patterns, folders)

    def _check_allowed(self, command, words, patterns, folders):
        """The user allowed this start of a command. That is no yes for secrets or other folders."""
        if not self._harmless_names(command):
            return "You allowed this kind of command, but this one can touch secrets or special files."
        try:
            names = [n for word in words[1:] for n in (expand(word, folders) if patterns else [word])]
        except Unclear as error:
            return f"'{words[0]}' gets a pattern. {error}"
        for name in names:
            option, _, value = name.partition("=")
            path = value if name.startswith("-") else name
            if path and (reason := self._check_path(path, folders)):
                return reason
        return None

    def _check_words(self, words, patterns, folders):
        """Return why one simple command is not safe, or None."""
        name, rest = words[0], words[1:]
        program = shutil.which(name)
        if program and Path(program).resolve().is_relative_to(self.folder):
            return f"'{name}' is a program from the project itself."
        if name in VERSIONS and rest == ["--version"]:
            return None
        if patterns:
            try:
                rest = [name for word in rest for name in expand(word, folders)]
            except Unclear as error:
                return f"'{name}' gets a pattern. {error}"
            if set(name) & set("*?["):
                return "The name of the command is a pattern."
        if name == "printf" and rest and not rest[0].startswith("-"):  # -v can change PATH
            return None
        if name == "test" and "-v" not in rest and all(re.fullmatch(r"[\w./=!-]*", word) for word in rest):
            return None
        if name == "mkdir" and rest and all(word == "-p" or word[0] != "-" for word in rest if word):
            # The write tool makes folders in the project too, without a question.
            paths = [word for word in rest if word != "-p"]
            return next(filter(None, (self._check_path(p, folders) or self._check_change(p) for p in paths)), None)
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


def is_mcp(name):
    return name.startswith("mcp__")


def texts_in(value):
    """All texts in the inputs, also deep inside."""
    if isinstance(value, dict):
        value = [*value, *value.values()]
    if isinstance(value, list):
        return [text for item in value for text in texts_in(item)]
    return [str(value)]


def start_of(words):
    """The start of a command that is useful to allow, such as python3 or npm test. Or None."""
    name, rest = words[0], words[1:]
    if Path(name).name in TOO_BROAD or "=" in name:
        return None
    if tuple(words[:2]) in RUNNERS:
        inner = start_of(words[2:]) if len(words) > 2 and words[2][0] != "-" else None
        return (*words[:2], *inner) if inner else None
    # python3 stays alone: the agent can write any file and run it, so one file is no real limit.
    if rest and re.fullmatch(r"[a-z][a-z:-]*", rest[0]) and name not in FILES_FOLLOW:
        return None if RISKY_PARTS & set(rest) else (name, rest[0])
    return None if name in ("git", "npm", "pnpm", "yarn", "uv", "make") else (name,)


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


def runs_later(path):
    return any(fnmatch(p.casefold(), pattern) for p in path.parts for pattern in RUN_LATER)


def expand(word, folders):
    """The word itself, and every name that bash can put in its place."""
    if "[" in word or "**" in word:
        raise Unclear("I cannot check [ and ** in it.")
    names = [word]
    for folder in folders if set(word) & set("*?") else []:
        start = Path(Path(word).anchor or folder)
        try:
            found = list(islice(start.glob(word.lstrip("/")), MAX_FILES))
        except (OSError, ValueError, NotImplementedError):
            raise Unclear("I cannot find out what it matches.")
        if len(found) == MAX_FILES:
            raise Unclear("It matches too many files.")
        # A file with the name -o must look like the option -o here, as it does for the command.
        names += [str(f if Path(word).anchor else f.relative_to(folder)) for f in found]
    return names


def matches(pattern, folder):
    """The files that a pattern such as *.py means now."""
    pattern = os.path.expanduser(pattern)
    base = Path(pattern).anchor or folder
    try:
        return list(islice(Path(base).glob(pattern.lstrip("/")), MAX_FILES))
    except (OSError, ValueError, NotImplementedError):
        return []


def holds_secrets(folder):
    """True also when there are too many files to look at."""
    count = 0
    for _, folders, files in os.walk(folder):
        folders[:] = [name for name in folders if name not in SKIP_FOLDERS]
        count += len(files) + len(folders)
        if count > MAX_FILES or any(is_secret(Path(name)) for name in files + folders):
            return True
    return False


def private(file, folder, project):
    """Files that find must not look into: secrets, and links that leave the place it searches."""
    real = file.resolve()
    if folder.is_relative_to(project):
        # The names of all folders inside the project count, such as .ssh in .ssh/config.
        if not real.is_relative_to(project):
            return True
        return is_secret(file.relative_to(project)) or is_secret(real.relative_to(project))
    return not real.is_relative_to(folder) or is_secret(file) or is_secret(real)


def split_command(command, strict=True):
    r"""Split a bash command into simple commands: (words, does it have a pattern such as *).

    Raise Unclear for everything that can hide another action, such as $(...) or > file. With
    strict=False, raise it only for what can hide the name of a file, such as $ or \\.
    """
    parts, words, word, patterns, quote = [], [], None, False, ""
    i, stops, quoted_word = 0, "", False  # stops: the last line of a text that follows: <<'EOF'

    def end_word():
        nonlocal word
        if word is not None:
            words.append(word)
        word = None

    def end_command():
        nonlocal words, patterns
        end_word()
        if words:
            if strict and words[0] in KEYWORDS:
                raise Unclear(f"It contains a loop or a condition: {words[0]}.")
            parts.append((words, patterns))
        words, patterns = [], False

    while i < len(command):
        char, rest = command[i], command[i:]
        if char != "\n" and char != "\t" and visible(char) != char:
            raise Unclear("It contains hidden characters.")
        if stops and char == "\n":
            if quote:
                raise Unclear("A quote is not closed.")
            end_command()
            body, end, _ = f"{rest}\n".partition(f"\n{stops}\n")
            hidden = any(visible(c) != c for c in body if c not in "\n\t")
            if not end or hidden or (not quoted_word and re.search(r"[$`\\]", body)):
                raise Unclear("It contains a text with <<.")
            i += len(body) + len(end) - 1  # the text is only input, and it is the last line break
            stops = ""
            continue
        if quote:
            if char == quote:
                quote = ""
            elif strict and quote == '"' and rest.startswith("$?"):
                word += "$?"  # the number of the last exit code
                i += 2
                continue
            elif strict and quote == '"' and re.match(r"\\[^\n]", rest):
                # Inside "...", bash removes the \ only before these four letters.
                word += rest[1] if rest[1] in '$`"\\' else rest[:2]
                i += 2
                continue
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
        elif not stops and (match := re.match(r"<< *(['\"]?)([A-Za-z_]\w*)\1(?=[\s;|&]|$)", rest)):
            end_word()
            quoted_word, stops = bool(match[1]), match[2]
            i += len(match[0])
            continue
        elif strict and re.match(r"\$\?(?=[\s;|&]|$)", rest):
            word = (word or "") + "$?"
            i += 2
            continue
        elif match := re.match(r"&&|\|\||[;\n]|\|(?!&)", rest):
            end_command()
            i += len(match[0])
            continue
        elif not strict and char in "&<>()":
            end_command()
        elif char == "&":
            raise Unclear("It starts something in the background with &.")
        elif char in "<>":
            raise Unclear(f"It writes or reads a file with {char}.")
        elif char in "$`\\(){}" or (char == "#" and word is None):
            raise Unclear(f"It contains {char}, which can hide another action.")
        elif strict and char == "~" and (not word or word[-1] in "=:"):
            raise Unclear("It contains ~, which means a home folder.")
        else:
            patterns = patterns or char in "*?["
            word = (word or "") + char
        i += 1
    if quote or stops:
        raise Unclear("A quote or a text with << is not closed.")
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
