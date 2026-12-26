#!/usr/bin/env python3
"""Stands in for llama-server in the tests: the same command line, the few
routes bench.py uses, a cache per slot. Its speeds are made up.
FAKE_ARGV=<file>   write the command line there and end
FAKE_BLIND=1       --list-devices shows nothing, as the real one does for a card it cannot use
FAKE_LAYERS=a/b    what the log says about offloaded layers"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

argv = sys.argv[1:]
cards = [f"ROCm{i}" for i, _ in enumerate(filter(None, os.environ.get("ROCR_VISIBLE_DEVICES", "").split(",")))]
cards = cards or [f"CUDA{i}" for i, _ in enumerate(filter(None, os.environ.get("CUDA_VISIBLE_DEVICES", "").split(",")))]
if "--list-devices" in argv:
    print("Available devices:")
    print("\n".join(f"  {c}: made up (1 MiB, 1 MiB free)" for c in cards) if not os.environ.get("FAKE_BLIND") else "  (none)")
    sys.exit(0)
if os.environ.get("FAKE_ARGV"):
    keep = {k: os.environ[k] for k in ("ROCR_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER", "HIP_VISIBLE_DEVICES") if k in os.environ}
    with open(os.environ["FAKE_ARGV"], "w") as f:
        json.dump({"argv": argv, "env": keep, "bin": sys.argv[0]}, f)
    sys.exit(0)


def option(name, default=0):
    return int(argv[argv.index(name) + 1]) if name in argv else default


slots, pool = option("--parallel", 1), option("--ctx-size")
size = option("--kv-unified-per-slot", pool)
cache, busy = {i: [] for i in range(slots)}, {i: False for i in range(slots)}
print(f"load_tensors: offloaded {os.environ.get('FAKE_LAYERS', '54/54' if cards else '0/54')} layers to GPU", flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send(200, [{"id": i, "n_ctx": size, "is_processing": busy[i]} for i in range(slots)] if self.path == "/slots" else {"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            return self.send(200, {"tokens": [hash(w) % 50000 for w in body["content"].split(" ")]})
        slot, prompt, n = body["id_slot"], body["prompt"], body["n_predict"]
        if len(prompt) + 1 > size:
            return self.send(400, {"error": "the request exceeds the available context size"})
        same = 0
        while same < min(len(prompt), len(cache[slot])) and prompt[same] == cache[slot][same]:
            same += 1
        busy[slot] = True
        try:
            if body.get("stream"):
                self.send_response(200)
                self.end_headers()
                for i in range(n):
                    self.wfile.write(b'data: {"content": "x"}\n\n')
                    self.wfile.flush()
                    time.sleep(0.01)
                return
            time.sleep(0.05)
            cache[slot] = prompt + [1] * n
            self.send(200, {"content": " KRANICH-7391", "truncated": False, "timings": {
                "prompt_n": len(prompt) - same, "cache_n": same, "prompt_ms": 10.0, "prompt_per_second": 100.0, "predicted_n": n,
                "predicted_per_second": 99.0, "draft_n": 0, "draft_n_accepted": 0}})
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            busy[slot] = False


server = ThreadingHTTPServer(("127.0.0.1", option("--port")), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
try:
    while True:
        time.sleep(3600)
except KeyboardInterrupt:
    pass
