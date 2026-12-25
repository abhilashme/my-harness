"""Keep a copy of each file before the agent changes it, so that /undo can bring it back.

The copies of one task are in one file in the home folder, next to the chats. Commands such as rm are
not covered: nobody can know in advance which files a command will change.
"""

import json
import os
import secrets
from datetime import datetime
from pathlib import Path

from .sessions import project_folder
from .tools import ToolError, replace_file

KEEP = 20  # tasks


class Copies:
    def __init__(self, folder=".", secret=lambda file: False):
        self.place = project_folder("undo", folder)
        self.folder = Path(folder).resolve()
        self.secret = secret  # says which files we never copy
        self.path, self.record = None, None

    def begin(self, title):
        """A new task starts. /undo takes back one task at a time."""
        self.path, self.record = None, {"title": " ".join(title.split())[:60], "files": {}}

    def keep(self, file, before, after):
        """Save the old text. The change may only happen after this worked."""
        if self.record is None:
            self.begin("")
        files = self.record["files"]
        if self.secret(file):
            files[str(file)] = {"secret": True}
        else:
            first = files.get(str(file), {"before": before})  # the text from before this task
            files[str(file)] = {"before": first["before"], "after": after}
        try:
            self._save()
        except OSError as error:
            raise ToolError(f"Not changed: I cannot keep a copy of the old file ({error}). Tell the user.")

    def _save(self):
        if self.path is None:
            self.place.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.path = self.place / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{secrets.token_hex(2)}.json"
            for old in self._all()[KEEP - 1 :]:
                old.unlink(missing_ok=True)
        write_private(self.path, json.dumps(self.record))

    def _all(self):
        return sorted(self.place.glob("*.json"), reverse=True)

    def last(self):
        """The newest task that changed files and was not taken back: its path and its record."""
        for path in self._all():
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if record["files"] and not record.get("undone"):
                    return path, record
            except (OSError, ValueError, LookupError, TypeError):
                continue  # a damaged copy must not block the older ones
        return None, None

    def plan(self, record):
        """Say for each file what /undo would do: restore, delete, or the reason to leave it."""
        plan = {}
        for name, copy in record["files"].items():
            file = Path(name)
            if copy.get("secret"):
                plan[name] = "no copy, because it can hold secrets"
                continue
            try:
                now = read_exact(file) if file.exists() else None
            except (OSError, UnicodeDecodeError):
                plan[name] = "cannot be read"
                continue
            if now == copy["before"]:
                plan[name] = "is already as it was"
            elif now != copy["after"]:
                plan[name] = "changed again after that, so I leave it"
            else:
                plan[name] = "delete" if copy["before"] is None else "restore"
        return plan

    def take_back(self, path, record, plan):
        """Do the plan. Return the files that changed, and the problems."""
        done, problems = [], []
        for name, step in plan.items():
            if step not in ("restore", "delete"):
                continue
            try:
                if step == "delete":
                    Path(name).unlink()
                else:
                    replace_file(Path(name), record["files"][name]["before"])
                done.append(name)
            except OSError as error:
                problems.append(f"{name}: {error}")
        if not problems:
            write_private(path, json.dumps({**record, "undone": True}))
            if path == self.path:
                self.begin(record["title"])
        return done, problems


def read_exact(file):
    with open(file, encoding="utf-8", newline="") as handle:
        return handle.read()


def write_private(path, text):
    """Only your own user account may read the file."""
    new = path.with_suffix(".new")
    try:
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            file.write(text)
        new.replace(path)
    except OSError:
        new.unlink(missing_ok=True)
        raise
