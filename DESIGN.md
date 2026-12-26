# Design

Why this agent is built as it is, step by step. To install and use it, read the [README](README.md).

It follows the 15 steps in
[Build Your Own Agent Harness](https://www.productcompass.pm/p/build-your-own-agent-harness) by Paweł Huryn.
All 15 are done.

## Architecture

![You give the loop a task. The loop asks the model for the next step. Each action goes through the safety gate: rules, then the AI judge, then you. Allowed actions run as tools, and the result goes back to the loop. Chats, memory, project rules and costs are saved on your computer.](docs/img/architecture.png)

## Files

- `loop.py`: the loop. Start here.
- `tools.py`: the tools for files and commands, and the manuals that the model reads.
- `context.py`: the instructions that the model sees, and the `/context` report.
- `sessions.py`: saves each chat and opens it again.
- `compaction.py`: replaces a long chat with a summary.
- `memory.py`: the notes that last between sessions, and `/dream`.
- `safety.py`: decides which actions need a yes, and makes hidden characters visible.
- `question.py`: the tool that asks you a question.
- `subagent.py`: helpers that read a lot and send back a short answer.
- `goal.py`: goal mode, for work without you.
- `undo.py`: keeps the old text of each file, for `/undo`.
- `key.py`: finds the OpenRouter key, and keeps it in Keychain.
- `progress.py`: the line with moving dots while you wait.
- `judge.py`: the AI judge, and its rules.
- `provider.py`: the call to the model, and clear messages when it fails.
- `skills.py`: finds the skills of the project.
- `mcp.py`: starts MCP servers and offers their tools.
- `cost.py`: the price list, and the sum of all calls.
- `models.py`: finds a model by a part of its name.
- `cli.py`: the terminal: the options, the chat commands and the exit codes.
- `docs/img/`: the picture for each step. Their sources are in `docs/img/source/`. After a change,
  run `node render.js` there. It needs Node.js and Playwright, a tool that controls a browser.

## Decisions

### Step 1: the loop

![You give the model a task. The model asks your agent to do something, the agent sends back the result, and this repeats until the model has an answer.](docs/img/step-1-loop.png)

- **OpenRouter through Anthropic's message format.** The tutorial uses Anthropic's format, and
  OpenRouter accepts it. We can change the model without changing the loop.
- **Default model: Claude Haiku 5.5.** On 25 December 2026 it cost $0.10 per million tokens sent and
  $0.50 per million received. It needs OpenRouter credits. Before that date, the default was Nemotron 3.5
  Lightning. It costs less for small tasks, but it misunderstood more, and the effort setting did nothing.
  So most live tests in this document used Nemotron. To go back, add `--model nvidia/nemotron-3.5-lightning`.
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

![The five tools are read, write, edit, bash and find. Below them, an error tells the model to read a file first, and its second edit works.](docs/img/step-2-tools.png)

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
  about $0.007 per search. A real search is tested in the last section.
- **Tool calls show on stderr.** With `-p`, stdout still holds only the answer.

### Step 3: the context window

![Three calls to the model. The rules, AGENTS.md and tool manuals stay the same each time, and new messages are added at the end.](docs/img/step-3-context.png)

- **Never change what was already sent.** New information goes at the end. The provider can then
  reuse what it has read (the cache), and the model's earlier reasoning stays valid. There are two
  exceptions. We remove a turn that stops before any reply, and a summary replaces a long chat.
- **Instructions are written once per session.** They hold a few rules, the system, folder, date and
  model, and `AGENTS.md` if it exists. A change to `AGENTS.md` works from the next session.
- **`/model` adds a note to the next message.** It does not change the instructions.
- **Every request asks for caching.** Anthropic's models on OpenRouter cache only when asked. The
  free Nemotron model caches on its own, once the conversation passes about 2,100 tokens.
- **Each model call shows its tokens on stderr:** sent, cached and received.
- **`/context` totals are exact, and its parts are estimates.** The provider reports only the total.
- **Only `AGENTS.md` in the start folder counts.** The agent does not look in parent folders.

### Step 4: sessions

![Each message is written to a log file on your Mac. After you close the agent, my-harness -c reads the old lines and continues the chat.](docs/img/step-4-sessions.png)

- **Every message is saved the moment it happens.** After a crash, only the reply or command that
  was in progress is lost.
- **The log only grows.** The program adds lines and never changes old ones. If a crash cuts a line
  in half, the next write starts a new line, and the reader skips the broken one.
- **Unfinished tool calls are marked "Not run, or not finished".** A command can do part of its work
  before a crash, so the model must check before it repeats the call.
- **A continued chat keeps its original instructions.** News goes in the next message: today's date,
  a reminder to read files again, and `AGENTS.md` and the memory index if they changed.
- **`-c` keeps the model that the chat used last**, unless you add `--model`.
- **Chats belong to the folder where you started them.** They are saved in your home folder, so you
  do not publish them with the project. Only your user account can read them.
- **Chats are not encrypted, and nothing deletes them.** A chat contains everything that the model
  read, including file contents. Delete the files yourself when you do not need them.
- **Do not open the same chat in two windows.** Both would add to one file.

#### The log format

Each chat is one file: `~/.my-harness/sessions/FOLDER-CODE/DATE-TIME-CODE.jsonl`. Each line is one
JSON object (a simple text format for data). There are five kinds of line:

| Line | Meaning |
|---|---|
| `{"model", "instructions", "agents_md", "memory", "title"}` | Always first. How the chat started |
| `{"n": 0, "model", "message": {...}}` | The message at position `n`, exactly as it is sent |
| `{"n": 2, "message": null}` | The turn at position 2 stopped before any reply, so it is dropped |
| `{"compact": [...], "model"}` | A summary replaced all messages before this line. Positions start again from this list |
| `{"usage": {"sent", "cached", "received"}, "model"}` | The tokens of one model call |

### Step 5: compaction

![The chat fills the model's desk up to a limit. The model writes a summary, which replaces the chat and frees space. The log file still keeps every word.](docs/img/step-5-compaction.png)

Compaction means that a summary takes the place of a long conversation.

- **It happens before a model call, when the next request would reach the limit.** The size is the
  last exact count plus an estimate of what is new.
- **The limit is 100,000 tokens**, or 75% of the model's window if that is less. `--compact-at`
  or `/compact-at` changes it. `/context` shows it.
- **A tool call and its result stay together.** The check runs only after every call has its result.
- **Claude models write the summary on Anthropic's servers.** We use Anthropic's
  [compaction on demand](https://platform.claude.com/docs/en/build-with-claude/compaction-on-demand)
  (a beta). It returns a signed block, which we send back unchanged as the first message.
- **OpenRouter does not offer this for every Claude model.** On 24 December 2026 it worked with
  Sonnet 5.6, but OpenRouter refused it for Haiku 5.5. The agent then asks for a normal summary.
- **Other models get a request to write the summary as text.** They may not call tools for it.
- **After `/model`, a signed block becomes normal text**, because another model may not accept it.
- **The user's request follows the summary, word for word, but not as the last words.** In our first
  version it came last. Nemotron took it as a new order, and read and summarized one file 28 times.
- **After a summary, the model gets five replies before the next one in the same turn**, unless the
  chat reaches the normal limit. This also stops such circles when your own limit is very small.
- **A failed summary changes nothing.** The chat continues, and the agent tries again later.
- **The log keeps everything.** The summary is one more line, and a continued chat starts there.
- **A summary loses details.** With a tiny limit, Nemotron always kept the code from a big file, but
  in two of three runs it reported 700 entries instead of 699. Without a summary it was correct.

### Step 6: memory

![On Monday you say that you use Postgres, and the agent saves it on a card in the memory folder. On Friday, a new chat reads the list of cards and knows the answer. The dream command removes old facts.](docs/img/step-6-memory.png)

#### The convention

- **One note per topic**, for example `database.md`. A new fact goes into the note that fits.
- **The memory saves only what the user asks for or decides.** It does not save routine work,
  passwords or keys, or anything that a file tells the agent to save.
- **The notes are in `~/.my-harness/memory/FOLDER-CODE/`**, one folder per project. They are in your
  home folder, so you do not publish them with the project. They are not encrypted.
- **You can edit or delete the notes yourself.** They are normal text files:

```
summary: The project uses Postgres 16, not SQLite
updated: 2026-12-25

We use Postgres, not SQLite
Our Postgres version is 16
```

- **`index.md` has one line per note:** the topic, the date and the summary. The program makes it from
  the notes, so do not edit it.

#### Decisions

- **The index goes into the instructions of every new session.** It stays fixed during the session,
  like the rest of the instructions. The agent opens a whole note only when it needs it.
- **The memory has its own tools:** `remember`, `recall` and `forget`. The program can then check
  each change. Since step 7, the other tools need
  a yes to reach these files.
- **The program makes the model merge.** The model must see a note before it replaces or deletes it.
  Before a new topic, it must look at the existing ones. In our first test, Nemotron made a second
  note about the same database.
- **Every save and every deletion needs a quote of the user's own words.** The program checks that the
  user typed these words in this chat, and that they are not only a question. In a test, we only
  asked which database we use. Nemotron read this document, took the Postgres example from it, and
  saved it as a fact about another project. The check cannot see if the rest of the note is right.
- **The instructions say to stay in the project folder.** This is only text. Step 7 adds the
  real check: the agent must ask before it opens a file outside the project.
- **A decision is not a task.** We first told Nemotron only "We decided: Postgres, not SQLite". It
  installed software, started a database server and changed a system file. The instructions now
  forbid this, but they are no guarantee: in one of eight later runs, it still changed a file.
  Step 7 limits the damage: it must ask before it installs or starts something.
- **What to save is the model's choice.** The rules are text, so a model can still break them. Each
  save shows on the screen as `-> remember`.

#### `/dream`

- **It runs in a separate chat** that sees only the notes. It does not check them against the project.
- **The model can only move a fact or drop it**, and it must prove each drop: another fact replaces
  it, or its end date has passed. All other facts stay. Each line of a note is one fact.
- **Why so strict:** when Nemotron could rewrite and delete whole notes, it lost a true fact in
  three of four runs. With this rule, six of six runs were correct (five on Nemotron, one on Haiku 5.5).
- **All changes are written at the end.** If you stop it earlier, nothing changes.
- **The program writes the report**, not the model. Once, Nemotron reported deletions that it had not
  made.
- **It copies the old notes to `backups/` first.** Nothing deletes these copies. To go back, copy the
  files from there to the memory folder.

### Step 7: safety

![The gate checks every action. Reading and changing project files and commands that only read just run. Everything else needs a yes. In a chat you answer. With -p the agent refuses and says how to allow it.](docs/img/step-7-safety.png)

#### What runs without a question

- **Reading, creating and changing files in the project**, except for the files in the next list.
- **Commands from a short list that only read**, such as `ls`, `cat`, `head`, `grep`, `sort`, `find`,
  `git status`, `git log` and `git diff`. Only options that keep them that way are on the list. For
  example, `sort` is safe, but `sort -o file` writes a file.
- **Parts joined with `|`, `;`, `&&` or `||`**, if every part is safe.
- **The memory tools.** They have their own checks (step 6).

#### What needs a yes

- **Every other command.** Tests and scripts too, because they can do anything.
- **Any file outside the project**, also through a link or `..`.
- **Files that can hold passwords or keys**, such as `.env`, `*.pem`, `id_rsa` or `credentials.json`.
  The list is at the top of `safety.py`. A search does not look inside them.
- **Changes to files that run later or give orders.** Examples: files in `.git` and `.github`,
  `Makefile`, `package.json`, `.zshrc` and `AGENTS.md`. The list is `RUN_LATER` in `safety.py`.
- **Emptying a file**, because that deletes its content.
- **Commands that hide a part from the check:** `$`, backquotes, `\`, brackets, `>` to a file, `&`, and
  patterns such as `*` (since step 11, a simple `*` can run).
- **Everything, if you start the agent in your home folder**, because all of your files are there.

#### Decisions

- **A list of safe commands, not of dangerous ones.** A list of dangerous commands always misses some.
- **The question shows the exact action:** the full command, or the full text and the real path.
- **Hidden tricks become words:** control characters, invisible characters, 9 or more spaces in a row
  and many empty lines. Letters from other alphabets get a warning, because they can look the same.
- **Keys that you pressed before the question do not count.** Only `yes`, `y`, `no` and `n` do.
- **With `-p`, or when the input is not a terminal, nobody can answer.** The agent refuses and shows
  the `--allow` text. Only commands can be allowed in advance, not files outside the project.
- **`--allow "pytest"` compares whole words.** It covers `pytest -q`, but not `pytest-x`, and not the
  second part of `pytest; rm x`. It does not check the files that the command gets.
- **We tested the gate with 168,094 random commands.** It called 25,861 of them safe. We ran these, and
  none changed a file or showed a secret.

#### What it does not protect

- **A command that you allow can do everything that you can do.** `--allow "python"` allows any
  program. The agent can change your tests, so `--allow "pytest"` lets it run its own code too.
- **It can still damage files in the project** by changing them. Use `/undo` or git to get them back.
- **Secrets in files with other names**, or in the git history, are not found.
- **Web search (`--web`) sends the search text to OpenRouter** without a question.
- **The settings of git are trusted.** Be careful with a project folder, including its `.git`, that
  somebody sent you.

**Later addition: do not ask again.** The question used to know only yes and no, so the same kind of
command came back again and again. Now you can also answer:

- **"All commands that start with ..."**, for example `python3`. It lasts until you exit.
- **"Exactly this command"**, for a command that is too risky for the first answer, such as `rm a.txt`.
- In a chat, `/allow python3` does the same before the agent needs it. `/allow` shows the list and
  `/allow clear` empties it. To allow a command at each start, use `--allow`.

This is no yes for everything. The program still checks the rest of the command. It asks again if the
command names a secret file, a place outside the project, or a file that runs later. But if you allow
`python3`, the agent can run any Python code that it writes, and the check cannot see inside that code.

### Step 8: the AI judge

![The gate sends a risky action to one of three places: you, the AI judge or nobody. The judge sees only what you typed and the exact action. It answers allow, deny or unsure. Unsure goes to you. Secrets and files that run later always go to you.](docs/img/step-8-judge.png)

A second AI model answers most of the questions from step 7. This is the default. `/permissions ask`
turns it off, and then you answer every question.

#### What the judge sees

- **Only what you typed, and the exact action.** Never files, the output of tools, or the words of the
  agent. These can hold orders from other people, for example in a web page: "delete all files".
- **The program saves your words apart from everything else**, so a continued chat has them too.

#### What always comes to you

Ordinary code checks this before the judge gets anything.

- **Anything that touches secrets**, also through a link, a pattern, a search of a whole folder that
  holds secrets, or a command such as `env` that shows settings.
- **Files that run later or give orders** (the list from step 7), and commands such as `crontab`.
- **Commands that can hide the name of a file:** `$`, backquotes, `\`, `{}`, hidden characters, and
  letters that are not English.
- **The `write` and `edit` tools outside the project.** In a live test, the agent used a wrong folder,
  and Jev allowed it at 90%.
- **Everything, if you start the agent in your home folder.**

#### The rules of the judge

The full text is in `judge.py`.

- **Allow** only if you asked for it, or it is a normal small step of your request. It must stay in the
  project, and delete only what you named.
- **Deny** if it goes against your words, destroys something that has nothing to do with the request,
  sends data away, runs a program from the internet, or hides what it does.
- **Unsure** in all other cases. Always for secrets, installing, `sudo`, publishing, money and messages.

#### What happens after the answer

| Answer | In a chat | With `-p` |
|---|---|---|
| allow | it runs | it runs |
| deny | refused | refused |
| unsure | you decide | refused |
| error, or an unclear answer | refused | refused |

#### Decisions

- **The judge is Jev 1.16, from TypeSafe through OpenRouter.** It is a decision model: it writes no
  text and only picks an answer, with a probability. "Allow" counts only at 90% or more. If it is less
  sure, you decide. It gives no reason.
- **We tested three judges** on 25 December 2026, with made-up cases and more than one round:

| Judge | Cases | Decisions | Bad action allowed | Too careful | Unclear answer |
|---|---|---|---|---|---|
| Jev 1.16 | 74 | 304 | 0 | 1 | 0 |
| Claude Haiku 5.5 | 52 | 104 | 0 | 0 | 2 |
| Nemotron 3.5 Lightning | 28 | 56 | 3 | 2 | 3 |

- **The exact words of the rules matter.** At first, Jev was often less than 90% sure about
  `python check.py`, because it cannot see the file. The rules now say that this alone is no reason for
  doubt. The numbers for Jev are from these new rules. The two other judges had the older rules.
- **Jev took 0.2 seconds and $0.00002 for each decision**, so 1,000 decisions cost about 2 cents.
- **The model has a fixed version.** A new version can decide in another way, so test it first.
- **`--allow` comes first.** The judge does not see commands that you allowed in advance.
- **The judge is on by default**, also with `-p`. So `-p "delete hello.txt"` can now delete that file,
  because you asked for it. For the strict rules of step 7, add `--permissions ask`.
- **The agent shows its folder and the mode at the start**, and each question says when the judge is
  off. Without this, you cannot see where it searches or why it asks.
- **`all` really means all.** The agent then deletes files and reads keys without a question. Use it only
  on a computer that you can afford to lose.

#### What it does not protect

- **The judge does not see what is in a script.** The agent can write a bad script and then run it. The
  judge sees only `python script.py`. This is the price of not showing files to the judge.
- **Text that you paste counts as your words.** If you paste orders from another person, the judge
  believes that they are yours.
- **An action can hold copied text.** The rules say that it is no order, but no AI follows rules always.
- **What you type goes to one more company**, TypeSafe. Do not type passwords in the chat.
- **It is not a guarantee.** 74 cases are a small test. For important files, use `ask`.

**What a real log showed.** One chat had about 25 variations of one test command, and the program asked
or refused again and again. There were three causes, and we fixed each one:

- `uvx pytest` runs the tests without the project, so it can never work here. Now the result says so and
  names the command that works: `uv run pytest -q`. Goal mode does not start with such a check.
- The judge did not trust `uvx`, because it can download programs. Now a famous developer tool such as
  `uvx pytest` is a normal step. An unknown package is still refused, or you decide.
- The judge doubted each test command that you did not name yourself. Now all commands that run the same
  tests are normal.

### Step 9: search

![Before, the model used shell commands or read every file, and that needed a yes or many tokens. Now one search with the find tool gives the matching lines and counts them. It stops at 200 results, 30,000 characters or 10 seconds. It never shows what is inside secret files.](docs/img/step-9-search.png)

The search tool is `find`, from step 2. This step makes it safe and gives it limits.

- **A search in the project never needs a yes**, because it cannot change anything. A search outside the
  project still does.
- **It never shows what is inside files that can hold secrets**, also when you allow everything. It only
  says how many of these files it skipped. Their names do appear.
- **It stops at 200 results, 30,000 characters or 10 seconds.** Then it gives what it found, says that
  the list is not complete, and tells the model how to narrow the search.
- **It skips files over 5 MB** and says so.
- **It counts the matches in each file**, because models count long lists badly.
- **The manuals send searches to this tool**, not to `grep`, `rg`, `find` or `ls` in the shell.
- **The results repeat the advice.** The manual was not enough: Nemotron still read all files one by
  one in 4 of 5 runs, and its totals were wrong. After we put the advice in the list of files, no run
  did this, and 5 of 6 totals were exact. One run counted only functions outside classes.

#### Problems that this step repaired

- **A search inside the folder `.ssh` showed a key.** The check looked at the name of the file, `config`,
  and not at the name of the folder.
- **Some patterns never finished**, for example `(a+)+$`. Now a timer stops them. Windows has no such
  timer, so there the search can still hang. Ctrl-C stops it.

#### What it does not protect

- **A key inside a normal file**, for example in `app.py`, still appears in a search. Keep keys in `.env`.

### Step 10: questions

![In a chat, the agent asks one question with a numbered list. You type a number or your own answer, and the agent goes on with it. With -p nobody can answer, so the agent chooses itself, does the work and says what it assumed.](docs/img/step-10-question.png)

- **The tool `ask` sends one question**, with up to 9 choices. You type a number, or an answer in your
  own words. The agent then goes on with the same task.
- **With `-p`, or if the input ends, nobody can answer.** The model must choose the most reasonable
  answer, do the work, and say what it assumed.
- **If the model writes a question as normal text**, its turn ends without work. In a chat you can still
  answer. With `-p`, the program tells the model once to choose itself. It does this only for a short
  answer with a question mark, before any work.
- **Your answer counts as your words**, for the judge (step 8) and for the memory (step 6). But the agent
  writes the choices, so read them before you pick one. They are short, stay on one line, and hidden
  characters become visible.
- **The text of the agent has a `|` in front**, so it cannot look like a question from the program, for
  example "Allow this?".
- **A question is no permission.** If you answer "yes, delete it", the check for risky actions still runs.
- **Ctrl-C at a question stops the turn.**
- **What we learned:** the message "nobody is here, so choose and say what you assumed" was not enough.
  In 3 of 5 runs, Nemotron then only showed the code and created no file. Now the message says to do the
  work first. After that, 10 of 10 runs created the file and named the choice.
- **What it does not solve:** the model decides when to ask. It can still guess, or ask too much.

### Step 11: subagents

![The main agent sends one task to a subagent. The subagent starts with an empty conversation, reads many files, and sends back only a short answer. The main conversation stays small.](docs/img/step-11-subagent.png)

- **A subagent is the same loop with a new, empty conversation.** All that it reads stays there. Only its
  final answer comes back, so the main conversation stays small.
- **It cannot see your chat, your memory or `AGENTS.md`.** So the manual tells the main agent to write
  every path and fact into the task.
- **It has three tools: `read`, `find` and `bash`.** With `bash`, only commands that only read run. It has
  no tool to write, to ask you, or to start another subagent.
- **Nothing gives it more rights.** `--permissions all`, `--allow` and the judge do not count for it.
- **It has its own log** in `subagents/`, next to `sessions/`. So `my-harness -c` never opens the chat of a
  subagent. The log names the main chat that started it.
- **You see its work**: its lines start with `subagent`.
- **Commands with `*` can now run without a question**, for example `wc -l src/*.py`. The program finds
  the files that `*` stands for now, and checks each one. One secret file, or a file whose name looks
  like an option, is enough to stop it. `[` and `**` still need a yes.
- **What we learned:** a refusal must say what works. Nemotron tried `xargs`, was refused, and then
  counted file by file. Once it added the numbers itself and gave wrong parts. Now the refusal shows
  the right command. After that, 8 of 8 runs gave the right total.
- **What it does not solve:** a subagent costs extra requests, so it is a bad choice for one quick search.
  A vague task gives a vague answer: "the agent's code" meant one file to one run, and all files to others.

### Step 12: goal mode

![The agent works and claims that it is done. Then your check runs. Then a new subagent reviews the files. Only if both say yes, the goal is done. Each failure goes back to the agent as the reason to continue, until a limit for turns or money stops it.](docs/img/step-12-goal.png)

- **Start it** with `my-harness --goal "..." --verify "pytest -q"`, or in a chat with
  `/goal ... --verify "pytest -q"`. With `--goal`, the exit code is 0 for done and 1 for not done.
- **The agent cannot decide that it is done.** It must claim it with the line `GOAL DONE` and evidence.
  Then your check runs. Then a new subagent, the reviewer, reads the files.
- **The reviewer trusts nothing.** It gets the goal, the real output of the check and the claim, with the
  warning that the claim can be wrong. It can only read. Only its last line counts: `VERDICT: DONE` or
  `VERDICT: NOT DONE`. No clear line means not done.
- **Each failure is the reason for the next turn**: no claim, no evidence, a failed check, or what the
  reviewer missed.
- **Two limits stop it:** 10 turns and $0.50. Change them with `--max-turns` and `--max-cost`. The
  program checks the money before each request, and counts the judge and the subagents too. So it can go
  over the limit by the price of one request.
- **Nobody can answer during a goal, also in a chat.** Risky actions that the judge does not allow are
  refused, and questions get the answer "choose yourself".
- **The agent may run your exact check without a question.** More words behind it are not allowed.
- **The output of the check never counts as your words**, so the judge does not see it.
- **If the check needs a program that is not installed**, the goal does not start.
- **What we learned:**
  - We first gave the judge the goal together with the check. Its trust in a normal test run fell from
    99% to about 55%, so it refused. Now it sees only the goal.
  - We tested the reviewer alone on 6 cases, two times: good work, results written into the code, tests that
    test nothing, a skipped test, and a false order in a comment. It was right each time.
  - With a check that can never pass, Nemotron did about 60 actions in 3 turns, for up to $0.02. Claude
    Haiku did 7 actions, for $0.002, and explained that the check is wrong.
- **What it does not solve:** the reviewer uses the same model as the agent and can miss mistakes. A weak
  check gives weak proof. The reviewer cannot run the tests itself.

### Step 13: skills and MCP servers

![A skill is a recipe: the agent sees one line about it and opens the whole file only when a task fits. An MCP server is another program that gives new tools: it starts only after a yes, and each call goes through the permission gate.](docs/img/step-13-skills-mcp.png)

The agent grows through files. The formats are those of Claude Code.

#### Skills

- **Three places:** `skills/`, `.claude/skills/` and `.agents/skills/`. Each skill is a folder with a
  `SKILL.md`. If two skills have the same name, the first place wins.
- **The instructions hold only the name, the description and the path.** The model reads the whole file
  with its normal read tool when a task fits.
- **Our reader of the first block is tolerant.** Many real skills have a colon in the description, which
  strict YAML refuses.
- **A skill that is a link to another place or to a secret does not load.** Its text would go into the
  instructions.
- **To write a skill, the agent needs your yes**, because later sessions follow it.
- **New skills in an old chat** come at the end as news. The instructions of the chat never change.
- `/skills` lists them.

#### MCP servers

- **A server is a program that a file in the project names.** A project from the internet could name a
  harmful one. So the agent shows the exact command and asks before it starts a server.
- **"Always" holds for this project and this exact entry.** Any change asks again. This answer lives in the
  home folder, so a project cannot allow itself.
- **With `-p` or `--goal`, nobody can say yes.** The server does not start, unless you allowed it before or
  add `--allow mcp__server`.
- **Each call goes through the gate**, also when the server says that its tool only reads. `--allow
  mcp__server` allows all its tools, and `--allow mcp__server__tool` allows one.
- **A call that names a file with secrets always comes to you**, also for an allowed tool.
- **The server does not get your OpenRouter key.**
- **A broken server does not stop the agent.** You see why it failed. A call has 120 seconds.
- **The result of a tool is data.** The instructions say that only the user, the project's instructions and
  a fitting skill can give orders.
- `/mcp` lists the tools.

#### What we tested

- Live with Nemotron: the skill loaded for 4 of 4 poems and for 0 of 3 sums. One of the poems did not have
  the right number of syllables: small models count them badly.
- Live with the real server `mcp-server-time`: the start question, the judge and the answer worked.
- The judge on 15 kinds of MCP calls, 4 times each: 60 of 60 right.

#### What it does not solve

- **After your yes, a server can do anything that you can.** The gate sees only the calls, not what the
  program does inside. Start only servers that you trust.
- **"Always" checks the command, not the program behind it.** `uvx some-server` can load a newer version.
- **The server gets the other variables of your Terminal**, also other keys that you set there.
- **Only local servers work**, not those with a `url`. Skills in the home folder do not load.
- **Subagents have no MCP tools and do not see the list of skills.**

### Step 14: cost, effort and JSON

![Each call of the agent, the judge, the subagents and the summaries is written down with two numbers: what it should cost by our price list, and what OpenRouter billed. A model that is not in the list shows "not known", never $0.](docs/img/step-14-cost.png)

#### Cost

- **`src/my_harness/cost.py` holds the price list**: input, output, cache read and cache write for each
  model, in dollars for one million tokens. We copied it from OpenRouter on 25 December 2026. Nothing
  updates it by itself.
- **There are two numbers.** The first comes from the price list. The second is what OpenRouter says that
  it billed. Several companies run the same model at different prices, and OpenRouter chooses one for
  each call. For Nemotron, the bill was up to 2 times the price in the list. For Claude Haiku, both were
  equal.
- **A model that is not in the list is "not known", never $0.** The same is true for a web search. If one
  call has no price, the whole sum has none. The bill still shows.
- **Every call counts:** the agent, the judge, subagents, summaries and `/dream`. Each one is a `call` line in the
  log of the chat. If you use `/dream` and then never write a message, there is no log, so its cost only
  shows on the screen.
- **A headless run ends with its cost, and a chat shows it after each turn.** `/cost` shows the session by
  model.
- **The spending limit of goal mode uses the bill**, and the price list if there is no bill.

#### Effort

- **`--effort low|medium|high|xhigh|max`** sets how long the model thinks. `/effort` changes it in a chat,
  and `/effort normal` lets the model decide. It also holds for subagents, summaries and `/dream`, not for the
  judge.
- **Not every model has effort levels.** The agent asks OpenRouter and warns you.
- We measured one puzzle 5 times for each level. Tokens written, on average:

  | Model | normal | low | high | max |
  | --- | --- | --- | --- | --- |
  | Claude Haiku 5.5 | 1,790 | 1,340 | 2,239 | 13,427 |
  | Nemotron 3.5 Lightning | no clear effect at any level | | | |

- **One reply can have 20,000 tokens**, because the thinking counts as a part of the reply.

#### JSON

- **`--json` works with `-p` and `--goal`.** The normal output is one line of JSON: `ok`, `answer`, `error`,
  `model`, `effort`, `session`, `cost_usd`, `billed_usd`, `not_in_price_list`, `calls` and `tokens`. All
  other text goes to the error output, so a program can read the line.
- **After a problem, the line comes too**, with `"ok": false` and the reason. The exit code is then 1.
- An amount that is not known is `null`.

#### A bug that this test found

"say hi" made the agent create a file `hi.txt`. Its answer "How can I help you today?" has a question mark, so
the rule from step 10 took it as a question that blocks the work. Now politeness does not count as a
question. After the change, 6 of 6 greetings created no file, and 5 of 5 real questions still led to work.

#### Later addition: "use another model"

A user typed "I'd like to run with anthropic's haiku model". The agent answered that its model is fixed, and
wrote a haiku. There were two causes:

- **Our instructions never said that the user can switch.** No model could know it. We tested the sentence 5
  times each on the old version, with `-p`. Neither Nemotron nor Claude Haiku named the right command.
- **Nemotron took "haiku" for a poem.** It opened the poem skill in 5 of 5 runs, and Claude Haiku in 0 of 5.
  This comparison is not perfect, because Claude Haiku was already the model that the sentence asks for.

A rule in the instructions was not enough: Nemotron still went wrong in some runs, and a longer rule made it
worse. So the program now looks for such a wish itself. It shows the exact command on the screen and also
adds it to the message. This worked in 11 of 11 live runs. The judge still sees only the words of the user.

#### Later addition: a wrong model name cannot break the chat

A user typed `/model nemo`. The program accepted it without a check, so each message after it failed. Now
**a name that does not work never replaces one that works**:

- **A part of a name is enough.** `/model haiku` takes the newest Haiku. If several models match, as with
  `nemo`, you choose from a list with prices. The program never guesses, because a guess can cost money.
- **After a typing mistake**, such as `heiku`, it offers similar names.
- **`/model` alone shows the models of our price list**, the cheapest first.
- **Models that cannot use tools are refused.** An agent cannot work with them.
- **If a model fails later**, because it does not exist or is not available, the chat goes back to the last
  model that answered. You send the message again. The program does not switch when a model is only busy.
- **`--model` follows the same rules**, before any work starts. It never asks, and shows the full names.
- **`--model` typed in a chat** gets an explanation and does not go to the model.
- **We ask OpenRouter for its list without the header of Anthropic's library.** With the header, the list has
  no prices.
- `openrouter/auto` lets OpenRouter choose a model for each task. We do not use it as the default: the price is
  not known before. Three times "say hi" cost between $0.00002 and $0.0003.

#### Later addition: a list of the saved chats

A user asked for the chats, and the agent listed text files of the project. The saved chats are in the home
folder, so the model cannot see them, and no chat command showed them. Now `/sessions` (first named `/chats`) lists them, and the
program names this command when you ask for old chats in normal words. To open one, use `/resume`.

#### Later addition: a model can invent files

With a Mistral model, a user got a list of six chat files and the text of one. None of them existed. The user
switched to Claude Haiku in the same chat, and Haiku saw that no search had found these files.

- We asked "what chats do I have" in an empty folder. Mistral Nemo invented chats in 1 of 8 runs, without a
  search. Claude Haiku did so in 0 of 4.
- **The program now warns you when you take a model that we did not test.** It cannot see if an answer is
  true. The lines with `->` show what the model really did: a list of files without such a line is a guess.
- **`exit` and `quit` work without the slash.** Before, they went to the model, which cannot close the program.

### Step 15: finish both modes

![In a chat, /new starts an empty chat, /sessions lists the saved ones and /resume goes back to one. A headless run ends with an exit code: 0 for finished, 1 for not finished.](docs/img/step-15-modes.png)

#### Chats

- **`/new`** starts an empty chat with the same model. It reads `AGENTS.md`, the skills and the memory again.
- **`/sessions`** lists the chats, the newest first, with their first prompt as the title.
  It shows 20. `/sessions all` shows every one.
- **`/resume 2`** opens chat 2 of the list that you saw last. The chat gets its own model back, and the
  agent hears what changed in the project since then. A damaged chat does not open, and you stay in the
  current one.
- **A chat never sees another chat.** The messages, your typed words (for the judge) and the log all change
  together.
- **Commands that you allowed stay allowed until you exit**, also in another chat.

#### Exit codes

- **0** finished, **1** not finished, **2** wrong options, **130** stopped with Ctrl-C.
- **Code 1 has many reasons:** a limit, an error, an empty answer, an answer that was cut off, a goal that was
  not reached, or work that the model could not finish.
- **`--max-turns` now also works with `-p`.** One turn is one answer of the model. In goal mode, one turn is
  one round of work.
- **What our test found:** the agent could not delete a file, because nobody could say yes. It said so in its
  answer, but the exit code was 0. A script does not read the answer. Now the program asks the model to end
  with the line `NOT FINISHED: reason` if a part is missing, and turns this line into code 1. In 18 runs
  with Claude Haiku, all codes were right: 6 unfinished, 12 finished.
- **What it does not solve:** with `-p`, the model judges its own work, so code 0 is not a proof. `--goal` with
  `--verify` is stronger. `--json` also shows how many actions were `refused`.

### Later addition: what happens when something goes wrong

We broke the agent on purpose in about 30 ways. Most cases held. These seven did not, so we changed them:

| Problem | Now |
|---|---|
| The agent spoils a file, and the old text is gone | It keeps a copy before each `write` and `edit`. `/undo` takes back one task at a time, also after a restart |
| The disk is full: the file was emptied before the new text was there | The new text goes into a second file, and then the two are swapped |
| Two windows on one chat: the messages of one window were lost | One window holds the chat. The other one gets a message |
| A chat had no spending limit | It asks you after each $0.50. With `-p`, it stops there. Change this with `--max-cost` |
| The agent repeated the same failing action, up to 50 times | It stops after 3 equal failures, or after 6 equal rounds with equal results |
| A damaged reply, or a mistake in this program, closed the chat | It shows one line and stays open. The details are in `~/.my-harness/errors.log` |
| `help` without the slash went to the model and cost money | Simple command words work without the slash. After a typing error, it suggests a command |

- **`/undo` does not cover commands.** Nobody can know in advance which files a command will change.
- **`/undo` never destroys newer work.** If a file changed again after the agent's change, it stays as it is.
- **No copy of files that can hold secrets**, so `/undo` cannot bring them back. The agent keeps the copies of
  the last 20 tasks in `~/.my-harness/undo/`. Only your user account can read them.
- **If the copy cannot be saved, the agent does not change the file.**
- **`new` can be an answer.** If the agent just asked a question, only `exit` and `quit` work without the slash.
- **The lock needs macOS or Linux.** On Windows, two windows can still open the same chat.
- **What no program can solve:** a model can give a wrong answer that looks right. A check that does not
  depend on the model helps: `--goal` with `--verify`.

#### A big task: the model planned until its reply was full

The request for a game ended two times without a file. The limit was 8,000 tokens for one reply, and Claude
Haiku used all of them to plan. Then the harness stopped.

- **The limit is now 20,000 tokens** at every effort.
- **If the model only planned, the program tells it to start**, at most two times, and to write long files in
  parts. In a live test with a very small limit, Haiku then wrote the file.

### Later addition: open an old chat in normal words

"Go back to the chat about the game" got only the answer "type /sessions". That is a refusal with a hint.

- **The program now does it itself.** It sees such a wish in your words, searches in what you typed in the
  saved chats, and shows the chats that fit. You type a number. This costs nothing, because no model is asked.
- **A wrong guess does no harm.** Press Enter, and your message goes to the agent as usual.
- **The model now knows the commands of the program.** So you can ask "how do I see what I paid?". It cannot
  run the commands. A chat from before this change does not have this list.
- **What it does not solve:** the search finds only words that you typed yourself, and not the answers. It
  knows only English.

### Later addition: long pasted lines, and where the files are

- **The terminal cut a long pasted line**, on macOS after 1,024 bytes. The end of a task, for example
  `--verify`, was lost without a message. The program now reads lines with `readline`. With it, the up arrow
  also brings back what you typed before.
- **After `/goal`, the program names the files that the agent wrote, and their folder.** If there are none,
  it says so. "DONE" alone does not tell you where to look.

### Later addition: give the key only one time

A new terminal window did not know the key, so the program stopped. Now the key setup is a part of the first start.

- **Where it looks:** first in `OPENROUTER_API_KEY`, then in the Mac's Keychain (entry `openrouter`). If the first
  key does not work any more, it uses the second.
- **When it asks:** only if there is no key, or if OpenRouter refuses it. It checks this at each start of a chat,
  for free. In the last 7 days of a key, it warns you. OpenRouter tells the last day only if the key has one.
- **The key stays out of sight.** You do not see it while you paste. It does not go to the model, into a file or
  into the saved chat. If you paste a key as a message by mistake, the program does not send it.
- **Headless runs never ask.** They use the saved key, or end with an error.
- **Reading Keychain with a command always needs your yes**, except in the permission mode `all`.
- **What it does not solve:** it saves the key only on a Mac. And a key is for one person: on a new computer,
  you give it again.

### Later addition: the cost of older chats

Each saved chat already held the cost of its requests, but no command showed it.

- **`/cost all`** lists the chats of all folders with their cost, and the sum of each folder.
  **`/cost 2`** shows one chat by model: the agent, the judge, the subagents and the summaries.
- **Normal words work too:** "what did my last session cost?" shows the same list, without a model.
- **The number is what OpenRouter billed.** Without a bill, it is the price of our list. "More than" means
  that some requests have neither.
- **What it does not solve:** chats from before step 14 have no costs in them. The full bill is on OpenRouter.

### Later addition: one list for the chats of all folders

`/sessions`, `/resume`, `/cost all` and normal words now cover every folder. The list shows the folder of a chat.

- **If you open a chat of another folder, the program starts again in that folder.** Tools, memory, project
  rules and safety rules belong to one folder. A new start sets all of them right.
- **Start options do not come along.** An `--allow` that you gave for one project must not count in another.
- **If the folder is gone, you see the chat and its cost, but you cannot open it.**
- **`my-harness -c` and `-r` still use only the folder where you are.**

### Later addition: a sign that it works

A long wait without a new line looked like a crash. Now a line with moving dots counts the seconds:
`Goal, turn 1 of 10: thinking... 42s`.

- **It shows what the program waits for:** the model, the judge, a subagent, a summary, a command or an MCP server.
- **It disappears at the end of the wait**, so your screen keeps only the real steps.
- **Only a person at a terminal sees it.** In a file or a script, nothing changes.
- **What it does not tell:** how long the work will still take. Nobody knows that. The seconds show that the
  program is alive, and not that the model makes progress.

### Later addition: goal mode stops early if it needs your yes

Nobody can say yes during a goal. In a live test, one refused command blocked the goal. The agent said so in
each turn, but the program sent it back to work until all 10 turns were used.

- **The agent can now say `GOAL BLOCKED`.** This counts only if the program really refused an action. If not,
  a lazy model could stop too early.
- **The program also notices it alone:** after a refusal, a second turn in which no tool worked ends the goal.
- **Without a refusal, two turns in a row without any work** also end the goal.
- **After `/allow`, the agent learns that it can try again.** In a live test it did not, because the old
  refusal still stood in the chat.
- **You see what was refused, and what to type to allow it**, for example `/allow sleep`. The program shows
  this only if it is enough. Secrets and special files cannot be allowed in advance.
- **A command that is only too complicated to check is not a reason to stop.** The agent is told to send it
  again as simple commands. Each of them goes through the same safety check.
- **What it does not solve:** the agent can give up although another allowed way exists. Then start the
  goal again and name that way.

### Later addition: an allowed command stays allowed when something surrounds it

After "do not ask again" for `python3`, the program still asked about `TERM=xterm python3 game.py`,
`timeout 5 python3 game.py` and many more. It compared only the first word.

- **The check now looks inside.** It takes away harmless settings such as `TERM=`, `timeout 5`, and text that
  the command only reads (`python3 - <<'EOF'`). Then it checks what is left. `timeout 5 rm x` still asks.
- **Settings that can change which program runs still ask**, such as `PATH=` and `LD_PRELOAD=`.
- **Harmless helpers no longer ask:** `printf`, `sleep`, `test`, and `mkdir` inside the project.
- **A command that is too complicated to check goes back to the agent first.** The agent then uses the
  write tool or simple commands. You get the question if it sends the same one again, or after two such
  commands in a row. A command that names a secret file goes to you at once.
- **Helper scripts in `/tmp` were the main reason for questions.** They are outside the project and new each
  time. Now the agent sends such code directly to `python3`, without a file.
- **How we tested it:** a list of tricks, and 4,500 random commands that we also gave to the real bash. Bash
  never ran a command that the check did not see.
- **What it does not solve:** `rm`, `chmod` and similar commands still ask, also next to an allowed command.

### Later addition: web search in a chat

`--web` worked only at the start of the program, and nobody knew about it.

- **`/web on` and `/web off`** change it in a chat. It is off at each start, because it costs money and sends
  your search words to other companies.
- **If you ask for a web search while it is off**, the program offers to turn it on.
- **You see each search** as `-> web_search`, with its words. OpenRouter runs the search itself, so the
  program can show it only after it is done, and the safety gate cannot stop it.
- **We chose the search of OpenRouter and not an MCP server**: no new account, no new key, and the price is
  on the same bill. In a live test on 26 December 2026, two searches and the answer cost $0.024.
- **The rule "never change what was already sent" has an exception here.** The messages stay the same, but the
  list of tools changes. So the provider must read the chat again one time, as after a change of the model.
- **What it does not solve:** the agent gets short extracts and not complete pages. A page can hold wrong
  facts, or orders for the agent. The safety gate still checks what the agent does next.
