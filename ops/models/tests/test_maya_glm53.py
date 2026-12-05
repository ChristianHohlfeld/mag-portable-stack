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
        # 414 Maya profiles + 2 native llama.cpp profiles per card set (7 sets)
        self.assertEqual(len(profiles), 428)
        ll = profiles["g1-i-32-m-ll"]
        self.assertEqual((ll["engine"], ll["threads"], ll["mtp"], ll["ctx"]), ("llamacpp", 14, True, 32768))
        self.assertFalse(profiles["g2-i-32-n-ll"]["mtp"])
        self.assertEqual(profiles["g3-i-32-m-ll"]["devices"], BDFS[:2])
        self.assertEqual(profiles["g3-i-32-m-ll"]["threads"], 28)
        self.assertEqual(profiles["g7-i-32-m-ll"]["devices"], BDFS)
        self.assertNotIn("g1-l-32-n-ll", profiles)
        self.assertNotIn("g3-i-128-m-ll", profiles)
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
                args = maya.argparse.Namespace(quant="iq2", model_dir=root)
                with patch.object(maya, "verified_file", side_effect=AssertionError("Unexpected weight rehash")), \
                     patch.object(maya.subprocess, "run", side_effect=AssertionError("Unexpected download")), \
                     patch.object(maya.shutil, "disk_usage", return_value=maya.argparse.Namespace(free=64 * maya.GIB)), \
                     patch.object(maya, "sha", wraps=maya.sha) as digest:
                    maya.download(args)
                    self.assertTrue(digest.call_args_list)
                    self.assertTrue(all(call.args == (manifest,) for call in digest.call_args_list))
                    (root / names[1]).write_bytes(b"X" * sizes[1])
                    with self.assertRaisesRegex(ValueError, "Artifact changed"):
                        maya.download(args)
                # Restore the fixture and its recorded identity for the following checks.
                (root / names[1]).write_bytes(blobs[1])
                entries[names[1]] = maya.verified_file(root / names[1], hashes[1], sizes[1])
                maya.atomic_json(manifest, {"schema": 1, "model_revision": maya.MODEL_REV,
                                           "source_revision": maya.REV, "files": entries})
                cfg["manifest_sha256"] = maya.sha(manifest)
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

    def test_xs_pinned_inventory_and_capacity(self):
        names, sizes, hashes, repo, revision, folder, label = maya.quant_info("xs")
        self.assertEqual(len(names), 4)
        self.assertEqual(len(sizes), 4)
        self.assertEqual(len(hashes), 4)
        self.assertEqual(sum(sizes), 169990267456)
        self.assertEqual(repo, "peasantsmith/GLM-5.3-Maya-GGUF")
        self.assertEqual(revision, maya.XS_REV)
        self.assertEqual(folder, "Maya-XS")
        self.assertEqual(label, "Maya-XS")
        self.assertLess(maya.required_host_ram([32 * maya.GIB], 32768, "xs"),
                        maya.required_host_ram([32 * maya.GIB], 32768))
        with self.assertRaises(ValueError):
            maya.quant_info("flash")

    def test_xs_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            names = ["xs-first.gguf", "xs-second.gguf"]
            blobs = [b"GGUF" + b"x"*64, b"GGUF" + b"y"*64]
            sizes = list(map(len, blobs))
            hashes = [hashlib.sha256(b).hexdigest() for b in blobs]
            with patch.multiple(maya, XS_NAMES=names, XS_SIZES=sizes, XS_HASHES=hashes):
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
                maya.atomic_json(manifest, {"schema": 1, "model_revision": maya.XS_REV,
                                           "source_revision": maya.REV, "files": entries})
                cfg = {"manifest": str(manifest), "manifest_sha256": maya.sha(manifest), "quant": "xs"}
                self.assertEqual(maya.validate_manifest(cfg), pack)
                with self.assertRaises(ValueError):
                    maya.validate_manifest(dict(cfg, quant="iq2"))

    def test_refuse_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "real").write_text("data")
            (p / "link").symlink_to(p / "real")
            with self.assertRaises(ValueError):
                maya.verified_file(p / "link")

    def test_native_peer_mode_requires_all_pairs(self):
        with patch.object(maya.subprocess, "run") as run:
            run.return_value.stdout = "PASS: direct peer read/write, both directions, data checked.\n"
            self.assertEqual(maya.validated_peer_mode(Path("/runtime"), BDFS[:1], {}), "0")
            run.assert_not_called()
            self.assertEqual(maya.validated_peer_mode(Path("/runtime"), BDFS, {}), "1")
            self.assertEqual(run.call_count, 3)
            self.assertEqual([x.args[0][-2:] for x in run.call_args_list],
                             [[BDFS[0], BDFS[1]], [BDFS[0], BDFS[2]], [BDFS[1], BDFS[2]]])
            self.assertTrue(all(x.kwargs["check"] for x in run.call_args_list))

    def test_peer_failure_does_not_enable_native_mode(self):
        with patch.object(maya.subprocess, "run",
                          side_effect=[maya.subprocess.CompletedProcess([], 0, "PASS: direct peer read/write, both directions, data checked.\n"),
                                       maya.subprocess.CalledProcessError(3, "peer-test")]) as run:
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

    def test_fixed_counts_and_mixed_numa(self):
        four = BDFS + ["0000:04:00.0"]
        for n in range(1, 5):
            cards = four[:n]
            entries = maya.profiles(cards, [1] * n)
            mask = (1 << n) - 1
            self.assertEqual(entries[f"g{mask}-i-32-n"]["devices"], cards)
            self.assertEqual(entries[f"g{mask}-l-32-n"]["numa_nodes"], [1])
            self.assertTrue(all(1 <= len(p["devices"]) <= n for p in entries.values()))
            self.assertEqual(len({tuple(p["devices"]) for p in entries.values()}), (1 << n) - 1)
        mixed = maya.profiles(four, (0, 0, 1, 1))
        self.assertIn("g15-i-512-n", mixed)
        self.assertNotIn("g15-l-32-n", mixed)
        self.assertEqual(mixed["g15-i-32-n"]["numa_nodes"], [0, 1])
        self.assertIn("g12-l-32-n", mixed)
        self.assertNotIn("g3-i-512-n", mixed)

    def test_device_selection_prefers_single_island_without_count_reduction(self):
        four = BDFS + ["0000:04:00.0"]
        nodes = dict(zip(four, (0, 1, 1, 1)))
        inspect = lambda cards: tuple(nodes[b] for b in cards)
        cards, placement = maya.choose_devices(four, 3, inspect)
        self.assertEqual(cards, four[1:])
        self.assertEqual(placement, [1, 1, 1])
        self.assertEqual(maya.choose_devices(four, 4, inspect)[0], four)
        with self.assertRaises(ValueError):
            maya.choose_devices(four[:1], 2, inspect)

        def reject_mixed(cards):
            result = inspect(cards)
            if len(set(result)) > 1:
                raise ValueError("unsafe topology")
            return result
        with self.assertRaises(ValueError):
            maya.choose_devices(four, 4, reject_mixed)

    def test_linux_available_ram_parser(self):
        self.assertEqual(maya.parse_mem_available("MemTotal: 12345 kB\nMemAvailable:     8192 kB\n"), 8192*1024)
        with self.assertRaises(ValueError):
            maya.parse_mem_available("MemTotal: 12345 kB\n")

    def test_capacity_floor_scales_with_cards_and_context(self):
        g = maya.GIB
        one = maya.required_host_ram([32*g], 32768)
        two = maya.required_host_ram([32*g]*2, 32768)
        four = maya.required_host_ram([32*g]*4, 32768)
        self.assertGreater(one, two)
        self.assertGreater(two, four)
        self.assertGreater(four, maya.HOST_HEADROOM)
        self.assertGreater(maya.required_host_ram([32*g]*4, 524288), four)
        self.assertGreater(maya.required_host_ram([16*g], 32768), one)

    def test_fixed_count_numa_plan(self):
        four = BDFS + ["0000:04:00.0"]
        nodes = [0, 0, 1, 1]
        spec = {"maya": {"devices": four, "numa_nodes": nodes},
                "hardware_profiles": maya.profiles(four, nodes), "cpus": "28-55"}
        with patch.object(maya, "check_devices", return_value=tuple(nodes)), \
                patch.object(maya, "hardware_command", return_value=(["numactl"], 32)):
            plan = maya.qualification_profiles(spec, 32768, "auto", required_ram=1)
            self.assertEqual(plan["profiles"], ["g15-i-32-n", "g15-i-32-m"])
            self.assertEqual(plan["devices"], four)
            with self.assertRaises(ValueError):
                maya.qualification_profiles(spec, 32768, "local", required_ram=1)
        nodes = [1]*4
        spec["maya"]["numa_nodes"] = nodes
        spec["hardware_profiles"] = maya.profiles(four, nodes)
        with patch.object(maya, "check_devices", return_value=tuple(nodes)), \
                patch.object(maya, "hardware_command", return_value=(["numactl"], 32)):
            plan = maya.qualification_profiles(spec, 32768, "auto", required_ram=1)
            self.assertEqual(plan["profiles"], ["g15-l-32-n", "g15-l-32-m",
                                                "g15-i-32-n", "g15-i-32-m"])
        with patch.object(maya, "check_devices", return_value=(0, 0, 0, 0)):
            with self.assertRaisesRegex(ValueError, "placement changed"):
                maya.qualification_profiles(spec, 32768, "auto", required_ram=1)

    def test_staged_transfer_policy_never_enables_peer_access(self):
        four = BDFS + ["0000:04:00.0"]
        with patch.object(maya.subprocess, "run") as run:
            run.return_value.stdout = "PASS: host-staged read/write, both directions, data checked.\n"
            self.assertEqual(maya.validated_peer_mode(Path("/runtime"), four, {}, "staged"), "0")
            self.assertEqual(run.call_count, 6)
            self.assertTrue(all(call.args[0][-1] == "--staged" for call in run.call_args_list))
            run.return_value.stdout = ""
            with self.assertRaisesRegex(ValueError, "Missing transfer integrity"):
                maya.validated_peer_mode(Path("/runtime"), four, {}, "staged")
        with self.assertRaises(ValueError):
            maya.validated_peer_mode(Path("/runtime"), four, {}, "untrusted")

    def test_four_card_peer_plan(self):
        four = BDFS + ["0000:04:00.0"]
        with patch.object(maya.subprocess, "run") as run:
            run.return_value.stdout = "PASS: direct peer read/write, both directions, data checked.\n"
            self.assertEqual(maya.validated_peer_mode(Path("/runtime"), four, {}), "1")
            self.assertEqual(run.call_count, 6)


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
