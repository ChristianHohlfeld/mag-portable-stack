#!/usr/bin/env python3
"""No GPU, network, or real model required for manifest/profile regression tests."""
import contextlib
import hashlib
import io
import importlib.util
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "maya", Path(__file__).resolve().parents[1] / "maya-glm53.py")
maya = importlib.util.module_from_spec(spec)
spec.loader.exec_module(maya)
BDFS = ["0000:01:00.0", "0000:02:00.0", "0000:03:00.0"]


class MayaTest(unittest.TestCase):
    def test_profiles(self):
        profiles = maya.profiles(BDFS)
        self.assertEqual(len(profiles), 414)
        p = profiles["g7-i-128-m"]
        self.assertEqual(p["devices"], BDFS)
        self.assertEqual(p["ctx"], 131072)
        self.assertEqual(p["room_ctx"], 122880)
        self.assertTrue(p["mtp"])
        self.assertEqual(p["cpu_lane"], "auto")
        self.assertEqual(profiles["g7-i-512-m-c28"]["cpu_lane"], 28)
        self.assertNotIn("g3-i-512-m", profiles)
        self.assertNotIn("g7-l-512-m-c28", profiles)
        self.assertEqual(profiles["g5-l-32-n"]["devices"], [BDFS[0], BDFS[2]])
        self.assertNotIn("g1-i-256-m", profiles)
        self.assertTrue(all(len(k) <= 24 for k in profiles))

    def test_cpu_list(self):
        self.assertEqual(maya.cpu_set("0-2,4,8-9"), {0, 1, 2, 4, 8, 9})
        with self.assertRaises(ValueError):
            maya.cpu_set("4-1")
        with self.assertRaises(ValueError):
            maya.cpu_set("0; id")

    def test_clean_environment(self):
        with patch.dict("os.environ", {"MAYA_GLM_DISK_SKIP_FROM": "1",
                       "HIP_VISIBLE_DEVICES": "0", "HSA_OVERRIDE_GFX_VERSION": "9.0.0",
                       "KEEP_ME": "yes"}):
            env = maya.clean_env()
            self.assertNotIn("MAYA_GLM_DISK_SKIP_FROM", env)
            self.assertNotIn("HIP_VISIBLE_DEVICES", env)
            self.assertNotIn("HSA_OVERRIDE_GFX_VERSION", env)
            self.assertEqual(env["KEEP_ME"], "yes")

    def test_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            names = ["first.gguf", "second.gguf"]
            blobs = [b"GGUF" + b"a"*64, b"GGUF" + b"b"*64]
            sizes = list(map(len, blobs))
            hashes = [hashlib.sha256(b).hexdigest() for b in blobs]
            with patch.multiple(maya, NAMES=names, SIZES=sizes, HASHES=hashes):
                for name, blob in zip(names, blobs):
                    (root / name).write_bytes(blob)
                pack = root / "mag-maya-pack"
                (pack / "tokenizer").mkdir(parents=True)
                (pack / "index.txt").write_text("# glm-dsa: trunk 78\n")
                for name in ("native_experts.txt", "dense.bin", "tokenizer/vocab.json",
                             "tokenizer/chat_template.jinja"):
                    (pack / name).write_text("fixture")
                entries = {name: maya.verified_file(root / name, digest, size)
                           for name, digest, size in zip(names, hashes, sizes)}
                for p in maya.pack_paths(pack):
                    entries[str(p.relative_to(root))] = maya.verified_file(p)
                manifest = root / "mag-maya-manifest.json"
                maya.atomic_json(manifest, {"schema": 1, "model_revision": maya.MODEL_REV,
                                           "source_revision": maya.REV, "files": entries})
                cfg = {"manifest": str(manifest), "manifest_sha256": maya.sha(manifest)}
                self.assertEqual(maya.validate_manifest(cfg), pack)
                (root / "extra.gguf").write_bytes(b"GGUF")
                with self.assertRaises(ValueError):
                    maya.validate_manifest(cfg)
                (root / "extra.gguf").unlink()
                (root / names[1]).write_bytes(b"X" * sizes[1])
                with self.assertRaises(ValueError):
                    maya.validate_manifest(cfg)
                (pack / "unexpected").write_bytes(b"extra")
                with self.assertRaises(ValueError):
                    maya.validate_manifest(cfg)

    def test_refuse_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "real").write_text("data")
            (p / "link").symlink_to(p / "real")
            with self.assertRaises(ValueError):
                maya.verified_file(p / "link")

    def test_native_peer_mode_requires_all_pairs(self):
        with patch.object(maya.subprocess, "run") as run:
            self.assertEqual(maya.validated_peer_mode(Path("/runtime"), BDFS[:1], {}), "0")
            run.assert_not_called()
            self.assertEqual(maya.validated_peer_mode(Path("/runtime"), BDFS, {}), "1")
            self.assertEqual(run.call_count, 3)
            self.assertEqual([x.args[0][-2:] for x in run.call_args_list],
                             [[BDFS[0], BDFS[1]], [BDFS[0], BDFS[2]], [BDFS[1], BDFS[2]]])
            self.assertTrue(all(x.kwargs["check"] for x in run.call_args_list))

    def test_peer_failure_does_not_enable_native_mode(self):
        with patch.object(maya.subprocess, "run",
                          side_effect=[None, maya.subprocess.CalledProcessError(3, "peer-test")]) as run:
            with self.assertRaises(maya.subprocess.CalledProcessError):
                maya.validated_peer_mode(Path("/runtime"), BDFS, {})
            self.assertEqual(run.call_count, 2)

    def test_parity_process_output_and_exit(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            root = Path(td)
            with (root / "gpu").open("w+b") as gpu, (root / "priority").open("w+b") as priority:
                out = maya.parity_output([sys.executable, "-c", "print('PASS')"], None, gpu, priority, 5)
                self.assertEqual(out.strip(), "PASS")
                with self.assertRaises(ValueError):
                    maya.parity_output([sys.executable, "-c", "print('PASS'); raise SystemExit(1)"],
                                       None, gpu, priority, 5)
                with self.assertRaises(maya.subprocess.TimeoutExpired):
                    maya.parity_output([sys.executable, "-c", "import time; time.sleep(60)"],
                                       None, gpu, priority, 0.1)

    def test_parity_refuses_pending_idol_demand(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (root / "gpu").open("w+b") as gpu, (root / "priority").open("w+b") as priority:
                with (root / "priority").open("rb") as demand:
                    maya.fcntl.flock(demand, maya.fcntl.LOCK_EX | maya.fcntl.LOCK_NB)
                    with patch.object(maya.subprocess, "Popen") as start:
                        with self.assertRaisesRegex(ValueError, "Idol demand"):
                            maya.parity_output(["test"], None, gpu, priority)
                        start.assert_not_called()


bench_spec = importlib.util.spec_from_file_location(
    "bench_maya", Path(__file__).resolve().parents[1] / "bench-maya-glm53.py")
bench = importlib.util.module_from_spec(bench_spec)
bench_spec.loader.exec_module(bench)


class BenchmarkTest(unittest.TestCase):
    def chunks(self):
        return [
            {"id": "test", "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
            {"id": "test", "choices": [{"index": 0, "delta": {"reasoning_content": "working"}, "finish_reason": None}]},
            {"id": "test", "choices": [{"index": 0, "delta": {"content": "result"}, "finish_reason": None}]},
            {"id": "test", "choices": [{"index": 0, "delta": {}, "finish_reason": "length"}],
             "usage": {"prompt_tokens": 131072, "completion_tokens": 256, "total_tokens": 131328,
                       "prompt_tokens_details": {"cached_tokens": 1024}},
             "timings": {"cache_n": 1024, "prompt_n": 130048,
                         "predicted_n": 256, "predicted_ms": 10000.0,
                         "predicted_per_second": 25.6}},
        ]

    def measure(self, chunks, done=True):
        lines = [b": keep-alive\n\n"]
        lines += [("data: " + json.dumps(chunk) + "\n").encode() for chunk in chunks]
        if done:
            lines.append(b"data: [DONE]\n")
        return bench.measure_stream(lines, 0.0, 131072, 128, 256, 25.0,
                                    clock=iter((20.0, 30.0)).__next__)

    def test_complete_stream(self):
        result = self.measure(self.chunks())
        self.assertTrue(result["passed"])
        self.assertEqual(result["ttft_s"], 20.0)
        self.assertEqual(result["cached_tokens"], 1024)
        self.assertAlmostEqual(result["end_to_end_tps"], 256 / 30)

    def test_below_threshold(self):
        chunks = self.chunks()
        chunks[-1]["timings"]["predicted_per_second"] = 24.9
        self.assertFalse(self.measure(chunks)["passed"])

    def test_truncated_stream(self):
        with self.assertRaises(RuntimeError):
            self.measure(self.chunks(), done=False)
        with self.assertRaises(RuntimeError):
            self.measure(self.chunks()[:-1])
        with self.assertRaises(RuntimeError):
            self.measure([self.chunks()[0], self.chunks()[-1]])

    def test_invalid_engine_statistics(self):
        for value in (float("nan"), float("inf"), -1, 0, True, "1000"):
            with self.subTest(value=value):
                chunks = self.chunks()
                chunks[-1]["timings"]["predicted_per_second"] = value
                with self.assertRaises(RuntimeError):
                    self.measure(chunks)
        for field, value in (("predicted_n", 1), ("prompt_n", 1), ("cache_n", 0),
                             ("predicted_ms", float("nan"))):
            with self.subTest(field=field):
                chunks = self.chunks()
                chunks[-1]["timings"][field] = value
                with self.assertRaises(RuntimeError):
                    self.measure(chunks)

    def test_short_or_truncated_prompt_or_completion(self):
        for field, value in (("prompt_tokens", 131071), ("completion_tokens", 1),
                             ("completion_tokens", 257), ("total_tokens", 1)):
            with self.subTest(field=field, value=value):
                chunks = self.chunks()
                chunks[-1]["usage"][field] = value
                with self.assertRaises(RuntimeError):
                    self.measure(chunks)

    def test_midstream_error_or_wrong_id(self):
        chunks = self.chunks()
        chunks.insert(2, {"error": {"message": "engine died"}})
        with self.assertRaises(RuntimeError):
            self.measure(chunks)
        chunks = self.chunks()
        chunks[2]["id"] = "other-request"
        with self.assertRaises(RuntimeError):
            self.measure(chunks)

    def test_unexpected_post_terminal_chunk(self):
        chunks = self.chunks()
        chunks.append(chunks[2])
        with self.assertRaises(RuntimeError):
            self.measure(chunks)


if __name__ == "__main__":
    unittest.main()
