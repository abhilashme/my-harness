"""The terminal: interactive chat by default, or one task with -p."""

import argparse
import json
import sys

try:
    import termios
except ImportError:  # Windows
    termios = None

from .compaction import MIN_LIMIT
from .context import (
    memory_news,
    news_after_resume,
    read_project_instructions,
    report,
    tip,
    write_instructions,
)
from .cost import describe as describe_cost
from .cost import dollars, total
from .goal import MAX_COST, MAX_TURNS, USAGE, Goal, add_options, read_goal
from .judge import judge
from .loop import Agent
from .mcp import Approvals, Servers, explain, server_rule
from .memory import Memory, dream
from .models import NOT_TESTED, TESTED, cheapest_first, find_model, label
from .provider import (
    DEFAULT_MODEL,
    EFFORTS,
    JUDGE_MODEL,
    WEB_SEARCH,
    HarnessError,
    NoModel,
    calls,
    connect,
    effort_levels,
    spent,
)
from .question import Question
from .safety import MODES, Gate, Offer, clean, private, read_rule, visible
from .sessions import Session, describe, saved_sessions
from .skills import find_skills, list_skills
from .subagent import Subagents
from .tools import Tools

HELP = """/model [name]         change the model, for example /model haiku. Without a name: show a list
/effort [level]       how long the model thinks: low, medium, high, xhigh, max or normal
/cost                 show what this session cost until now
/chats                list your saved chats in this folder
/compact              replace the chat with a summary now
/compact-at [tokens]  show or change the size at which that happens on its own
/goal <text>          work alone until a check and a reviewer say done. Add --verify "pytest -q"
/dream                tidy the memory: merge notes and drop old facts
/allow [command]      do not ask again for commands that start like this, until you exit
/permissions [mode]   who decides about risky actions: ask (you), judge (an AI) or all (nobody)
/skills               list the skills of this project
/mcp                  list the tools of MCP servers
/context              show what fills the context window
/help                 show this list
/exit                 quit
Ctrl-C         stop the current turn"""


