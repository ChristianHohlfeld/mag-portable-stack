#!/usr/bin/env python3
"""No GPU, network, or real model required for manifest/profile regression tests."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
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


if __name__ == "__main__":
    unittest.main()
