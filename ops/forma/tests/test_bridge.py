#!/usr/bin/env python3
"""The forma bridge (ops/forma/bridge.py) as the room speaks to it.

Runs against a fake forma-mcp (fake_forma_mcp.py). With MAG_FORMA_TEST_MCP
set to a real forma-mcp (ops/forma/bootstrap.sh builds it) the cube is also
modelled and exported for real and its STL checked.
"""
import base64
import hashlib
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent / "bridge.py"
FAKE = HERE / "fake_forma_mcp.py"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeAudit:
    """The audit gateway's POST /audit/v1/event: records what it is given."""

    def __init__(self):
        self.events = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                fake.events.append((self.path, json.loads(body)))
                out = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/audit/v1/event" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, pred, what):
        for _ in range(100):
            if pred():
                return
            time.sleep(0.05)
        raise AssertionError("no audit event: " + what + " " + json.dumps(self.events))

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Bridge:
    def __init__(self, mcp, timeout_s=5, **more):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "sessions"
        self.calls = Path(self.tmp.name) / "calls.jsonl"
        self.port = free_port()
        env = dict(os.environ, MAG_FORMA_MCP=str(mcp), MAG_FORMA_ROOT=str(self.root), MAG_FORMA_PORT=str(self.port),
                   MAG_FORMA_TIMEOUT_S=str(timeout_s), MAG_FORMA_MAX_SESSIONS="2", **more)
        self.proc = subprocess.Popen([sys.executable, "-I", str(BRIDGE)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                if self.get("/api/forma/health")[0] in (200, 503):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("bridge did not start")

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        h.update(headers or {})
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (json.loads(data) if data else None), dict(r.getheaders())

    def get(self, path):
        return self.request("GET", path)

    def rpc(self, method, params=None, session=None, rid=1, headers=None):
        h = dict(headers or {})
        if session:
            h["Mcp-Session-Id"] = session
        return self.request("POST", "/mcp", {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}, h)

    def open(self):
        status, body, headers = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                        "clientInfo": {"name": "mag-room", "version": "1"}})
        assert status == 200, (status, body)
        return headers["Mcp-Session-Id"], body["result"]

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc.stdout.close()
        self.tmp.cleanup()


def text(body):
    return "\n".join(p.get("text", "") for p in body["result"]["content"])


def resources(body):
    return [p["resource"] for p in body["result"]["content"] if p.get("type") == "resource"]