def main():
    parser = argparse.ArgumentParser(prog="my-harness", description="A small coding agent.")
    work = parser.add_mutually_exclusive_group()
    work.add_argument("-p", metavar="TASK", help="run one task, print the answer and exit")
    work.add_argument(
        "--goal", metavar="GOAL", help="work alone until --verify and a reviewer say done, then exit"
    )
    add_options(parser)
    parser.add_argument("--model", help=f"a name or a part of it, for example haiku. Default: {DEFAULT_MODEL}")
    parser.add_argument("--effort", choices=EFFORTS, help="how long the model thinks")
    parser.add_argument(
        "--json",
        action="store_true",
        help="for -p and --goal: print one line of JSON with the answer and the cost",
    )
    resume = parser.add_mutually_exclusive_group()
    resume.add_argument("-c", action="store_true", help="continue the last chat in this folder")
    resume.add_argument(
        "-r", metavar="ID", nargs="?", const="", help="choose an older chat in this folder"
    )
    parser.add_argument("--web", action="store_true", help="allow web search (costs money)")
    parser.add_argument(
        "--allow",
        metavar="COMMAND",
        action="append",
        default=[],
        help='run commands that start like this without asking, for example --allow "pytest"',
    )
    parser.add_argument(
        "--permissions",
        choices=MODES,
        default="judge",
        help="who decides about risky actions: ask (you), judge (an AI, the default) or all (nobody)",
    )
    parser.add_argument("--judge-model", metavar="MODEL", help=f"default: {JUDGE_MODEL}")
    parser.add_argument(
        "--compact-at",
        metavar="TOKENS",
        type=int,
        help="summarize the chat at this size. Default: 100000, or less for small models",
    )
    args = parser.parse_args()
    if args.compact_at is not None and args.compact_at < MIN_LIMIT:
        parser.error(f"--compact-at must be {MIN_LIMIT} or more")
    if args.p is not None and not args.p.strip():
        parser.error("-p needs a task, for example: -p \"say hi\"")
    if args.goal is not None and not args.goal.strip():
        parser.error('--goal needs a goal, for example: --goal "Fix the tests" --verify "pytest -q"')
    if args.goal is None and args.verify:
        parser.error("--verify works only with --goal. In a chat, type it after /goal")
    headless = args.p is not None or args.goal is not None
    if args.json and not headless:
        parser.error("--json works only with -p or --goal")
    servers = Servers(".", show_notice)
    client = session = None
    model = args.model

    def finish(ok, answer=None, error=None):
        """End a headless run with the answer and the cost."""
        paid = calls(client) if client else []
        if args.json:
            line = {"ok": ok, "answer": answer, "error": error, "model": model, "effort": args.effort}
            line["session"] = session.id if session else None
            print(json.dumps({**line, **total(paid)}))
            return
        if answer is not None:
            print(clean(answer))
        if paid:
            show_notice(f"[cost of this run: {describe_cost(paid)}]")

    try:
        somebody_there = not headless and sys.stdin.isatty()
        gate = Gate(".", args.allow, ask_user if somebody_there else None, show_notice)
        gate.mode = args.permissions
        client = connect()
        if args.model:
            args.model = model = model_at_start(client, args.model)

        def heard(answer):
            """An answer counts as words of the user, for the judge and for the memory."""
            agent.log_typed(answer)
            memory.heard.append(answer)

        helpers = Subagents(
            ".",
            lambda: agent,
            lambda call: show_call(call, "   subagent "),
            lambda tokens: show_usage(tokens, "   subagent"),
            lambda text: show_notice(f"subagent {text}"),
        )
        tools = Tools(private=private)
        question = Question(read_answer if somebody_there else None, show_text, heard)
        agents_md = read_project_instructions(".")
        memory = Memory(".")
        index = memory.index()
        skills = list_skills(find_skills(".", show_notice), show_notice)
        old = find_session(args)
        servers.start(lambda name, config: may_start(name, config, gate, somebody_there))
        model = args.model or (old.model if old else DEFAULT_MODEL)
        if args.effort:
            set_effort(client, model, args.effort)
        instructions = write_instructions(".", model, agents_md, index, skills)
        session = old or Session.new(".", model, instructions, agents_md, index)
        if not old:
            session.about["skills"] = skills
        client.log_call = session.log_call
        agent = Agent(
            client,
            model,
            session.about["instructions"],
            tools.menu | memory.menu | question.menu | helpers.menu | servers.menu,
            [WEB_SEARCH] if args.web else [],
            show_call,
            show_usage,
            session,
            args.compact_at,
            show_notice,
            gate,
            alone=not somebody_there,
        )
        judge_model = args.judge_model or JUDGE_MODEL
        gate.judge = lambda action: judge(client, judge_model, agent.typed, action)
        if old:
            about = old.about
            news = news_after_resume(
                about.get("agents_md", ""),
                agents_md,
                about.get("memory", ""),
                index,
                about.get("skills", ""),
                skills,
            )
            agent.resume(news)
            print(f"Continuing: {old.about.get('title', '')[:60]}", file=sys.stderr)

        def reach(goal, options):
            """Work on a goal. Nobody waits at the screen, so nothing may ask."""
            memory.heard.append(goal)
            before = gate.ask, question.read, agent.alone
            gate.ask, question.read, agent.alone = None, None, True
            gate.approve(options.verify)
            try:
                turns = options.max_turns or args.max_turns or MAX_TURNS
                cost = options.max_cost or args.max_cost or MAX_COST
                mode = Goal(agent, tools.run, helpers.start, show_notice, turns, cost)
                return mode.work(goal, options.verify)
            finally:
                gate.approve(None)
                gate.ask, question.read, agent.alone = before

        if args.goal is not None:
            report = reach(args.goal, args)
            finish(report.done, report.text)
            sys.exit(0 if report.done else 1)
        if args.p is None:
            lists = {"/skills": skills or "No skills in this project.", "/mcp": servers.report()}
            chat(agent, memory, gate, reach, lists)
        else:
            memory.heard.append(args.p)
            finish(True, run_typed(agent, args.p, chat=False))
    except HarnessError as error:
        if headless:
            finish(False, error=str(error))
        sys.exit(1 if args.json else str(error))  # a text goes to stderr, with exit code 1
    except KeyboardInterrupt:
        if headless:
            finish(False, error="The user stopped it.")
        sys.exit(130)
    finally:
        servers.stop()


