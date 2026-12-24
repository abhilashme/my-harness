"""The terminal: interactive chat by default, or one task with -p."""

import argparse
import json
import sys

from .context import report, write_instructions
from .loop import Agent
from .provider import DEFAULT_MODEL, WEB_SEARCH, HarnessError, connect
from .tools import Tools

HELP = """/model [name]  show or change the model
/context       show what fills the context window
/help          show this list
/exit          quit
Ctrl-C         stop the current turn"""


def main():
    parser = argparse.ArgumentParser(prog="my-harness", description="A small coding agent.")
    parser.add_argument("-p", metavar="TASK", help="run one task, print the answer and exit")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="default: %(default)s")
    parser.add_argument("--web", action="store_true", help="allow web search (costs money)")
    args = parser.parse_args()
    if args.p is not None and not args.p.strip():
        parser.error("-p needs a task, for example: -p \"say hi\"")
    try:
        agent = Agent(
            connect(),
            args.model,
            write_instructions(".", args.model),
            Tools().menu,
            [WEB_SEARCH] if args.web else [],
            show_call,
            show_usage,
        )
        if args.p is None:
            chat(agent)
        else:
            print(agent.run_turn(args.p))
    except HarnessError as error:
        sys.exit(str(error))  # prints to stderr, exit code 1
    except KeyboardInterrupt:
        sys.exit(130)


def show_call(call):
    """Show each action on stderr, so stdout holds only the answer."""
    details = json.dumps(call["input"], ensure_ascii=False)
    print(f"-> {call['name']} {details[:150]}", file=sys.stderr, flush=True)


def show_usage(tokens):
    print(
        f"   [tokens: {tokens['sent']:,} sent, {tokens['cached']:,} of them cached, "
        f"{tokens['received']:,} received]",
        file=sys.stderr,
        flush=True,
    )


def chat(agent):
    print(f"Model: {agent.model}. Type /help for commands.")
    while True:
        try:
            line = input("\n> ").strip()
        except EOFError:
            print()
            return
        except KeyboardInterrupt:
            print("\nType /exit to quit.")
            continue
        if not line:
            continue
        if line.startswith("/"):
            if line == "/exit":
                return
            command(agent, line)
            continue
        try:
            print(agent.run_turn(line))
        except KeyboardInterrupt:
            print("\nStopped. Files that already changed stay changed.")
        except HarnessError as error:
            print(error)


def command(agent, line):
    name, _, value = line.partition(" ")
    if name == "/model":
        agent.model = value.strip() or agent.model
        print(f"Model: {agent.model}")
    elif name == "/context":
        print(report(agent))
    elif name == "/help":
        print(HELP)
    else:
        print(f"Unknown command {name}. Type /help for the list.")
