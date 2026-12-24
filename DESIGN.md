# Design

A small coding agent in Python. It follows the 15 steps in
[Build Your Own Agent Harness](https://www.productcompass.pm/p/build-your-own-agent-harness).

Done: step 1 of 15 (the loop).

## Run it

You need [uv](https://docs.astral.sh/uv/) and a key from [OpenRouter](https://openrouter.ai/keys).

```bash
read -rs OPENROUTER_API_KEY && export OPENROUTER_API_KEY
```

Paste the key and press Enter. It lasts until you close the terminal.

```bash
uv run my-harness
```

```bash
uv run my-harness -p "say hi in three words"
```

- `--model NAME` picks the model at the start. `/model NAME` changes it in chat.
- Ctrl-C stops the current turn. `/exit` quits.
- `uv run pytest -q` runs the tests. They use a fake model, so they need no key.

## Files

- `loop.py`: the loop. Start here.
- `provider.py`: the call to the model, and clear messages when it fails.
- `cli.py`: the terminal.

## Decisions

### Step 1: the loop

- **OpenRouter through Anthropic's message format.** The tutorial uses Anthropic's format, and
  OpenRouter accepts it. We can change the model without changing the loop.
- **Default model: Nemotron 3.5 Lightning (free).** The tutorial suggests Gemma 4 31B. In our test
  on 24 December 2026, Gemma answered 1 of 6 calls and Nemotron answered 6 of 6.
- **Replies are kept exactly as they came back.** Later requests must repeat them unchanged.
- **Every tool request gets an answer**, even when the tool fails or does not exist. A missing
  answer breaks every later request.
- **A stopped or failed turn is dropped.** The conversation returns to the last complete turn.
  Review this in step 2: a dropped turn can hide file changes from the model.
- **50 trips at most per turn.** This stops a model that never finishes.
- **The key lives only in an environment variable.** The agent never prints or saves it.
- **`-p` prints only the answer to stdout.** Errors go to stderr with exit code 1.
