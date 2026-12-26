"""Saves each chat to a file, so you can close the agent and continue later.

One file per chat. The program only adds lines and never changes old ones. DESIGN.md explains
the format.
"""

import hashlib
import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from .provider import HarnessError

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None


def project_folder(kind, project):
    """Chats and memory live in the home folder, so nobody publishes them with the project."""
    home = Path(os.environ.get("MY_HARNESS_HOME") or Path.home() / ".my-harness")
    project = Path(project).resolve()
    code = hashlib.sha256(str(project).encode()).hexdigest()[:10]
    return home / kind / f"{project.name or 'root'}-{code}"


class Session:
    def __init__(self, path, about):
        self.path = path
        self.about = about  # title, model, instructions, AGENTS.md and memory at the start
        self.messages = []  # what the file holds
        self.models = []  # the model in use at each message
        self.typed = []  # only the words of the user, for the judge
        self.used = 0  # tokens in the context window after the last reply
        self.early_calls = []  # costs from before the file exists
        self.broken_end = False  # the file ends in the middle of a line
        self.lock = None  # holds the file, so that only one window can use this chat
        self.shared = False  # nobody opens this kind of log again, so it needs no lock

    @classmethod
    def new(cls, project, model, instructions, agents_md, memory="", kind="sessions"):
        name = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        about = {
            "model": model,
            "instructions": instructions,
            "agents_md": agents_md,
            "memory": memory,
        }
        session = cls(project_folder(kind, project) / f"{name}.jsonl", about)
        session.shared = kind != "sessions"
        return session

    @classmethod
    def open(cls, path):
        """Load a chat and keep it for this window."""
        first = cls(path, {})
        first.hold()  # before we read, so that nobody can write in between
        try:
            session = cls.load(path)
        except HarnessError:
            first.release()
            raise
        session.lock = first.lock
        return session

    def hold(self):
        """Two windows on one chat would overwrite each other's messages."""
        if fcntl is None or self.lock or self.shared:
            return
        try:
            file = open(self.path, "ab")
        except OSError as error:
            raise HarnessError(f"Cannot open the saved chat: {error}")
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            file.close()
            raise HarnessError(
                "This chat is open in another window. Continue it there, or start a new chat."
            )
        except OSError:  # some network disks know no locks
            pass
        self.lock = file

    def release(self):
        if self.lock:
            self.lock.close()
            self.lock = None

    @classmethod
    def load(cls, path):
        try:
            data = path.read_bytes()
        except OSError as error:
            raise HarnessError(f"Cannot open the saved chat: {error}")
        entries = []
        for line in data.split(b"\n"):
            try:
                entries.append(json.loads(line))
            except ValueError:
                pass  # empty, or cut off because the program stopped while it wrote the line
        try:
            session = cls(path, entries[0])
            session.about["instructions"], session.about["model"]
            for entry in entries[1:]:
                session._apply(entry)
        except (LookupError, TypeError, ValueError):
            raise HarnessError(f"The saved chat {path.stem} is damaged. Choose another one.")
        session.broken_end = not data.endswith(b"\n")
        return session

    @property
    def id(self):
        return self.path.stem

    @property
    def model(self):
        """The model that the chat used last."""
        return self.models[-1] if self.models else self.about["model"]

    def save(self, messages, model):
        """Write what changed since the last save."""
        if not self.messages and not messages:
            return  # do not create files for empty chats
        entries = []
        if len(messages) < len(self.messages):
            entries.append({"n": len(messages), "message": None})
        for n in range(len(self.messages), len(messages)):
            entries.append({"n": n, "model": model, "message": messages[n]})
        self._write(entries)

    def compact(self, messages, model):
        """Write the summary. The older lines stay, but a continued chat starts here."""
        self._write([{"compact": messages, "model": model}])

    def log_typed(self, text):
        """Write what the user typed. None takes back the last one."""
        self._write([{"typed": text}])

    def log_usage(self, tokens, model):
        """Write the tokens of one model call."""
        self._write([{"usage": tokens, "model": model}])

    def log_call(self, call):
        """Write what one model call cost: of the agent, the judge, a subagent or a summary."""
        if self.path.exists():
            self._write([{"call": call}])
        else:
            self.early_calls.append(call)  # do not create files for empty chats

    def _write(self, entries):
        lines = [self.about] if not self.path.exists() else []
        if self.early_calls:
            lines += [{"call": call} for call in self.early_calls]
            self.early_calls = []
        data = "".join(json.dumps(line) + "\n" for line in lines + entries).encode()
        if self.broken_end:
            data = b"\n" + data  # do not join the line that was cut off
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Only your own user account may read the file.
            handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if os.write(handle, data) != len(data):
                    self.broken_end = True
                    raise OSError("the disk is full")
            finally:
                os.close(handle)
        except OSError as error:
            raise HarnessError(f"Cannot save the chat: {error}")
        self.broken_end = False
        self.hold()
        for entry in entries:
            self._apply(entry)

    def _apply(self, entry):
        if "typed" in entry:
            if entry["typed"] is None:
                self.typed.pop()
            else:
                self.typed.append(entry["typed"])
            return
        if "call" in entry:
            return
        if "usage" in entry:
            self.used = entry["usage"]["sent"] + entry["usage"]["received"]
            return
        if "compact" in entry:
            self.messages = list(entry["compact"])
            self.models = [entry["model"]] * len(self.messages)
            self.used = 0  # unknown until the next reply
            return
        n = entry["n"]
        if n > len(self.messages):
            raise ValueError("a message is missing")
        del self.messages[n:], self.models[n:]
        if entry["message"] is not None:
            self.models.append(entry["model"])
            self.messages.append(entry["message"])


