"""MCP: tools from other programs, listed in .mcp.json in Claude Code's format.

A server is a program that we start. We talk with it through its input and output, one JSON message
per line (JSON-RPC). Because a server can do anything on this computer, the user must agree to its
exact command first.
"""

import hashlib
import json
import os
import queue
import re
import signal
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .progress import Waiting
from .provider import KEY_VARIABLE, HarnessError
from .safety import visible
from .sessions import project_folder
from .tools import ToolError, shorten

FILE = ".mcp.json"
VERSION = "2025-06-18"  # of the protocol. The server may answer with another one
START_TIME = 60  # seconds. The first start can download the server
CALL_TIME = 120
MAX_DESCRIPTION = 2_000  # characters
MAX_NAME = 128


class ServerError(Exception):
    """The server did not do its part."""


class Server:
    """One running MCP server."""

    def __init__(self, name, config, folder):
        self.name, self.config, self.folder = name, config, folder
        self.process, self.tools = None, []
        self.waiting, self.number, self.lock = {}, 0, threading.Lock()
        self.closed = False

    def start(self):
        env = {k: v for k, v in os.environ.items() if k != KEY_VARIABLE}
        env |= {key: expand(str(value)) for key, value in (self.config.get("env") or {}).items()}
        self.errors = tempfile.TemporaryFile()
        try:
            self.process = subprocess.Popen(
                [expand(part) for part in command_of(self.config)],
                cwd=self.folder,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.errors,
                start_new_session=True,  # Ctrl-C stops the turn, not the server
            )
        except OSError as error:
            raise ServerError(f"it cannot start: {error}")
        threading.Thread(target=self._listen, daemon=True).start()
        hello = {
            "protocolVersion": VERSION,
            "capabilities": {},
            "clientInfo": {"name": "my-harness", "version": "1"},
        }
        self.request("initialize", hello, START_TIME)
        self._send({"method": "notifications/initialized"})
        page = {}
        while True:
            answer = self.request("tools/list", page, START_TIME)
            self.tools += [tool for tool in answer.get("tools") or [] if isinstance(tool, dict)]
            if not answer.get("nextCursor") or len(self.tools) > 1000:
                return
            page = {"cursor": answer["nextCursor"]}

    def request(self, method, params, timeout):
        with self.lock:
            self.number += 1
            number = self.number
            self.waiting[number] = box = queue.SimpleQueue()
        try:
            self._send({"id": number, "method": method, "params": params})
            if self.closed:
                raise ServerError(self._why_stopped())
            answer = box.get(timeout=timeout)
        except queue.Empty:
            self._cancel(number)
            raise ServerError(f"it gave no answer in {timeout} seconds")
        except KeyboardInterrupt:
            self._cancel(number)
            raise
        finally:
            del self.waiting[number]
        if answer is None:
            raise ServerError(self._why_stopped())
        if "error" in answer:
            error = answer["error"]
            raise ServerError(str(error.get("message") if isinstance(error, dict) else error))
        found = answer.get("result")
        return found if isinstance(found, dict) else {}

    def _cancel(self, number):
        try:
            self._send({"method": "notifications/cancelled", "params": {"requestId": number}})
        except ServerError:
            pass

    def _send(self, message):
        data = json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n"
        try:
            with self.lock:
                self.process.stdin.write(data)
                self.process.stdin.flush()
        except (OSError, ValueError):  # the server closed its input
            raise ServerError(self._why_stopped())

    def _listen(self):
        """Read messages until the server stops. This runs in its own thread."""
        try:
            for line in self.process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue  # some servers print other text
                if isinstance(message, dict):
                    self._receive(message)
        except (OSError, ValueError, ServerError):
            pass
        finally:
            self.closed = True
            for box in list(self.waiting.values()):
                box.put(None)

    def _receive(self, message):
        number = message.get("id")
        if "method" not in message:
            if isinstance(number, int) and number in self.waiting:
                self.waiting[number].put(message)
        elif number is not None:  # the server asks us something
            if message["method"] == "ping":
                self._send({"id": number, "result": {}})
            else:
                error = {"code": -32601, "message": "This client does not support that."}
                self._send({"id": number, "error": error})

    def _why_stopped(self):
        self.errors.seek(0, os.SEEK_END)
        self.errors.seek(max(0, self.errors.tell() - 500))
        text = self.errors.read().decode(errors="replace").strip()
        return "it stopped" + (f": {text}" if text else "")

    def call(self, tool, inputs):
        try:
            with Waiting(f"Waiting for {visible(self.name)}"):
                answer = self.request("tools/call", {"name": tool, "arguments": inputs}, CALL_TIME)
        except ServerError as error:
            raise ToolError(f"The MCP server '{self.name}' did not do this call: {error}")
        text = shorten(read_result(answer))
        if answer.get("isError"):
            raise ToolError(text)
        return text

    def stop(self):
        if not self.process or self.process.returncode is not None:
            return
        try:
            self.process.stdin.close()  # this tells the server to stop
        except OSError:
            pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(self.process.pid, signal.SIGKILL)  # also what the server started
        except (OSError, AttributeError):
            self.process.kill()
        self.process.wait()


