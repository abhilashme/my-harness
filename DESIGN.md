# Design

A small coding agent in Python. It follows the 15 steps in
[Build Your Own Agent Harness](https://www.productcompass.pm/p/build-your-own-agent-harness).

Done: step 1 (the loop) and step 2 (tools), of 15.

> **Warning:** the agent can change files and run commands without asking you. The permission step
> comes later. Until then, run it only in a folder that you can afford to lose. Commands are not
> limited to that folder.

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
- `--web` allows web search. OpenRouter charges for each search, even with a free model.
- Ctrl-C stops the current turn. `/exit` quits.
- `uv run pytest -q` runs the tests. They use a fake model, so they need no key.

## Files

- `loop.py`: the loop. Start here.
- `tools.py`: the five tools, and the manuals that the model reads.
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
- **A stopped turn is dropped only if no tool ran.** Otherwise it stays, with a note that it
  stopped. The model then knows what it already changed.
- **50 trips at most per turn.** This stops a model that never finishes.
- **The key lives only in an environment variable.** The agent never prints or saves it.
- **`-p` prints only the answer to stdout.** Errors go to stderr with exit code 1.

### Step 2: tools

- **Five tools: read, write, edit, bash, find.** Their manuals are at the top of `tools.py`.
- **Edits replace exact text.** The text must appear only once, unless the model sets
  `replace_all`.
- **Read before change.** The agent refuses to edit or replace a file that the model has not read,
  or that changed after the model read it.
- **Inputs are strict.** The harness refuses missing, unknown and wrong inputs before a tool runs.
- **Every error says what to try next.** The model reads the errors, so they are instructions.
- **Long output is cut in the middle.** One tool call returns about 30,000 characters at most.
- **Commands stop after 120 seconds** by default, together with everything they started.
- **Commands do not get the API key** in their environment.
- **Web search is off by default**, because it costs money. On 24 December 2026, OpenRouter listed
  about $0.007 per search. We tested that a request with `--web` works, but not a real search.
- **Tool calls show on stderr.** With `-p`, stdout still holds only the answer.
