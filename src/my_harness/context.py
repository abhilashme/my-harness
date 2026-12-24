"""What the model sees: a fixed top, written once per session, then a growing conversation."""

import json
import platform
from datetime import date
from pathlib import Path

from .compaction import default_limit
from .provider import HarnessError, context_window

RULES = """You are a coding agent. You work on the user's project through your tools.

- Look at the files before you answer or change something. Do not guess.
- Make the smallest change that does the task.
- After a change, run it or its tests. Report what really happened, also when it failed.
- When a tool returns an error, follow its advice. Do not repeat the same call.
- Keep answers short."""


def write_instructions(folder, model, project):
    """Write the instructions once. Nothing may change them during the session."""
    folder = Path(folder).resolve()
    where = (
        f"System: {platform.system()}. Folder: {folder}. "
        f"Date: {date.today().isoformat()}. Model: {model}."
    )
    parts = [RULES, where]
    if project:
        parts.append(f"The project's own instructions, from AGENTS.md. Follow them:\n\n{project}")
    return "\n\n".join(parts)


def read_project_instructions(folder):
    try:
        return (Path(folder) / "AGENTS.md").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as error:
        raise HarnessError(f"Cannot read AGENTS.md: {error}")


def news_after_resume(before, now):
    """Tell the model what changed while the chat was closed."""
    news = (
        f"[The user closed this chat and continues it now. Today is {date.today().isoformat()}. "
        "Files may have changed, so read them again before you edit them.]"
    )
    if now != before:
        news += f"\n\n[AGENTS.md changed. Follow this version:\n\n{now or '(no file)'}]"
    return news


def report(agent):
    """Describe what fills the context window."""
    instructions = round(len(agent.instructions) * agent.tokens_per_character)
    manuals = round(len(json.dumps(agent.manuals)) * agent.tokens_per_character)
    # The provider reports only the total, so the two fixed parts are estimates.
    conversation = round(len(json.dumps(agent.messages)) * agent.tokens_per_character)
    used = agent.used or instructions + manuals + (conversation if agent.messages else 0)
    rows = [
        ("Instructions (about)", instructions),
        ("Tool manuals (about)", manuals),
        ("Conversation (about)", max(0, used - instructions - manuals)),
        ("Total" if agent.used else "Total (about)", used),
    ]
    window = context_window(agent.client, agent.model)
    lines = [f"{name:<22}{tokens:>10,}" for name, tokens in rows]
    if window:
        lines.append(f"{'Window':<22}{window:>10,}  ({used / window:.1%} used)")
    else:
        lines.append("Window: OpenRouter did not report a size for this model.")
    lines.append(f"{'Summary at':<22}{agent.limit or default_limit(window):>10,}")
    if not agent.used:
        lines.append("Send a message first to get the exact total.")
    return "\n".join(lines)
