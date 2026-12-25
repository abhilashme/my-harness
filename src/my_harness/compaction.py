"""Makes a long chat short: a summary takes the place of the conversation.

Claude models on Anthropic's servers write the summary themselves and return it as a signed
block. For every other model, we ask the model to write a summary as normal text.
"""

from .provider import NotSupported, ask_model, has_summary_block

DEFAULT_LIMIT = 100_000  # tokens
WINDOW_SHARE = 0.75  # smaller models compact earlier, so that the summary still fits
SMALL_CHAT = 20_000  # below this size, do not ask OpenRouter for the window
MIN_LIMIT = 2_000  # the instructions and the manuals alone need more than 1,000
SUMMARY_TOKENS = 16_000  # the longest summary, including the model's reasoning

PROMPT = """[Write a summary of this conversation. It will replace the conversation, so the next \
step depends on it. Do not call tools. Do not continue the task. Include:
- what the user wants, and every rule or preference that they gave
- exact facts, names, numbers and file paths that are still needed
- what is done, which files changed, and what did not work
- what remains to be done]"""


def default_limit(window):
    return min(DEFAULT_LIMIT, int(window * WINDOW_SHARE)) if window else DEFAULT_LIMIT


def summarize(client, model, instructions, messages, manuals):
    """Return the message that replaces the conversation, or None, and the provider's reply."""
    if model.startswith("anthropic/claude"):
        try:
            reply = ask_model(
                client, model, instructions, messages, manuals,
                max_tokens=SUMMARY_TOKENS, compact=True, by="summary",
            )
            blocks = [block.to_dict() for block in reply.content]
            done = reply.stop_reason == "compaction" and blocks
            return ({"role": "assistant", "content": blocks} if done else None), reply
        except NotSupported:
            pass  # for example Haiku 5.5 on OpenRouter: ask for a normal summary
    reply = ask_model(
        client, model, instructions, [*messages, {"role": "user", "content": PROMPT}], manuals,
        max_tokens=SUMMARY_TOKENS, tool_choice={"type": "none"} if manuals else None,
        by="summary",
    )
    text = "\n".join(block.text for block in reply.content if block.type == "text").strip()
    complete = text and reply.stop_reason == "end_turn"
    return (plain_summary(text) if complete else None), reply


def plain_summary(text):
    return {"role": "user", "content": f"[Summary of the conversation so far]\n\n{text}"}


def without_block(messages):
    """Turn Anthropic's signed block into normal text, which every model can read."""
    if not has_summary_block(messages):
        return messages
    return [plain_summary(messages[0]["content"][0].get("content") or ""), *messages[1:]]


def continue_task(task):
    # The task must not come last. Models then take it as a new order and start again.
    return {
        "role": "user",
        "content": (
            "[The conversation became too long, so the summary above replaced it. The user's "
            f"latest request was:\n\n<request>\n{task}\n</request>\n\n"
            "Do not start this request again. The summary tells you what is already done and "
            "found: use it, and do only what remains. If nothing remains, give the user the "
            "final answer now. Read a file again only if you must change it.]"
        ),
    }
