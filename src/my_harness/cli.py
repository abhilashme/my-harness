"""The terminal: interactive chat by default, or one task with -p."""

import argparse
import sys

from .loop import Agent
from .provider import DEFAULT_MODEL, HarnessError, connect

HELP = """/model [name]  show or change the model
/help          show this list
/exit          quit
Ctrl-C         stop the current turn"""


def main():
    parser = argparse.ArgumentParser(prog="my-harness", description="A small coding agent.")
    parser.add_argument("-p", metavar="TASK", help="run one task, print the answer and exit")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="default: %(default)s")
    args = parser.parse_args()
    if args.p is not None and not args.p.strip():
        parser.error("-p needs a task, for example: -p \"say hi\"")
    try:
        agent = Agent(connect(), args.model)
        if args.p is None:
            chat(agent)
        else:
            print(agent.run_turn(args.p))
    except HarnessError as error:
        sys.exit(str(error))  # prints to stderr, exit code 1
    except KeyboardInterrupt:
        sys.exit(130)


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
            print("\nStopped. The unfinished turn was dropped.")
        except HarnessError as error:
            print(error)


def command(agent, line):
    name, _, value = line.partition(" ")
    if name == "/model":
        agent.model = value.strip() or agent.model
        print(f"Model: {agent.model}")
    elif name == "/help":
        print(HELP)
    else:
        print(f"Unknown command {name}. Type /help for the list.")