def saved_sessions(project):
    """List the files of this project's chats, the newest first."""
    files = project_folder("sessions", project).glob("*.jsonl")
    return sorted(files, key=lambda file: file.stat().st_mtime, reverse=True)


def describe(path):
    """One line for the list of chats."""
    try:
        with open(path, encoding="utf-8") as file:
            title = json.loads(file.readline()).get("title", "")
    except (OSError, ValueError, AttributeError):
        title = "[damaged]"
    when = datetime.fromtimestamp(path.stat().st_mtime)
    return f"{when:%d %b %H:%M}  {' '.join(title.split())[:60]}"


def saved_calls(path):
    """Every paid request of a saved chat: of the agent, the judge, the subagents and the summaries."""
    found = []
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            for line in file:
                if '"call"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # one damaged line must not hide the other costs
                if isinstance(entry, dict) and isinstance(entry.get("call"), dict):
                    found.append(entry["call"])
    except OSError:
        pass
    return found


def about_topic(files, words):
    """Return the chats in which the user typed one of these words. More different words come first."""
    found = []
    for file in files:
        try:
            typed = " ".join(Session.load(file).typed).lower()
        except HarnessError:
            continue
        if hits := sum(word in typed for word in words):
            found.append((hits, file))
    return [file for _, file in sorted(found, key=lambda pair: -pair[0])]


def all_sessions(project):
    """The chats of all folders, the newest first: the file, and its folder, or None for this project."""
    here = project_folder("sessions", project)
    files, folders = [], {here: None}
    for file in here.parent.glob("*/*.jsonl"):
        try:
            files.append((file.stat().st_mtime, file))
        except OSError:
            continue
    files.sort(reverse=True)
    for _, file in files:
        if folders.get(file.parent, "") == "":
            folders[file.parent] = _folder_of(file)
    return [(file, folders[file.parent]) for _, file in files]


def _folder_of(file):
    """The project folder of a chat stands in its instructions. Return "" if we cannot read it."""
    try:
        with open(file, encoding="utf-8") as lines:
            text = json.loads(lines.readline()).get("instructions", "")
        return re.search(r"Folder: (.+?)\. Date: ", text)[1]
    except (OSError, ValueError, AttributeError, TypeError):
        return ""
