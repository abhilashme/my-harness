"""A small MCP server for the tests. The first argument chooses how it behaves."""

import json
import os
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "good"
if mode == "dies":
    sys.exit("no database")
print("this line is not JSON", flush=True)


def send(message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def tool(name, **more):
    schema = {"type": "object", "properties": {"text": {"type": ["string", "null"]}}}
    return {"name": name, "description": f"Does {name}", "inputSchema": schema, **more}


for line in sys.stdin:
    message = json.loads(line)
    number, method = message.get("id"), message["method"] if "method" in message else ""
    if method == "initialize":
        send({"id": 77, "method": "ping"})
        send({"id": 78, "method": "roots/list"})
        info = {"name": "test", "version": "1"}
        send({"id": number, "result": {"protocolVersion": "2025-06-18", "serverInfo": info}})
    elif method == "tools/list" and not message["params"]:
        first = [tool("echo"), tool("a.b"), tool("a b"), tool("x" * 200), tool("env")]
        send({"id": number, "result": {"tools": first, "nextCursor": "2"}})
    elif method == "tools/list":
        rest = [tool("fail"), tool("crash"), tool("slow"), tool("picture", inputSchema=None)]
        send({"id": number, "result": {"tools": rest}})
    elif method == "tools/call":
        name, inputs = message["params"]["name"], message["params"]["arguments"]
        if name == "crash":
            sys.exit("it broke")
        if name == "slow":
            time.sleep(30)
        if name == "a.b":
            send({"id": number, "error": {"code": 1, "message": "bad input"}})
            continue
        block = {"type": "text", "text": json.dumps(inputs)}
        if name == "env":
            block["text"] = json.dumps(dict(os.environ))
        if name == "picture":
            block = {"type": "image", "data": "xxxx"}
        send({"id": number, "result": {"content": [block], "isError": name == "fail"}})
