# Design

A small coding agent in Python. It follows the 15 steps in
[Build Your Own Agent Harness](https://www.productcompass.pm/p/build-your-own-agent-harness).

Done: step 1 (the loop), step 2 (tools) and step 3 (the context window), of 15.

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
- `/context` shows what fills the context window: everything that the model sees on one call.
- Put project instructions in `AGENTS.md`, in the folder where you start the agent.
- Ctrl-C stops the current turn. `/exit` quits.
- `uv run pytest -q` runs the tests. They use a fake model, so they need no key.

## Files

- `loop.py`: the loop. Start here.
- `tools.py`: the five tools, and the manuals that the model reads.
- `context.py`: the instructions that the model sees, and the `/context` report.
- `provider.py`: the call to the model, and clear messages when it fails.
- `cli.py`: the terminal.

## Decisions

### Step 1: the loop

- **OpenRouter through Anthropic's message format.** The tutorial uses Anthropic's format, and
  OpenRouter accepts it. We can change the model without changing the loop.
- **Default model: Nemotron 3.5 Lightning (paid).** It needs OpenRouter credits. On 24 December
  2026 it cost $0.025 per million tokens sent and $0.10 per million received.
- **Why not a free model:** all free models share a daily limit per account. It was 50 requests a
  day, and each model call is one request. One small bug fix took 12. To use the free version, add
  `--model nvidia/nemotron-3.5-lightning:free`.
- **Why not Gemma 4 31B (free), which the tutorial suggests:** in our test on the same date, it
  answered 1 of 6 calls. Free Nemotron answered 6 of 6.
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

### Step 3: the context window

- **Never change what was already sent.** New information goes at the end. The provider can then
  reuse what it has read (the cache), and the model's earlier reasoning stays valid. The one
  exception is a turn that stops before any reply: we remove it from the end.
- **Instructions are written once per session.** They hold a few rules, the system, folder, date and
  model, and `AGENTS.md` if it exists. A change to `AGENTS.md` works from the next session.
- **`/model` adds a note to the next message.** It does not change the instructions.
- **Every request asks for caching.** Anthropic's models on OpenRouter cache only when asked. The
  free Nemotron model caches on its own, once the conversation passes about 2,100 tokens.
- **Each model call shows its tokens on stderr:** sent, cached and received.
- **`/context` totals are exact, and its parts are estimates.** The provider reports only the total.
- **Only `AGENTS.md` in the start folder counts.** The agent does not look in parent folders.