class BridgeContract(unittest.TestCase):
    def setUp(self):
        self.b = Bridge(FAKE)

    def tearDown(self):
        self.b.close()

    def test_health_reports_forma(self):
        status, body, _ = self.b.get("/api/forma/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["version"], "0.0.0-fake")
        self.assertIn("export", body["tools"])

    def test_health_fails_without_forma(self):
        self.b.close()
        self.b = Bridge(Path(self.b.tmp.name) / "missing-forma-mcp")
        status, body, _ = self.b.get("/api/forma/health")
        self.assertEqual(status, 503)
        self.assertFalse(body["ok"])

    def test_initialize_list_and_read_only_marks(self):
        sid, result = self.b.open()
        self.assertRegex(sid, r"^[0-9a-f]{32}$")
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertIn("file names", result["instructions"])
        status, _, _ = self.b.request("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"Mcp-Session-Id": sid})
        self.assertEqual(status, 202)
        status, body, _ = self.b.rpc("tools/list", session=sid, rid=2)
        self.assertEqual(status, 200)
        marks = {t["name"]: t["annotations"]["readOnlyHint"] for t in body["result"]["tools"]}
        self.assertEqual(marks, {"eval": False, "inspect": True, "tx": False, "export": False})

    def test_export_lands_in_the_session_folder(self):
        sid, _ = self.b.open()
        status, body, _ = self.b.rpc("tools/call", {"name": "eval", "arguments": {"code": "cube = box(20,20,20)", "out": ["cube.stl"]}}, sid, 3)
        self.assertEqual(status, 200)
        self.assertFalse(body["result"]["isError"])
        stl = self.b.root / sid / "cube.stl"
        self.assertEqual(stl.stat().st_size, 84 + 50 * 12)
        # The export goes back to the room as a file (an embedded resource) for the chat.
        [res] = resources(body)
        self.assertEqual((res["uri"], res["mimeType"]), ("forma://%s/cube.stl" % sid[:8], "model/stl"))
        self.assertEqual(base64.b64decode(res["blob"]), stl.read_bytes())
        self.assertIn("OK exported 'cube.stl'", text(body))  # no server folder in what the bot reads
        call = json.loads(self.b.calls.read_text().splitlines()[-1])
        self.assertEqual(call["params"]["arguments"]["out"], [str(stl)])
        self.assertEqual(call["cwd"], str(self.b.root / sid))
        status, body, _ = self.b.rpc("tools/call", {"name": "export", "arguments": {"path": "teil.glb"}}, sid, 4)
        self.assertEqual(json.loads(self.b.calls.read_text().splitlines()[-1])["params"]["arguments"]["path"], str(self.b.root / sid / "teil.glb"))

    def test_german_file_names_are_spelled_out(self):
        sid, _ = self.b.open()
        status, body, _ = self.b.rpc("tools/call", {"name": "eval", "arguments": {"code": "x", "out": ["Abstandshülse groß.stl"]}}, sid, 3)
        self.assertFalse(body["result"]["isError"], body)
        self.assertTrue((self.b.root / sid / "Abstandshuelse_gross.stl").is_file())
        self.assertEqual([r["uri"].rsplit("/", 1)[1] for r in resources(body)], ["Abstandshuelse_gross.stl"])

    def test_large_exports_stay_on_the_server(self):
        self.b.close()
        self.b = Bridge(FAKE, MAG_FORMA_MAX_FILE="1000")
        sid, _ = self.b.open()
        status, body, _ = self.b.rpc("tools/call", {"name": "eval", "arguments": {"code": "x", "out": ["a.stl", "b.stl"]}}, sid, 3)
        self.assertEqual([r["uri"].rsplit("/", 1)[1] for r in resources(body)], ["a.stl"])
        self.assertIn("b.stl (684 Bytes) ist zu groß", text(body))

    def test_every_call_goes_to_the_audit_log(self):
        audit = FakeAudit()
        self.addCleanup(audit.close)
        self.b.close()
        self.b = Bridge(FAKE, MAG_FORMA_AUDIT_URL=audit.url)
        status, _, headers = self.b.rpc("initialize", {"protocolVersion": "2025-06-18"}, headers={"X-Mag-Bot": "noah"})
        sid = headers["Mcp-Session-Id"]
        self.b.rpc("tools/call", {"name": "eval", "arguments": {"code": "c = box(1,1,1)", "out": ["c.stl"]}}, sid, 2)
        self.b.rpc("tools/call", {"name": "export", "arguments": {"path": "../x.stl"}}, sid, 3)
        self.b.request("DELETE", "/mcp", None, {"Mcp-Session-Id": sid})
        audit.wait(lambda: len(audit.events) >= 4, "open, two calls, end")
        paths = {p for p, _ in audit.events}
        events = [e for _, e in audit.events]
        self.assertEqual(paths, {"/audit/v1/event"})
        self.assertEqual([(e["source"], e["kind"], e["bot"], e["session"]) for e in events],
                         [("forma", k, "noah", sid) for k in ("session_open", "tool_call", "tool_call", "session_end")])
        ok, refused = events[1], events[2]
        data = (self.b.root / sid / "c.stl").read_bytes()
        self.assertEqual((ok["tool"], ok["outcome"], json.loads(ok["arguments"])["code"]), ("eval", "ok", "c = box(1,1,1)"))
        self.assertEqual(ok["files"], [{"name": "c.stl", "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}])
        self.assertIsInstance(ok["ms"], int)
        self.assertEqual((refused["tool"], refused["outcome"]), ("export", "refused"))
        self.assertIn("nur ein Dateiname", refused["error"])

    def test_a_bot_name_that_is_not_one_is_ignored(self):
        audit = FakeAudit()
        self.addCleanup(audit.close)
        self.b.close()
        self.b = Bridge(FAKE, MAG_FORMA_AUDIT_URL=audit.url)
        self.b.rpc("initialize", {}, headers={"X-Mag-Bot": "x\" or 1"})
        audit.wait(lambda: audit.events, "session_open")
        self.assertEqual(audit.events[0][1]["bot"], "")

    def test_paths_outside_the_folder_and_blend_are_refused(self):
        sid, _ = self.b.open()
        for bad in ("/etc/x.stl", "../x.stl", "a/b.stl", "x.blend", ".hidden.stl", "x.sh", ""):
            for tool, args in (("eval", {"code": "x", "out": [bad]}), ("export", {"path": bad}), ("export", {"paths": ["ok.stl", bad]})):
                status, body, _ = self.b.rpc("tools/call", {"name": tool, "arguments": args}, sid, 5)
                self.assertEqual(status, 200)
                self.assertTrue(body["result"]["isError"], (tool, bad))
        self.assertFalse(self.b.calls.exists(), "forma must not have been called")

    def test_sessions_are_separate(self):
        a, _ = self.b.open()
        b, _ = self.b.open()
        self.assertNotEqual(a, b)
        self.b.rpc("tools/call", {"name": "eval", "arguments": {"code": "x", "out": "a.stl"}}, a, 6)
        self.assertTrue((self.b.root / a / "a.stl").is_file())
        self.assertFalse((self.b.root / b / "a.stl").exists())

    def test_unknown_missing_and_ended_sessions(self):
        status, _, _ = self.b.rpc("tools/list", session="0" * 32)
        self.assertEqual(status, 404)  # the room opens a new session on 404
        status, _, _ = self.b.rpc("tools/list")
        self.assertEqual(status, 400)
        sid, _ = self.b.open()
        status, _, _ = self.b.request("DELETE", "/mcp", None, {"Mcp-Session-Id": sid})
        self.assertEqual(status, 204)
        status, _, _ = self.b.rpc("tools/list", session=sid)
        self.assertEqual(status, 404)
        self.assertTrue((self.b.root / sid).is_dir(), "files of an ended session stay")

    def test_only_this_machine(self):
        status, _, _ = self.b.rpc("initialize", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.b.rpc("initialize", headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)

    def test_session_limit_ends_the_oldest_idle_one(self):
        a, _ = self.b.open()
        self.b.open()
        self.b.open()
        status, _, _ = self.b.rpc("tools/list", session=a)
        self.assertEqual(status, 404)

    def test_a_hanging_call_is_ended(self):
        sid, _ = self.b.open()
        t0 = time.monotonic()
        status, body, _ = self.b.rpc("tools/call", {"name": "eval", "arguments": {"code": "sleep"}}, sid, 7)
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual(status, 200)
        self.assertIn("nicht geantwortet", body["error"]["message"])
        status, _, _ = self.b.rpc("tools/list", session=sid)
        self.assertEqual(status, 404)


@unittest.skipUnless(os.environ.get("MAG_FORMA_TEST_MCP"), "MAG_FORMA_TEST_MCP (a real forma-mcp) not set")
class RealForma(unittest.TestCase):
    def test_cube_as_stl(self):
        b = Bridge(os.environ["MAG_FORMA_TEST_MCP"], timeout_s=60)
        try:
            status, body, _ = b.get("/api/forma/health")
            self.assertTrue(body["ok"], body)
            sid, _ = b.open()
            code = 'units("mm")\ncube = box(20, 20, 20)'
            status, body, _ = b.rpc("tools/call", {"name": "eval", "arguments": {"code": code, "out": ["cube.stl"]}}, sid, 2)
            self.assertFalse(body["result"]["isError"], body)
            self.assertIn("V=8 F=6", text(body))
            data = (b.root / sid / "cube.stl").read_bytes()
            triangles = struct.unpack("<I", data[80:84])[0]
            self.assertEqual(triangles, 12)
            self.assertEqual(len(data), 84 + 50 * triangles)
            normals_and_points = [struct.unpack("<12f", data[84 + 50 * i:84 + 50 * i + 48]) for i in range(triangles)]
            coords = [c for t in normals_and_points for c in t[3:]]
            self.assertAlmostEqual(min(coords), -10.0, places=3)
            self.assertAlmostEqual(max(coords), 10.0, places=3)
        finally:
            b.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
