#!/usr/bin/env python3
"""MAG forma bridge: forma's MCP server for the room's plugins, over HTTP.

forma-mcp (ops/forma/bootstrap.sh builds it from the pinned source) speaks
MCP over stdio only; the room connects plugins over Streamable HTTP only
(mag-room/native/mcp.hpp). This bridge is that HTTP endpoint, on 127.0.0.1
only: POST /mcp is JSON-RPC 2.0, one forma-mcp process per MCP session (the
room keeps one session per plugin and bot, so every bot has its own scene).

forma runs as a program of its own (GPL-3.0-or-later), never linked into a
MAG binary. A file a tool exports is only ever a plain file name and lands in
the session's folder (MAG_FORMA_ROOT/<session>/), nowhere else; the Blender
bridge of forma (.blend, it starts a program) is not offered. Each call is
logged as one line to the journal (journalctl -u mag-forma) and in full by
forma-mcp itself into the session's calls.jsonl.

  GET  /api/forma/health   {"ok": true, ...} when forma-mcp answers
  POST /mcp                JSON-RPC (initialize, tools/list, tools/call, ping)
  DELETE /mcp              ends the session (Mcp-Session-Id)
"""
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MCP = os.environ.get("MAG_FORMA_MCP", "/opt/mag-forma/current/bin/forma-mcp")
ROOT = Path(os.environ.get("MAG_FORMA_ROOT", "/var/lib/mag-forma/sessions"))
PORT = int(os.environ.get("MAG_FORMA_PORT", "8797"))
TIMEOUT_S = max(5, int(os.environ.get("MAG_FORMA_TIMEOUT_S", "110")))  # below the room's 120 s
IDLE_S = max(60, int(os.environ.get("MAG_FORMA_IDLE_S", "1800")))
MAX_SESSIONS = max(1, int(os.environ.get("MAG_FORMA_MAX_SESSIONS", "8")))
MAX_BODY = 4 << 20
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
EXPORTS = (".glb", ".gltf", ".step", ".stp", ".3mf", ".stl", ".obj", ".svg", ".png")
READ_ONLY = {"inspect"}
INSTRUCTIONS = (
    "forma: B-rep CAD modelling (Forma-Pipe). Each session has its own scene. "
    "Export paths (eval out[], export path/paths) are plain file names such as "
    "'teil.stl'; they are saved in this session's folder on the server. "
    "Formats: " + " ".join(EXPORTS) + ".")


def log(*parts):
    print("forma:", *parts, flush=True)


class Refused(Exception):
    pass


class UnknownSession(Exception):
    pass


class Session:
    """One forma-mcp process and its folder."""

    def __init__(self):
        self.id = uuid.uuid4().hex
        self.dir = ROOT / self.id
        self.dir.mkdir(parents=True, mode=0o700)
        self.lock = threading.Lock()
        self.used = time.monotonic()
        self.lines = queue.Queue()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.dir), "LANG": "C.UTF-8",
               "FORMA_MCP_LOG": str(self.dir / "calls.jsonl")}
        self.err = open(self.dir / "stderr.log", "ab")
        self.proc = subprocess.Popen([MCP], cwd=self.dir, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=self.err, close_fds=True)
        threading.Thread(target=self._read, daemon=True).start()
        self.next_id = 0

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def alive(self):
        return self.proc.poll() is None

    def call(self, method, params, timeout=TIMEOUT_S):
        """One request to forma-mcp; its result, or Refused."""
        self.next_id += 1
        rid = self.next_id
        msg = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, ensure_ascii=False)
        try:
            self.proc.stdin.write(msg.encode() + b"\n")
            self.proc.stdin.flush()
        except OSError:
            raise Refused("forma-mcp läuft nicht mehr")
        until = time.monotonic() + timeout
        while True:
            left = until - time.monotonic()
            if left <= 0:
                self.close()
                raise Refused(f"forma-mcp hat in {timeout} s nicht geantwortet; die Sitzung ist beendet")
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                raise Refused("forma-mcp hat sich beendet")
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            if isinstance(answer, dict) and answer.get("id") == rid:
                if "error" in answer:
                    raise Refused(str((answer["error"] or {}).get("message") or "Fehler"))
                return answer.get("result") or {}

    def close(self):
        if self.alive():
            self.proc.kill()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        self.err.close()


sessions = {}
sessions_lock = threading.Lock()