def may_start(name, config, gate, somebody_there):
    """Starting a server runs a program that a file in the project names. So the user decides."""
    approvals = Approvals(".")
    code = approvals.code(name, config)
    if code in approvals.codes or gate.mode == "all" or [server_rule(name)] in gate.allowed:
        return True
    if not somebody_there:
        show_notice(
            f"[MCP server '{visible(name)}' not started, because nobody is here to say yes. Start a "
            f"chat to allow it always, or add: --allow {server_rule(name)}]"
        )
        return False
    print(f"\n{explain(name, config)}\n", file=sys.stderr)
    print("Why I ask: a server is a program, and it can do anything that you can.", file=sys.stderr)
    answer = choose(
        [
            ("Yes, only this time", True),
            ("Yes, always in this project, until this command changes", "always"),
            ("No", False),
        ]
    )
    if answer == "always":
        approvals.add(code)
    return bool(answer)


def find_session(args):
    """Return the saved chat that the user wants, or None for a new chat."""
    if not args.c and args.r is None:
        return None
    files = saved_sessions(".")
    if not files:
        raise HarnessError("No saved chats in this folder. Start without -c or -r.")
    if args.c:
        return Session.load(files[0])
    if args.r:
        matches = [file for file in files if file.stem.startswith(args.r)]
        if len(matches) != 1:
            raise HarnessError(f"{len(matches)} chats match '{args.r}'. Use -r alone for a list.")
        return Session.load(matches[0])
    if args.p is not None or args.goal is not None:
        raise HarnessError("With -p or --goal, use -c, or give -r the ID of a chat.")
    for number, file in enumerate(files[:20], 1):
        print(f"{number:>3}  {describe(file)}")
    try:
        choice = input("Number of the chat to continue: ").strip()
    except EOFError:
        choice = ""
    if not choice.isdecimal() or not 1 <= int(choice) <= len(files[:20]):
        raise HarnessError("That is not a number from the list. Nothing was opened.")
    return Session.load(files[int(choice) - 1])


def show_call(call, who=""):
    """Show each action on stderr, so stdout holds only the answer."""
    if call["name"] == "ask":
        return  # the question itself appears on the screen
    details = visible(json.dumps(call["input"], ensure_ascii=False))
    if len(details) > 150:
        details = f"{details[:150]} [and {len(details) - 150:,} more characters]"
    print(f"{who}-> {visible(call['name'])} {details}", file=sys.stderr, flush=True)


def show_text(text):
    print(text, file=sys.stderr, flush=True)


def read_answer(prompt):
    forget_typed_keys()
    return input(prompt)


def forget_typed_keys():
    """Forget keys that the user pressed before the question was on the screen."""
    sys.stderr.flush()
    if termios:
        termios.tcflush(sys.stdin, termios.TCIFLUSH)


def ask_user(action, reasons, offers=()):
    """Show the exact action. Return True, False, or the offer that the user takes."""
    print(f"\nThe agent asks for permission. {action}\n", file=sys.stderr)
    for reason in reasons:
        print(f"Why I ask: {visible(reason)}", file=sys.stderr)
    choices = [("Yes, only this time", True)]
    choices += [(f"Yes, and do not ask again until I exit: {offer.text}", offer) for offer in offers]
    choices += [("No", False)]
    return choose(choices)


def choose(choices):
    """Show numbered answers and return what belongs to the chosen one."""
    print("\nAllow this?", file=sys.stderr)
    for number, (label, _) in enumerate(choices, 1):
        print(f"  {number}. {label}", file=sys.stderr)
    forget_typed_keys()
    while True:
        try:
            answer = input(f"Type a number from 1 to {len(choices)}, or yes or no: ").strip().lower()
        except EOFError:
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        if answer.isdecimal() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1][1]


def show_usage(tokens, who=""):
    print(
        f"{who}   [tokens: {tokens['sent']:,} sent, {tokens['cached']:,} of them cached, "
        f"{tokens['received']:,} received]",
        file=sys.stderr,
        flush=True,
    )


def show_notice(text):
    print(f"   {text}", file=sys.stderr, flush=True)


