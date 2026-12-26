"""Talks to the model provider. OpenRouter accepts Anthropic's Messages format."""

import os
from datetime import datetime

import anthropic

from .cost import record
from .progress import WHO, Waiting

BASE_URL = "https://openrouter.ai/api"
KEY_VARIABLE = "OPENROUTER_API_KEY"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
JUDGE_MODEL = "typesafe/jev-1.16"  # it writes no text, and only picks one of our answers
# The longest single reply, with the thinking. The client library refuses much more without streaming.
MAX_TOKENS = 20_000
EFFORTS = ["low", "medium", "high", "xhigh", "max"]

# OpenRouter runs this search on its own servers and charges for it, even with a free model.
WEB_SEARCH = {
    "type": "openrouter:web_search",
    "parameters": {"max_uses": 3, "max_results": 5},
}

# Anthropic's name for the version of its compaction that we use.
COMPACTION_BETA = "compact-2026-09-04"

KEY_HELP = f"""No API key found. To set one up:
  1. Create a key at https://openrouter.ai/keys
  2. On a Mac, run my-harness without -p. It asks for the key one time and saves it in Keychain.
     Elsewhere, run:  read -rs {KEY_VARIABLE} && export {KEY_VARIABLE}
     Then paste the key and press Enter. The key does not show on the screen.
Never save the key in this project."""


class HarnessError(Exception):
    """A problem to show the user as a plain message, not a crash."""


class Unfinished(HarnessError):
    """The model stopped without an answer, but it can continue."""


class NoModel(HarnessError):
    """This model does not exist or cannot answer now."""


class NotSupported(HarnessError):
    """The provider does not offer Anthropic's compaction for this model."""


def connect(key=None):
    key = key or os.environ.get(KEY_VARIABLE, "").strip()
    if not key:
        raise HarnessError(KEY_HELP)
    client = anthropic.Anthropic(base_url=BASE_URL, auth_token=key, max_retries=4)
    # The library also picks up ANTHROPIC_API_KEY. Do not send that key to OpenRouter.
    client.api_key = None
    return client


def spent(client):
    """The dollars that all requests of this program cost until now."""
    return sum(call["billed"] if call["billed"] is not None else call["cost"] or 0 for call in calls(client))


def calls(client):
    """What each request of this program cost, in order. See cost.py."""
    if not hasattr(client, "calls"):
        client.calls = []
    return client.calls


def check_budget(client, by="judge"):
    """Stop before a request if the money is gone. One last request can go a little over it."""
    allowance = getattr(client, "allowance", None)
    if allowance and by != "judge" and getattr(client, "budget", None) is None:
        allowance.check()  # a judge call costs almost nothing, and must not stop in the middle
    budget = getattr(client, "budget", None)
    if budget is not None and spent(client) >= budget:
        raise HarnessError("Stopped at the spending limit.")


def pay(client, by, model, usage, effort=None):
    entry = record(by, model, usage or {}, effort)
    calls(client).append(entry)
    log = getattr(client, "log_call", None)
    if log:
        log(entry)


def effort_levels(client, model):
    """Ask OpenRouter which efforts the model knows. Return None if we cannot find out."""
    try:
        reply = client.get(f"/v1/model/{model}", cast_to=object)
        return (reply["data"].get("reasoning") or {}).get("supported_efforts") or []
    except (anthropic.APIError, AttributeError, KeyError, TypeError, ValueError):
        return None


def has_summary_block(messages):
    """Does the conversation start with a summary that Anthropic's servers wrote?"""
    first = messages[0]["content"] if messages else None
    return isinstance(first, list) and first[0].get("type") == "compaction"


def ask_model(
    client,
    model,
    instructions,
    messages,
    tools,
    max_tokens=MAX_TOKENS,
    tool_choice=None,
    compact=False,
    by="agent",
):
    """Send the whole conversation and return one reply. by says who asks, for the log."""
    effort = getattr(client, "effort", None) if by != "judge" else None
    request = {"model": model, "max_tokens": max_tokens, "messages": messages}
    extra = {}
    if compact:
        extra["compaction"] = {"type": "summarize"}
    if effort:
        extra["output_config"] = {"effort": effort}
    if extra:
        request["extra_body"] = extra
    if compact or has_summary_block(messages):
        request["extra_headers"] = {"anthropic-beta": COMPACTION_BETA}
    if tool_choice:
        request["tool_choice"] = tool_choice
    # Reuse what the provider has already read. Some models cache only when asked.
    request["cache_control"] = {"type": "ephemeral"}
    if instructions:
        request["system"] = instructions
    if tools:
        request["tools"] = tools
    check_budget(client, by)
    try:
        with Waiting(WHO.get(by, WHO["agent"])):
            reply = client.messages.create(**request)
        pay(client, by, model, reply.usage, effort)
        return reply
    except anthropic.AuthenticationError:
        raise HarnessError("OpenRouter refused the API key. It may have ended. In a chat, type /key to give a new one.")
    except anthropic.RateLimitError as error:
        if "free-models-per-day" in str(error):
            reset = error.response.headers.get("x-ratelimit-reset", "")  # in milliseconds
            when = f"{datetime.fromtimestamp(int(reset) / 1000):%d %b %H:%M}" if reset else "later"
            raise HarnessError(
                "You used all of today's free requests on OpenRouter. This limit covers every "
                f"free model. It resets: {when} (your time). To continue now, use a "
                f"paid model, for example {DEFAULT_MODEL}."
            )
        raise HarnessError(
            f"{model} is busy or you reached its limit. Wait a minute, or pick another model."
        )
    except anthropic.APIConnectionError:
        raise HarnessError("Cannot reach OpenRouter. Check your internet connection.")
    except anthropic.APIStatusError as error:
        if "not a valid model" in str(error):
            raise NoModel(f"The model '{model}' does not exist.")
        if compact and error.status_code == 400:
            raise NotSupported(str(error))
        if error.status_code == 404:
            raise NoModel(f"{model} is not available right now.")
        raise HarnessError(f"OpenRouter returned an error: {error}")
    except HarnessError:
        raise  # it has a clear message already
    except Exception as error:  # a damaged reply, or a connection that broke in the middle
        raise HarnessError(
            f"The reply of OpenRouter was damaged ({type(error).__name__}). Send your message again."
        )


def decide(client, model, state, question):
    """Ask a decision model to pick one answer. Return the answer and its probabilities."""
    check_budget(client)
    body = {"model": model, "state": state, "questions": {"answer": question}}
    try:
        with Waiting(WHO["judge"]):
            reply = client.post("/v1/decisions", cast_to=object, body=body, options={"timeout": 30})
    except anthropic.APIError as error:
        raise HarnessError(f"{model} gave no decision: {error}")
    pay(client, "judge", model, reply.get("usage"))
    answer = reply["answers"]["answer"]
    return answer["choice"], answer["probabilities"]


def context_window(client, model):
    """Ask OpenRouter how many tokens the model can hold. Return None if it does not say."""
    try:
        reply = client.get(f"/v1/models/{model}/endpoints", cast_to=object)
        return min(e["context_length"] for e in reply["data"]["endpoints"])
    except (anthropic.APIError, KeyError, TypeError, ValueError):
        return None
