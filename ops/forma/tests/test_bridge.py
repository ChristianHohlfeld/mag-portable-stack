#!/usr/bin/env python3
"""The forma bridge (ops/forma/bridge.py) as the room speaks to it.

Runs against a fake forma-mcp (fake_forma_mcp.py). With MAG_FORMA_TEST_MCP
set to a real forma-mcp (ops/forma/bootstrap.sh builds it) the cube is also
modelled and exported for real and its STL checked.
"""
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent / "bridge.py"
FAKE = HERE / "fake_forma_mcp.py"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Bridge:
    def __init__(self, mcp, timeout_s=5):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "sessions"
        self.calls = Path(self.tmp.name) / "calls.jsonl"
        self.port = free_port()
        env = dict(os.environ, MAG_FORMA_MCP=str(mcp), MAG_FORMA_ROOT=str(self.root), MAG_FORMA_PORT=str(self.port),
                   MAG_FORMA_TIMEOUT_S=str(timeout_s), MAG_FORMA_MAX_SESSIONS="2")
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
        self.assertIn("cube.stl (684 Bytes)", text(body))
        call = json.loads(self.b.calls.read_text().splitlines()[-1])
        self.assertEqual(call["params"]["arguments"]["out"], [str(stl)])
        self.assertEqual(call["cwd"], str(self.b.root / sid))
        status, body, _ = self.b.rpc("tools/call", {"name": "export", "arguments": {"path": "teil.glb"}}, sid, 4)
        self.assertEqual(json.loads(self.b.calls.read_text().splitlines()[-1])["params"]["arguments"]["path"], str(self.b.root / sid / "teil.glb"))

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
