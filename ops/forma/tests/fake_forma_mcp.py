#!/usr/bin/env python3
"""A stand-in for forma-mcp (stdio JSON-RPC) for the bridge's tests.

eval writes a 12-triangle binary STL to every path in `out`; code "sleep"
never answers; every call is appended to calls.jsonl two folders up (the test's
temporary folder: the bridge gives forma no environment of its own).
"""
import json
import os
import struct
import sys
import time

TOOLS = [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": {}}}
         for n in ("eval", "inspect", "tx", "export")]


def stl(path):
    with open(path, "wb") as f:
        f.write(b"fake forma binary STL".ljust(80, b"\0") + struct.pack("<I", 12) + b"\0" * 50 * 12)


for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, params = msg.get("method"), msg.get("params") or {}
    if method == "tools/call":
        with open(os.path.join(os.getcwd(), "..", "..", "calls.jsonl"), "a") as log:
            log.write(json.dumps({"cwd": os.getcwd(), "params": params}) + "\n")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "forma-mcp", "version": "0.0.0-fake"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        args = params.get("arguments") or {}
        if args.get("code") == "sleep":
            time.sleep(3600)
        out = args.get("out") or []
        for p in out if isinstance(out, list) else [out]:
            stl(p)
        result = {"content": [{"type": "text", "text": "OK " + json.dumps(args)}] +
                  [{"type": "text", "text": f"OK exported '{p}'"} for p in (out if isinstance(out, list) else [out])], "isError": False}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "nope"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