def reap(now=None):
    """Ends sessions idle for IDLE_S; their files stay."""
    now = now or time.monotonic()
    with sessions_lock:
        old = [s for s in sessions.values() if (now - s.used > IDLE_S or not s.alive()) and not s.lock.locked()]
        for s in old:
            sessions.pop(s.id, None)
    for s in old:
        s.close()
        log(s.id[:8], "session ended (idle)")


def open_session():
    reap()
    with sessions_lock:
        if len(sessions) >= MAX_SESSIONS:
            idle = [s for s in sessions.values() if not s.lock.locked()]
            if not idle:
                raise Refused("zu viele forma-Sitzungen gleichzeitig")
            oldest = min(idle, key=lambda s: s.used)
            sessions.pop(oldest.id)
            oldest.close()
            log(oldest.id[:8], "session ended (room for a new one)")
        s = Session()
        sessions[s.id] = s
    return s


def export_name(value):
    """A plain file name for the session's folder, or Refused."""
    if not isinstance(value, str) or not FILE_NAME.fullmatch(value.strip()):
        raise Refused(f"Exportpfad {value!r}: nur ein Dateiname wie 'teil.stl' (ohne Ordner)")
    name = value.strip()
    if not name.lower().endswith(EXPORTS):
        raise Refused(f"Exportpfad {name!r}: Formate " + " ".join(EXPORTS))
    return name


def confine(tool, args, folder):
    """The tool's arguments with every export path inside the session's folder."""
    args = dict(args) if isinstance(args, dict) else {}
    names = []
    keys = ("out",) if tool == "eval" else ("path", "paths") if tool == "export" else ()
    for key in keys:
        if key not in args or args[key] is None:
            continue
        value = args[key]
        many = isinstance(value, list)
        items = value if many else [value]
        if many and len(items) > 16:
            raise Refused("höchstens 16 Exporte auf einmal")
        clean = [export_name(v) for v in items]
        names += clean
        paths = [str(folder / n) for n in clean]
        args[key] = paths if many else paths[0]
    return args, names


def tools_for_room(result):
    tools = []
    for t in result.get("tools") or []:
        if not isinstance(t, dict):
            continue
        t = dict(t)
        notes = dict(t.get("annotations") or {})
        notes["readOnlyHint"] = t.get("name") in READ_ONLY
        t["annotations"] = notes
        if t.get("name") in ("eval", "export"):
            t["description"] = (t.get("description") or "") + "\nExport paths: plain file names (e.g. 'teil.stl'), saved in this session's folder; no .blend."
        tools.append(t)
    return {"tools": tools}


