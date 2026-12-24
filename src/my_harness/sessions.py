"""Saves each chat to a file, so you can close the agent and continue later.

One file per chat. The first line describes the chat. Each later line holds one message and its
position n. A line with an empty message removes everything from position n onward.
"""

import hashlib
import json
import os
import secrets
from datetime import datetime
from pathlib import Path

from .provider import HarnessError


def sessions_folder(project):
    """Chats live in the home folder, so nobody publishes them together with the project."""
    home = Path(os.environ.get("MY_HARNESS_HOME") or Path.home() / ".my-harness")
    project = Path(project).resolve()
    code = hashlib.sha256(str(project).encode()).hexdigest()[:10]
    return home / "sessions" / f"{project.name or 'root'}-{code}"


class Session:
    def __init__(self, path, about):
        self.path = path
        self.about = about  # title, model, instructions and AGENTS.md at the start
        self.messages = []  # what the file holds
        self.models = []  # the model in use at each message

    @classmethod
    def new(cls, project, model, instructions, agents_md):
        name = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        about = {"model": model, "instructions": instructions, "agents_md": agents_md}
        return cls(sessions_folder(project) / f"{name}.jsonl", about)

    @classmethod
    def load(cls, path):
        good = 0  # bytes that we could read
        session = None
        try:
            data = path.read_bytes()
            for line in data.splitlines(keepends=True):
                if not line.endswith(b"\n"):
                    break  # the program stopped while it wrote this line
                entry = json.loads(line)
                if session is None:
                    session = cls(path, entry)
                else:
                    session._apply(entry)
                good += len(line)
        except OSError as error:
            raise HarnessError(f"Cannot open the saved chat: {error}")
        except (ValueError, KeyError, TypeError):
            pass  # a damaged line: keep everything before it
        if session is None or "instructions" not in session.about:
            raise HarnessError(f"The saved chat {path.stem} is damaged. Choose another one.")
        if good < len(data):
            os.truncate(path, good)  # new lines must not join the damaged one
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
        lines = [self.about] if not self.path.exists() else []
        data = "".join(json.dumps(line) + "\n" for line in lines + entries).encode()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Only your own user account may read the file.
            handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(handle, data)
            finally:
                os.close(handle)
        except OSError as error:
            raise HarnessError(f"Cannot save the chat: {error}")
        for entry in entries:
            self._apply(entry)

    def _apply(self, entry):
        n = entry["n"]
        if n > len(self.messages):
            raise ValueError("a message is missing")
        del self.messages[n:], self.models[n:]
        if entry["message"] is not None:
            self.models.append(entry["model"])
            self.messages.append(entry["message"])


def saved_sessions(project):
    """List the files of this project's chats, the newest first."""
    files = sessions_folder(project).glob("*.jsonl")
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
