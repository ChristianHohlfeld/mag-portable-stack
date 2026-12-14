import contextlib
import fcntl
import importlib.util
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("bench", Path(__file__).resolve().parents[1] / "bench-qwen.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


class Benchmark(unittest.TestCase):
    def test_occupied(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bus in ("05", "08"):
                node = Path(tmp) / f"0000:{bus}:00.0"
                node.mkdir()
                (node/"vendor").write_text("0x1002")
                (node/"numa_node").write_text("0")
                (node/"mem_info_vram_used").write_text("0")
            bench.idle_pair(Path(tmp))
            (node/"mem_info_vram_used").write_text(str(2**31))
            with self.assertRaises(SystemExit) as result:
                bench.idle_pair(Path(tmp))
            self.assertEqual(result.exception.code, 75)

    def test_priority(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as gpu:
            bench.LEASE = Path(tmp) / "lease"
            with open(Path(tmp)/"priority", "w+") as priority, open(priority.name) as other:
                bench.LEASE.touch()
                with self.assertRaises(SystemExit) as result:
                    bench.check(priority)
                self.assertEqual(result.exception.code, 75)
                bench.LEASE.unlink()
                timer = threading.Timer(.3, fcntl.flock, (other, fcntl.LOCK_EX))
                timer.start()
                with self.assertRaises(SystemExit) as result:
                    bench.guarded(["sleep", "5"], gpu, priority)
                timer.join()
                self.assertEqual(result.exception.code, 75)

    def test_compare(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as gpu:
            fake = Path(tmp) / "server"
            fake.write_text("""#!/usr/bin/env python3
import http.server, json, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def reply(self, body):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())
    def do_GET(self): self.reply({"status":"ok"})
    def do_POST(self):
        q=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        n=2 if q["cache_prompt"] else len(q["prompt"])
        self.reply({"timings":dict(prompt_n=n, predicted_n=32,
                                   prompt_per_second=100, predicted_per_second=20)})
http.server.HTTPServer(("127.0.0.1",int(sys.argv[sys.argv.index("--port")+1])),Handler).serve_forever()
""")
            fake.chmod(0o700)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                bench.compare([fake, fake], "mock", gpu.fileno())
            self.assertIn("Prefill 12288: +0.0 %", out.getvalue())
            self.assertEqual(out.getvalue().count("erneut gelesen 2 Tokens"), 6)

    def test_truncated(self):
        with patch.object(bench, "request", return_value={"timings": {}, "truncated": True}):
            with self.assertRaises(RuntimeError):
                bench.measure(1, 512)


if __name__ == "__main__":
    unittest.main()