def handle(msg, session_id):
    """One JSON-RPC message; (answer or None, session id to send back)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}, None
    method, rid, params = msg["method"], msg.get("id"), msg.get("params") or {}
    if "id" not in msg:
        return None, None  # a notification
    def ok(result):
        return {"jsonrpc": "2.0", "id": rid, "result": result}
    def fail(code, text):
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": text}}
    if method == "initialize":
        s = open_session()
        try:
            with s.lock:
                info = s.call("initialize", params, timeout=20)
        except Refused:
            with sessions_lock:
                sessions.pop(s.id, None)
            s.close()
            raise
        asked = params.get("protocolVersion") if isinstance(params, dict) else None
        log(s.id[:8], "session opened")
        return ok({"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                   "capabilities": {"tools": {}},
                   "serverInfo": info.get("serverInfo") or {"name": "forma-mcp"},
                   "instructions": INSTRUCTIONS}), s.id
    if method == "ping":
        return ok({}), None
    with sessions_lock:
        s = sessions.get(session_id or "")
    if s is None or not s.alive():
        raise UnknownSession
    with s.lock:
        s.used = time.monotonic()
        if method == "tools/list":
            return ok(tools_for_room(s.call("tools/list", params))), None
        if method != "tools/call":
            return fail(-32601, f"method not found: {method}"), None
        tool = str(params.get("name") or "")
        t0 = time.monotonic()
        try:
            args, names = confine(tool, params.get("arguments"), s.dir)
        except Refused as e:
            log(s.id[:8], "call", tool, "refused:", e)
            return ok({"content": [{"type": "text", "text": f"ERR: {e}"}], "isError": True}), None
        result = s.call("tools/call", {"name": tool, "arguments": args})
        done = []
        for n in names:
            f = s.dir / n
            if f.is_file():
                done.append(f"{n} ({f.stat().st_size} Bytes)")
        if done:
            content = list(result.get("content") or [])
            content.append({"type": "text", "text": f"Gespeichert in {s.dir}: " + ", ".join(done)})
            result = dict(result, content=content)
        ms = int((time.monotonic() - t0) * 1000)
        log(s.id[:8], "call", tool, "error" if result.get("isError") else "ok", f"{ms} ms", *(["files:", ", ".join(done)] if done else []))
        s.used = time.monotonic()
        return ok(result), None


health_cache = {"at": 0.0, "value": None}


def health():
    now = time.monotonic()
    if health_cache["value"] is not None and now - health_cache["at"] < 30:
        return health_cache["value"]
    value = {"ok": False, "mcp": MCP, "sessions": len(sessions)}
    try:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        out = subprocess.run([MCP], input=(json.dumps(init) + "\n" + json.dumps(listing) + "\n").encode(),
                             capture_output=True, timeout=10, env={"PATH": "/usr/bin:/bin"}, cwd="/").stdout
        answers = [json.loads(line) for line in out.splitlines() if line.strip()]
        info = answers[0]["result"]["serverInfo"]
        tools = [t["name"] for t in answers[1]["result"]["tools"]]
        value.update(ok="eval" in tools and "export" in tools, version=info.get("version"), tools=tools)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError) as e:
        value["error"] = str(e)[:200]
    health_cache.update(at=now, value=value)
    return value


class API(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send(self, status, value=None, headers=()):
        body = b"" if value is None else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        if value is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        """Only this machine, and no page in a browser (DNS rebinding, Origin)."""
        host = (self.headers.get("Host") or "").lower()
        origin = self.headers.get("Origin")
        if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost", "[::1]") or origin not in (None, "", "null"):
            self.send(403, {"error": "nur von diesem Rechner"})
            return False
        return True

    def do_GET(self):
        if self.path == "/api/forma/health":
            value = health()
            return self.send(200 if value["ok"] else 503, value)
        if self.path == "/mcp":
            return self.send(405, None, [("Allow", "POST, DELETE")])  # no server-sent stream
        return self.send(404, {"error": "nicht gefunden"})

    def do_DELETE(self):
        if self.path != "/mcp" or not self.local():
            return None if self.path == "/mcp" else self.send(404, {"error": "nicht gefunden"})
        with sessions_lock:
            s = sessions.pop(self.headers.get("Mcp-Session-Id") or "", None)
        if s is None:
            return self.send(404, {"error": "Sitzung unbekannt"})
        with s.lock:
            s.close()
        log(s.id[:8], "session ended (client)")
        return self.send(204)

    def do_POST(self):
        if self.path != "/mcp":
            return self.send(404, {"error": "nicht gefunden"})
        if not self.local():
            return None
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self.send(413, {"error": "Anfrage zu groß oder leer"})
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            return self.send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
        batch = isinstance(body, list)
        answers, new_session = [], None
        sid = self.headers.get("Mcp-Session-Id")
        try:
            for msg in body if batch else [body]:
                try:
                    answer, opened = handle(msg, sid)
                except Refused as e:
                    rid = msg.get("id") if isinstance(msg, dict) else None
                    log((sid or "-")[:8], "error:", e)
                    answer, opened = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": str(e)}}, None
                new_session = opened or new_session
                if answer is not None:
                    answers.append(answer)
        except UnknownSession:
            return self.send(404 if sid else 400, {"jsonrpc": "2.0", "id": None,
                                                   "error": {"code": -32001, "message": "Sitzung unbekannt" if sid else "Mcp-Session-Id fehlt"}})
        headers = [("Mcp-Session-Id", new_session)] if new_session else []
        if not answers:
            return self.send(202, None, headers)
        return self.send(200, answers if batch else answers[0], headers)


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    def reaper():
        while True:
            time.sleep(60)
            reap()
    threading.Thread(target=reaper, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), API)
    server.daemon_threads = True
    h = health()
    log(f"listening on 127.0.0.1:{PORT}, forma-mcp {h.get('version') or '?'}", "" if h["ok"] else f"(not ready: {h.get('error', '')})")
    try:
        server.serve_forever()
    finally:
        with sessions_lock:
            for s in sessions.values():
                s.close()


if __name__ == "__main__":
    sys.exit(main())