def chat(agent, memory, gate, reach, lists):
    print(f"Model: {agent.model}. Type /help for commands.")
    print(f"Folder: {visible(str(gate.folder))}. The agent works and searches here.")
    print(f"Permissions: {gate.mode} ({MODES[gate.mode]}). To change this, type /permissions.")
    while True:
        try:
            line = input("\n> ").strip()
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print("\nType /exit to quit.")
            continue
        if not line:
            continue
        if line.lower() in ("/exit", "/quit", "exit", "quit"):
            break
        before = len(calls(agent.client))
        try:
            if line == "/goal" or line.startswith("/goal "):
                start_goal(line[5:], reach)
            elif line in lists:
                print(lists[line])
            elif line.startswith("--"):
                name = line.split()[0]
                print(f"{name} works only when you start the program. In a chat, use / and not --.")
                print("Type /help for the list.")
            elif line.startswith("/"):
                command(agent, line, memory, gate)
            else:
                memory.heard.append(line)
                print(clean(run_typed(agent, line)))
        except KeyboardInterrupt:
            print("\nStopped. Files that already changed stay changed.")
        except NoModel as error:
            print(error)
            go_back(agent)
        except HarnessError as error:
            print(error)
        if paid := calls(agent.client)[before:]:
            now = f"This session until now: {dollars(spent(agent.client))}"
            show_notice(f"[cost: {describe_cost(paid)}. {now}]")
    if agent.messages:
        print("Chat saved. To continue it, run: my-harness -c")


def run_typed(agent, text, chat=True):
    """Run what the user typed. If they want another model or an old chat, show how."""
    lines = tip(text, chat)
    if not lines:
        return agent.run_turn(text)
    show_notice(lines[0])
    return agent.run_turn(f"{text}\n\n{lines[1]}", typed=text)


def start_goal(line, reach):
    try:
        goal, options = read_goal(line)
    except ValueError as error:
        print(f"Not started. {error}\n{USAGE}")
        return
    if not options.verify:
        print("There is no --verify, so only the reviewer checks the work.")
    print("The agent works alone now and asks nothing. To stop it, press Ctrl-C.")
    print(clean(reach(goal, options).text))


def set_effort(client, model, value):
    """Set how long the model thinks. None: the model decides."""
    client.effort = value
    if value:
        levels = effort_levels(client, model)
        if levels == []:
            show_notice(f"[{model} has no effort levels, so this probably changes nothing]")
        elif levels and value not in levels:
            show_notice(f"[{model} knows only these levels: {', '.join(reversed(levels))}]")


def change_effort(agent, value):
    if value in EFFORTS or value == "normal":
        set_effort(agent.client, agent.model, None if value == "normal" else value)
    elif value:
        print(f"Not changed. Use one of these: {', '.join(EFFORTS)}, normal.")
    now = getattr(agent.client, "effort", None)
    print(f"Effort: {now or 'normal (the model decides)'}")


def show_chats(agent):
    files = saved_sessions(".")
    if not files:
        print("No saved chats in this folder yet.")
        return
    print("Your saved chats in this folder, the newest first:")
    for number, file in enumerate(files[:20], 1):
        here = "  (this chat)" if agent.session and file == agent.session.path else ""
        print(f"{number:>3}  {visible(describe(file))}{here}")
    print("To open one, type /exit. Then run: my-harness -r")


def show_cost(client):
    """Show the cost of this session, for each model."""
    paid = calls(client)
    for who, model in dict.fromkeys((call["by"], call["model"]) for call in paid):
        some = [call for call in paid if (call["by"], call["model"]) == (who, model)]
        print(f"{who:<9}{model}, {len(some)} call{'' if len(some) == 1 else 's'}: {describe_cost(some)}")
    print(f"This session: {describe_cost(paid)}")


def model_at_start(client, text):
    """Check --model before any work starts."""
    found = find_model(client, text)
    if found.model:
        if found.why or found.model != text:
            show_notice(f"[Model: {found.model}. {found.why}]".replace(". ]", "]"))
        if found.model not in TESTED:
            show_notice(NOT_TESTED)
        return found.model
    names = "".join(f"\n  {label(name, client)}" for name in found.choices)
    raise HarnessError(
        f"Not started. {found.why}"
        + (f" Use one of these full names with --model:{names}" if names else "")
        + ("" if names else " For example: --model haiku")
    )