def read_result(answer):
    parts = []
    for block in answer.get("content") or []:
        if not isinstance(block, dict):
            continue
        inside = block.get("resource") if isinstance(block.get("resource"), dict) else {}
        text = block.get("text", inside.get("text"))
        link = block.get("uri", inside.get("uri"))
        parts.append(str(text or link or f"[{block.get('type')}: this agent cannot show it]"))
    if not parts and answer.get("structuredContent") is not None:
        parts.append(json.dumps(answer["structuredContent"], ensure_ascii=False))
    return "\n".join(parts) or "[No output]"


# The file .mcp.json


def read_config(folder):
    """Return name -> config for each server."""
    try:
        data = json.loads((Path(folder) / FILE).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise HarnessError(f"Cannot read {FILE}: {error}")
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise HarnessError(f'{FILE} needs an object with the name "mcpServers".')
    return servers


def command_of(config):
    return [config["command"], *map(str, config.get("args") or [])]


def problem(config):
    """Return why we cannot start this server, or None."""
    if not isinstance(config, dict):
        return "its entry is not an object"
    if config.get("url") or config.get("type", "stdio") != "stdio":
        return "it runs on another computer (url), and this agent only starts local servers"
    if not isinstance(config.get("command"), str) or not config["command"].strip():
        return "it has no command"
    if not isinstance(config.get("args") or [], list):
        return "its args are not a list"
    if not isinstance(config.get("env") or {}, dict):
        return "its env is not an object"
    return None


def expand(text):
    """Fill in ${NAME} and ${NAME:-default} from the environment."""

    def value(match):
        found = os.environ.get(match[1], match[2])
        if found is None:
            raise ServerError(f"the variable {match[1]} is not set")
        return found

    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", value, text)


def explain(name, config):
    """The exact command, for the user."""
    lines = [f"Start the MCP server '{visible(name)}'. {FILE} asks for this command:\n"]
    lines.append(f"  | {visible(json.dumps(command_of(config), ensure_ascii=False))}")
    if config.get("env"):
        env = json.dumps(config["env"], ensure_ascii=False)
        lines.append(f"\nwith these settings:\n\n  | {visible(env)}")
    return "\n".join(lines)


class Approvals:
    """The servers that the user always allows in this project, with their exact command."""

    def __init__(self, folder):
        self.path = project_folder("mcp", folder) / "allowed.json"
        try:
            self.codes = set(json.loads(self.path.read_text()))
        except (OSError, ValueError, TypeError):
            self.codes = set()

    @staticmethod
    def code(name, config):
        return hashlib.sha256(json.dumps([name, config], sort_keys=True).encode()).hexdigest()

    def add(self, code):
        self.codes.add(code)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.write_text(json.dumps(sorted(self.codes)))


class Servers:
    """All servers of the project."""

    def __init__(self, folder, tell):
        self.folder, self.tell = Path(folder).resolve(), tell
        self.running, self.menu = [], {}

    def start(self, may_start):
        """may_start(name, config) returns True if the user agrees."""
        chosen = []
        for name, config in read_config(self.folder).items():
            if why := problem(config):
                self.tell(f"[MCP server '{visible(name)}' not started: {why}]")
            elif may_start(name, config):
                chosen.append(Server(name, config, self.folder))
        self.running = list(chosen)
        if not chosen:
            return
        self.tell("[MCP servers start. The first time can take a minute]")
        with ThreadPoolExecutor(len(chosen)) as pool:  # all at the same time
            problems = list(pool.map(self._start, chosen))
        for server, why in zip(chosen, problems):
            if why:
                self.tell(f"[MCP server '{visible(server.name)}' not started: {visible(why)}]")
                server.stop()
                self.running.remove(server)
            else:
                count = self._add(server)
                self.tell(f"[MCP server '{visible(server.name)}' started. Tools: {count}]")

    @staticmethod
    def _start(server):
        try:
            server.start()
        except ServerError as error:
            return str(error)

    def _add(self, server):
        count = 0
        for tool in server.tools:
            name = tool_name(server.name, tool.get("name"))
            if len(name) > MAX_NAME or name in self.menu:
                self.tell(f"[MCP tool {visible(name)[:80]} left out: its name is too long or not new]")
                continue
            schema = tool.get("inputSchema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                schema = {"type": "object", "properties": {}}
            manual = {
                "name": name,
                "description": visible(str(tool.get("description") or ""))[:MAX_DESCRIPTION],
                "input_schema": schema,
            }
            self.menu[name] = (manual, caller(server, tool["name"]))
            count += 1
        return count

    def stop(self):
        with ThreadPoolExecutor(max(1, len(self.running))) as pool:
            list(pool.map(Server.stop, self.running))
        self.running = []

    def report(self):
        if not self.menu:
            return f"No MCP tools. To add a server, list it in {FILE}."
        return "MCP tools:\n" + "\n".join(f"  {name}" for name in self.menu)


def caller(server, tool):
    return lambda **inputs: server.call(tool, inputs)


def tool_name(server, tool):
    return f"mcp__{plain(server)}__{plain(tool)}"


def plain(name):
    """The model may use only these characters. Two _ separate the server from the tool."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(name))


def server_rule(name):
    """What --allow needs to allow a whole server."""
    return f"mcp__{plain(name)}"
