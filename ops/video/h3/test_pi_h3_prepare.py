#!/usr/bin/env python3
"""Offline tests: no model files, GPU, network or production state."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("prepare", HERE / "pi-h3-prepare.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
FIELDS = ("model_path", "adapter_path", "text_path", "vae_path", "audio_vae_path", "output_path")
TAIL = 'fn main() {\n    raw = tensor::vector([0.96, 0.6933333333, 0.4266666667, 0.16, 0.0], dtype = "f32")\n}\n'
TEMPLATE = "var {\n" + "".join(f'    {field} = "old/{field}"\n' for field in FIELDS) + "}\n" + TAIL


class PrepareTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lab = self.root / "experiment with spaces"
        self.lab.mkdir()
        self.old = self.root / "existing weights"
        self.source = self.root / "upstream.dgl"

    def test_paths_and_sampler(self):
        self.source.write_text(TEMPLATE)
        target = module.prepare(self.source, self.lab, self.old)
        result = target.read_text()
        self.assertIn(f'"{self.lab}/weights/pruned.gguf"', result)
        self.assertIn(f'"{self.lab}/weights/adapter.safetensors"', result)
        for name in ("text_encoder.gguf", "video_vae.safetensors", "audio_vae.safetensors"):
            self.assertIn(f'"{self.old}/{name}"', result)
        self.assertIn(f'"{self.lab}/pi-h3-output.avi"', result)
        self.assertTrue(result.endswith(TAIL))
        self.assertEqual(self.source.read_text(), TEMPLATE)
        self.assertFalse(target.with_suffix(".dgl.part").exists())

    def test_missing_field_does_not_replace_valid_output(self):
        self.source.write_text(TEMPLATE)
        target = module.prepare(self.source, self.lab, self.old)
        original = target.read_bytes()
        self.source.write_text(TEMPLATE.replace('    adapter_path = "old/adapter_path"\n', ""))
        with self.assertRaises(ValueError):
            module.prepare(self.source, self.lab, self.old)
        self.assertEqual(target.read_bytes(), original)

    def test_duplicate_field_rejected(self):
        self.source.write_text(TEMPLATE + 'model_path = "duplicate"\n')
        with self.assertRaises(ValueError):
            module.prepare(self.source, self.lab, self.old)
        self.assertFalse((self.lab / "pi-h3.dgl").exists())


if __name__ == "__main__":
    unittest.main()
