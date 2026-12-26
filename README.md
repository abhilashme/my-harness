# My harness

A small coding agent for the terminal, in Python. You type a task. A model reads and changes the files in
your folder, runs commands, and tells you what it did.

I built it to learn how such agents work. It follows the 15 steps of
[Build Your Own Agent Harness](https://www.productcompass.pm/p/build-your-own-agent-harness) by Paweł Huryn.

![A chat is for work together with you. A headless run is for scripts, and ends with an exit code.](docs/img/step-15-modes.png)

> **Warning:** the agent can create and change files in your project without asking. Use git, or keep a
> copy. `/undo` takes back file changes, but not commands. A command that you allow has the same power as you.

## Install

You need [uv](https://docs.astral.sh/uv/) and a key from [OpenRouter](https://openrouter.ai/keys). The models
cost money: a short task with the default model, Claude Haiku 5.5, costs less than one cent.

```bash
git clone https://github.com/abhilashme/my-harness.git
```

```bash
uv tool install --editable ./my-harness
```

**On a Mac, you give the key one time.** The first start asks for it, checks it and saves it in Keychain, the
Mac's password store. When the key ends, the program asks for a new one. To change it before, type `/key`.

On other systems, this keeps the key until you close the terminal. Paste the key and press Enter:

```bash
read -rs OPENROUTER_API_KEY && export OPENROUTER_API_KEY
```

## Chat

Go to the folder of your project, and start it:

```bash
my-harness
```

| Command | What it does |
| --- | --- |
| `/new` | start a new chat. The old one is saved |
| "go back to the chat about the game" | normal words work too: the program shows the chats that fit, and you pick one |
| `/sessions` | list the saved chats of all folders, the newest first. `/sessions here`: only this folder |
| `/resume 2` | continue chat 2 of the list |
| `/model`, `/effort` | change the model, or how long it thinks |
| `/undo` | take back the file changes of the last task |
| `/cost` | show what you paid since the start. The agent asks you after each $0.50 |
| `/cost all` | list all saved chats with their cost. "What did my last chat cost?" works too |
| `/web on` | let the agent search the web, for about 1 cent per search. `/web off` ends it |
| `/permissions` | choose who decides about risky actions: you, an AI judge, or nobody |
| `/goal` | let it work alone until a check and a reviewer say done |
| `/help` | show all commands |
| `/exit` | quit. Ctrl-C only stops the current turn |

`my-harness -c` continues the last chat.

## Headless: for scripts

```bash
my-harness -p "Fix the bug in calc.py" --allow "pytest"
```

Nobody can answer questions here, so the agent refuses risky actions that the judge does not allow.
`--allow "pytest"` allows commands that start with `pytest`. `--json` prints one line for programs,
`--max-turns 20` and `--max-cost 2` set limits (without them: 50 turns and $0.50), and `--goal` with `--verify "pytest -q"` proves the result with your check.

| Exit code | Meaning |
| --- | --- |
| 0 | the work is finished |
| 1 | it is not: a limit, an error, or the model says that a part is not done |
| 2 | wrong options |
| 130 | stopped with Ctrl-C |

With `-p`, code 0 means that the model says it is done. It can be wrong. For proof, use `--goal` with `--verify`.

## What it can do

- **Tools:** read, write, edit, search, run commands, ask you a question, and send out read-only helpers.
- **Safety:** it asks before risky actions, shows the exact action, and does not read files with
  passwords or keys without your yes.
- **Memory:** it keeps what you ask it to remember. Long chats become a summary.
- **Your additions:** put project rules in `AGENTS.md`, skills in `skills/`, and MCP servers in `.mcp.json`.

## Learn more

- [DESIGN.md](DESIGN.md): one picture for each step, every decision, and what the agent does not protect.
- `src/my_harness/loop.py` is the heart of the agent. Start there.
- `uv run pytest -q` runs the tests. They use a fake model, so they cost nothing.