def change_model(agent, text):
    """Change the model only to one that exists. Everything else keeps the old one."""
    client, choices = agent.client, []
    if text:
        found = find_model(client, text)
        if found.why:
            print(found.why)
        model, choices = found.model, found.choices
    else:
        print(f"Model now: {label(agent.model, client)}")
        model, choices = None, cheapest_first()
    if not model and choices:
        print("The prices are dollars for one million tokens.")
        for number, name in enumerate(choices, 1):
            print(f"  {number:>2}. {label(name, client)}")
        model = pick(choices)
    if not model or model == agent.model:
        print(f"Model: {agent.model} (not changed)")
        return
    agent.model = model
    print(f"Model: {label(model, client)}")
    if model not in TESTED:
        show_notice(NOT_TESTED)
    if getattr(client, "effort", None):
        set_effort(client, model, client.effort)


def pick(names):
    """Let the user pick a number. Everything else means no."""
    forget_typed_keys()
    try:
        answer = input("Type a number, or press Enter to change nothing: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if answer.isdecimal() and 1 <= int(answer) <= len(names):
        return names[int(answer) - 1]
    return None


def go_back(agent):
    """The model failed. Take the last one that worked, so that the chat can continue."""
    good = agent.worked_model or DEFAULT_MODEL
    if good != agent.model:
        agent.model = good
        print(f"I went back to {good}. Send your message again.")
    else:
        print("To take another model, type /model")


def set_limit(agent, value):
    number = value.replace(",", "")
    if value == "normal":
        agent.limit = None
    elif number.isdecimal() and int(number) >= MIN_LIMIT:
        agent.limit = int(number)
    elif value:
        print(f"Not changed. Give a number of {MIN_LIMIT:,} or more, or the word normal.")
    print(f"The chat is summarized at {agent.current_limit():,} tokens.")


def tidy(agent, memory):
    """Run /dream in a chat of its own, then tell this chat what the memory holds now."""
    before = memory.index()
    try:
        print(clean(dream(memory, agent.client, agent.model, show_call, show_usage)))
    finally:
        after = memory.index()
        if after != before:
            agent.notes.append(memory_news(after))


def set_permissions(gate, value):
    if value in MODES:
        gate.mode = value
    elif value:
        print("Not changed. Use one of these:")
    for mode, meaning in MODES.items():
        print(f"{'*' if mode == gate.mode else ' '} {mode:<6} {meaning}")
    if gate.mode == "all":
        print(
            "Warning: nothing protects you now. The agent can delete files and read your keys. "
            "To stop this, type /permissions ask."
        )


def allow(gate, value):
    if value == "clear":
        gate.forget()
    elif value:
        try:
            gate.remember(Offer(value, (tuple(read_rule(value)),)))
        except HarnessError as error:
            print(str(error).replace("--allow", "/allow"))
    allowed = [f"commands that start with: {visible(' '.join(start))}" for start in gate.starts]
    allowed += [f"exactly: {visible(command)}" for command in sorted(gate.commands)]
    print("Allowed until you exit:" if allowed else "Nothing extra is allowed in this session.")
    for line in allowed:
        print(f"  {line}")
    if allowed:
        print("Secret files and files outside the project still need a yes. To undo: /allow clear")
    else:
        print("To allow commands, type for example: /allow python3")


def command(agent, line, memory, gate):
    name, _, value = line.partition(" ")
    if name == "/model":
        change_model(agent, value.strip())
    elif name == "/chats":
        show_chats(agent)
    elif name == "/effort":
        change_effort(agent, value.strip().lower())
    elif name == "/cost":
        show_cost(agent.client)
    elif name == "/compact":
        if any(message["role"] == "assistant" for message in agent.messages[1:]):
            agent.compact()
        else:
            print("There is nothing new to summarize.")
    elif name == "/compact-at":
        set_limit(agent, value.strip())
    elif name == "/dream":
        tidy(agent, memory)
    elif name == "/allow":
        allow(gate, value.strip())
    elif name == "/permissions":
        set_permissions(gate, value.strip().lower())
    elif name == "/context":
        print(report(agent))
    elif name == "/help":
        print(HELP)
    else:
        print(f"Unknown command {name}. Type /help for the list.")
