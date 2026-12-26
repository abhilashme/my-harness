"""What each call costs: a price list, and the sum of many calls.

There are two numbers. "cost" comes from our price list. "billed" is what OpenRouter says that it
took. They can differ, because several companies run the same model at different prices.
"""

LISTED_ON = "2026-12-25"  # when we copied the prices from https://openrouter.ai/models

# Dollars for one million tokens: input, output, cache read, cache write.
PRICES = {
    "nvidia/nemotron-3.5-lightning": (0.025, 0.10, 0.005, 0.025),
    "nvidia/nemotron-3.5-lightning:free": (0, 0, 0, 0),
    "nvidia/nemotron-3.5-super-vl": (0.15, 0.47, 0.02, 0.15),
    "nvidia/nemotron-3.5-super-vl:free": (0, 0, 0, 0),
    "anthropic/claude-haiku-4.5": (1, 5, 0.10, 1.25),
    "anthropic/claude-haiku-5.5": (0.10, 0.50, 0.01, 0.125),
    "anthropic/claude-sonnet-5": (2, 10, 0.20, 2.50),
    "anthropic/claude-sonnet-5.5": (2, 10, 0.10, 2.50),
    "anthropic/claude-sonnet-5.6": (2, 10, 0.10, 2.50),
    "anthropic/claude-opus-5": (5, 25, 0.50, 6.25),
    "anthropic/claude-opus-5.5": (4, 20, 0.20, 5),
    "anthropic/claude-opus-5.6": (4, 20, 0.20, 5),
    "anthropic/claude-fable-5": (10, 50, 1, 12.50),
    "anthropic/claude-fable-5.1": (10, 50, 0.25, 12.50),
    "anthropic/claude-fable-5.2": (8, 40, 0.20, 10),
    "typesafe/jev-1.16": (0.021, 0, 0.021, 0.021),  # the judge
}
# Some models cost more when one request sends many tokens: from this size, use these prices.
LONG = {"anthropic/claude-haiku-5.5": (100_000, (0.50, 2.50, 0.05, 0.625))}


def count_tokens(usage):
    """Add up the tokens. The provider reports cached tokens apart from the other input."""
    total = {"sent": 0, "cached": 0, "written": 0, "received": 0}
    usage = usage if isinstance(usage, dict) else usage.to_dict()
    # Anthropic reports the work on a summary only as separate steps.
    steps = [step for step in usage.get("iterations") or [] if step["type"] == "compaction"]
    for part in steps or [usage]:
        cached = part.get("cache_read_input_tokens") or 0
        written = part.get("cache_creation_input_tokens") or 0
        total["sent"] += (part.get("input_tokens") or 0) + cached + written
        total["cached"] += cached
        total["written"] += written
        total["received"] += part.get("output_tokens") or 0
    return total


def price(model, tokens):
    """The dollars for one call, or None if the model is not in the price list."""
    if model not in PRICES:
        return None
    prices = PRICES[model]
    if model in LONG and tokens["sent"] >= LONG[model][0]:
        prices = LONG[model][1]
    plain = tokens["sent"] - tokens["cached"] - tokens["written"]
    amounts = (plain, tokens["received"], tokens["cached"], tokens["written"])
    return sum(amount * rate for amount, rate in zip(amounts, prices)) / 1_000_000


def record(by, model, usage, effort=None):
    """Describe one call for the session log."""
    usage = usage if isinstance(usage, dict) else usage.to_dict()
    tokens = count_tokens(usage)
    searches = (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
    entry = {"by": by, "model": model, **tokens}
    entry["cost"] = None if searches else price(model, tokens)
    entry["billed"] = usage.get("cost")
    if searches:
        entry["searches"] = searches
    if effort:
        entry["effort"] = effort
    return entry


def total(calls):
    """Add up calls. An amount is None if it is unknown for one of them."""

    def add(key):
        amounts = [call[key] for call in calls]
        return None if None in amounts else round(sum(amounts), 9)

    missing = {call["model"] for call in calls if call["model"] not in PRICES}
    if any(call.get("searches") for call in calls):
        missing.add("web search")
    return {
        "cost_usd": add("cost"),
        "billed_usd": add("billed"),
        "not_in_price_list": sorted(missing),
        "calls": len(calls),
        "tokens": {k: sum(c[k] for c in calls) for k in ("sent", "cached", "written", "received")},
    }


def dollars(amount):
    if 0 < amount < 0.000001:
        return "less than $0.000001"
    return f"${amount:.6f}" if 0 < amount < 0.01 else f"${amount:.4f}"


def paid(calls):
    """What the calls really cost, as well as we know it: the dollars, and how many calls are unknown."""
    amounts = [call.get("cost") if call.get("billed") is None else call["billed"] for call in calls]
    return sum(a for a in amounts if a is not None), amounts.count(None)


def short(calls):
    """The cost of a chat for a list."""
    amount, unknown = paid(calls)
    if not calls or unknown == len(calls):
        return "not known"
    return f"{'more than ' if unknown else ''}{dollars(amount)}"


def describe(calls):
    """One line for the user."""
    if not calls:
        return "no cost: the model was not called"
    sums = total(calls)
    if sums["cost_usd"] is None:
        text = f"not known, because {' and '.join(sums['not_in_price_list'])} is not in the price list"
    else:
        text = f"{dollars(sums['cost_usd'])} by the price list"
    if sums["billed_usd"] is None:
        return f"{text}. OpenRouter did not report its bill"
    return f"{text}. OpenRouter billed {dollars(sums['billed_usd'])}"
