"""Finds the OpenRouter key, and keeps it in the Mac's Keychain, so that you give it only once.

The key is never printed, never sent to the model, and never written to a file. DESIGN.md explains why.
"""

import getpass
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import anthropic

from .provider import KEY_HELP, KEY_VARIABLE, HarnessError, connect

SERVICE = "openrouter"  # the name of the entry in Keychain
LOOKS_LIKE_KEY = re.compile(r"\bsk-or-[\w-]{20,}")
TRIES = 3
WARN_DAYS = 7


def can_save():
    return sys.platform == "darwin" and shutil.which("security") is not None


def _security(*arguments, typed=None):
    try:
        return subprocess.run(["security", *arguments], input=typed, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None


def saved_key():
    if not can_save():
        return ""
    found = _security("find-generic-password", "-a", getpass.getuser(), "-s", SERVICE, "-w")
    return found.stdout.strip() if found and found.returncode == 0 else ""


def save(key):
    """Keep the key in Keychain. Return True if it is really there."""
    if not can_save() or not re.fullmatch(r"[\w.-]+", key):
        return False
    # Through the input and not as an argument, because other programs can see arguments.
    _security("-i", typed=f'add-generic-password -U -a "{getpass.getuser()}" -s {SERVICE} -w {key}\n')
    return saved_key() == key


def check(client):
    """Ask OpenRouter about the key, for free. Return "ok", "refused" or "unknown", and the day it ends."""
    try:
        plain = {"headers": {"anthropic-version": anthropic.omit}, "timeout": 10, "max_retries": 0}
        ends = client.get("/v1/key", cast_to=object, options=plain)["data"].get("expires_at")
        return "ok", datetime.fromisoformat(ends) if ends else None
    except anthropic.AuthenticationError:
        return "refused", None
    except (anthropic.APIError, AttributeError, KeyError, TypeError, ValueError):
        return "unknown", None  # no internet, for example. The first message shows the real problem


def ask(tell):
    """Ask for a key until OpenRouter accepts one, and save it. Return a client, or None."""
    tell("Create a key at https://openrouter.ai/keys, copy it, and paste it here.")
    tell("It does not show on the screen. Press Enter without a key to stop.")
    for _ in range(TRIES):
        try:
            key = getpass.getpass("OpenRouter key: ").strip()
        except (EOFError, KeyboardInterrupt):
            key = ""
        if not key:
            return None
        if not re.fullmatch(r"[\w.-]+", key):
            tell("This is not a key. Copy only the key, without spaces.")
            continue
        client = connect(key)
        state, _ = check(client)
        if state == "refused":
            tell("OpenRouter does not accept this key. Check that you copied all of it.")
            continue
        if state == "unknown":
            tell("I could not reach OpenRouter to check the key. I use it anyway.")
        if save(key):
            tell("Saved in your Mac's Keychain. You do not need to give it again until it ends.")
        elif can_save():
            tell("I could not save the key in Keychain, so it works only until you close the program.")
        else:
            tell(f"I can save a key only on a Mac. Here, set {KEY_VARIABLE} before you start the program.")
        return client
    return None


def start(somebody_there, tell):
    """Return a client with a key that works. Ask for a key only if there is none, or if it ended."""
    given, saved = os.environ.get(KEY_VARIABLE, "").strip(), saved_key()
    keys = list(dict.fromkeys(key for key in (given, saved) if key))
    for key in keys:
        client = connect(key)
        if not somebody_there and len(keys) == 1:
            return client  # a script gets the error with its first request
        state, ends = check(client)
        if state == "refused":
            continue
        if key != given and given:
            tell(f"The key in {KEY_VARIABLE} does not work any more. I use the one from Keychain.")
        if ends and (days := (ends - datetime.now(timezone.utc)).days) < WARN_DAYS:
            tell(f"Your OpenRouter key ends on {ends.astimezone():%d %b}, in {days} days. To give a new one, type /key")
        return client
    if not somebody_there:
        raise HarnessError("OpenRouter refused the API key. Start my-harness without -p to give a new one." if keys else KEY_HELP)
    tell("Your OpenRouter key ended or was removed. I need a new one." if keys else "I need an OpenRouter key, only this one time.")
    client = ask(tell)
    if not client:
        raise HarnessError("Not started, because there is no key.")
    return client
