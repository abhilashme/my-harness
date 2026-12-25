"""Skills: folders with a SKILL.md, in Claude Code's format.

The instructions hold only the name and the description of each skill. The model reads the whole
file with its read tool when a task fits. So many skills cost little.
"""

import re
from pathlib import Path
from typing import NamedTuple

from .safety import private, visible

PLACES = ["skills", ".claude/skills", ".agents/skills"]
MAX_FILE = 1_000_000  # bytes
MAX_DESCRIPTION = 1024  # characters
MAX_LIST = 30_000

INTRO = """Skills: instructions for special tasks. Each line gives a name, when to use the skill, \
and its file. When the user's task fits a description, first read that whole file with read, then \
follow it. If no skill fits, do not read one and do not mention them. Paths in a skill start at the \
folder of its file."""


class Skill(NamedTuple):
    name: str
    description: str
    path: str  # from the project folder


def find_skills(folder=".", tell=lambda text: None):
    """Return the skills of the project, sorted by name."""
    root, found = Path(folder).resolve(), {}
    for place in PLACES:
        for file in sorted((root / place).glob("*/SKILL.md")):
            path = str(file.relative_to(root))
            real = file.resolve()
            # A link could put a secret file into the instructions.
            if not real.is_relative_to(root) or private(real, root, root):
                tell(f"[Skill not loaded: {visible(path)} is a link to another place or a secret]")
                continue
            try:
                if real.stat().st_size > MAX_FILE:
                    raise ValueError("it is too large")
                fields = read_frontmatter(real.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as error:  # UnicodeDecodeError is a ValueError
                tell(f"[Skill not loaded: {visible(path)}: {visible(str(error))}]")
                continue
            if fields.get("disable-model-invocation", "").lower() == "true":
                continue  # its author wants that only the user starts it
            name = one_line(fields.get("name") or file.parent.name)
            description = one_line(fields.get("description", ""))
            if not description:
                tell(f"[Skill not loaded: {visible(path)} has no description]")
            elif name not in found:  # the first place wins
                found[name] = Skill(name, description[:MAX_DESCRIPTION], visible(path))
    return [found[name] for name in sorted(found)]


def list_skills(skills, tell=lambda text: None):
    """The part of the instructions about skills. Empty if there are none."""
    lines, size = [], 0
    for number, skill in enumerate(skills):
        line = f"- {skill.name}: {skill.description} (file: {skill.path})"
        size += len(line)
        if size > MAX_LIST:
            tell(f"[Too many skills: the last {len(skills) - number} are not loaded]")
            break
        lines.append(line)
    return f"{INTRO}\n\n" + "\n".join(lines) if lines else ""


def one_line(text):
    return visible(" ".join(text.split()))


def read_frontmatter(text):
    """Read the simple fields between the two --- lines.

    This is no full YAML reader. It is more tolerant: many real skills have a colon in the
    description, which strict YAML refuses.
    """
    match = re.match(r"---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", text, re.DOTALL | re.MULTILINE)
    if not match:
        raise ValueError("it does not start with a block between two --- lines")
    fields, key = {}, None
    for line in match[1].splitlines():
        start = re.match(r"([A-Za-z][\w-]*):(?:\s+(.*))?$", line)
        if start:
            key, value = start[1], (start[2] or "").strip()
            fields[key] = [] if re.fullmatch(r"[|>][+-]?\d?", value) else [value]
        elif key and (line[:1].isspace() or not line.strip()):
            fields[key].append(line.strip())
    return {key: unquote(" ".join(lines).strip()) for key, lines in fields.items()}


def unquote(value):
    if len(value) > 1 and value[0] == value[-1] == '"':
        return re.sub(r"\\(.)", r"\1", value[1:-1])
    if len(value) > 1 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return re.sub(r"\s+#.*$", "", value)  # a comment
