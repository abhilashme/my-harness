"""Finds the model that the user means. A name that does not work never replaces one that works."""

import re
from difflib import get_close_matches
from typing import NamedTuple

import anthropic

from .cost import PRICES
from .provider import JUDGE_MODEL

MAX_CHOICES = 9
# We ran this agent live with these models. Others can work well or badly.
TESTED = [
    "anthropic/claude-haiku-5.5",
    "nvidia/nemotron-3.5-lightning",
    "nvidia/nemotron-3.5-lightning:free",
]
NOT_TESTED = (
    "[This model is not tested with this agent. A weak model can invent files or answers. "
    "Lines that start with -> show what it really did]"
)
FAMILIES = ["haiku", "sonnet", "opus", "fable"]


class Found(NamedTuple):
    model: str | None  # the model to use, if it is clear
    choices: list  # names to choose from, if it is not
    why: str  # what to tell the user


def favorites():
    """The models in our price list, without the judge, which cannot chat."""
    return [name for name in PRICES if name != JUDGE_MODEL]


def cheapest_first():
    """The free models come last, because they have a daily limit."""
    return sorted(favorites(), key=lambda name: (PRICES[name][1] == 0, PRICES[name][1]))


def online_models(client):
    """Return name -> (can use tools, price in, price out), or None if we cannot ask."""
    if getattr(client, "models_online", None):
        return client.models_online
    try:
        # With this header, OpenRouter answers in Anthropic's form, which has no prices.
        plain = {"headers": {"anthropic-version": anthropic.omit}, "timeout": 15}
        reply = client.get("/v1/models", cast_to=object, options=plain)
        client.models_online = {
            m["id"]: (
                "tools" in (m.get("supported_parameters") or []),
                float(m["pricing"]["prompt"]) * 1_000_000,
                float(m["pricing"]["completion"]) * 1_000_000,
            )
            for m in reply["data"]
            if not m["id"].endswith(":batch")  # those answer hours later
        }
        return client.models_online
    except (anthropic.APIError, AttributeError, KeyError, TypeError, ValueError):
        return None


def find_model(client, text):
    """Find the model for what the user typed: a full name, a part of it, or a typing mistake."""
    wish = " ".join(text.lower().split())
    known = favorites()
    if wish in known:
        return Found(wish, [], "")
    family = re.fullmatch(r"(?:anthropic |claude |the )*(haiku|sonnet|opus|fable)(?: model)?", wish)
    if family:  # the newest one comes last in the price list
        newest = [name for name in known if f"claude-{family[1]}" in name][-1]
        return Found(newest, [], "")
    online = online_models(client)
    if online is None:
        if "/" in wish and " " not in wish:
            return Found(wish, [], "OpenRouter did not answer, so I could not check this name.")
        near = matches(wish, known) or similar(wish, known)
        return Found(None, near, "OpenRouter did not answer. I know only the models in the price list.")
    if wish in online:
        if online[wish][0]:
            return Found(wish, [], "")
        return Found(None, [], f"{wish} cannot use tools, so it cannot work as an agent.")
    usable = [name for name, (tools, *_) in online.items() if tools]
    near = matches(wish, [name for name in known if name in usable])
    near += [name for name in matches(wish, usable) if name not in near]
    if len(near) == 1:
        return Found(near[0], [], "")
    if near:
        more = f" These are the first {MAX_CHOICES}." if len(near) > MAX_CHOICES else ""
        return Found(None, near[:MAX_CHOICES], f"{len(near)} models match '{wish}'.{more}")
    return Found(None, similar(wish, usable), f"No model has the name '{wish}'.")


def matches(wish, names):
    """The names that hold every word of the wish."""
    words = re.findall(r"[^\s/_-]+", wish)
    return [name for name in names if words and all(word in name for word in words)]


def similar(wish, names):
    """For typing mistakes. The user always decides, because a guess can cost money."""
    last = wish.rpartition("/")[2]
    if family := get_close_matches(last, FAMILIES, 1, 0.7):
        return [name for name in favorites() if family[0] in name][::-1]
    short = {}
    for name in names:
        for part in {name, name.rpartition("/")[2], *re.split(r"[/:-]", name)}:
            short.setdefault(part, []).append(name)
    near = [name for part in get_close_matches(last, short, 5, 0.75) for name in short[part]]
    return list(dict.fromkeys(near))[:MAX_CHOICES]


def label(name, client):
    """The name with its price, so that nobody picks an expensive model by accident."""
    online = getattr(client, "models_online", None) or {}
    if name in PRICES:
        sent, received, *_ = PRICES[name]
    elif name in online:
        _, sent, received = online[name]
    else:
        return f"{name}  (price not known)"
    if sent < 0:
        return f"{name}  (the price changes with each task)"
    if not sent and not received:
        return f"{name}  (free, with a daily limit)"
    return f"{name}  (${sent:g} in, ${received:g} out)"
