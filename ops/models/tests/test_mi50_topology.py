#!/usr/bin/env python3
"""Host-independent tests of the native P2P preflight; no HIP or real PCI writes."""
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "topology", Path(__file__).resolve().parents[1] / "mi50-topology.py")
topology = importlib.util.module_from_spec(spec)
spec.loader.exec_module(topology)
G = topology.GIB
IDS = ["0000:01:00.0", "0000:02:00.0", "0000:03:00.0", "0000:04:00.0"]


class TopologyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "amdgpu").mkdir()

    def card(self, i, node=0, base=4 << 40, visible=32*G, bar_size=32*G):
        p = self.root / IDS[i]
        p.mkdir(exist_ok=True)
        for k, v in {"vendor": "0x1002", "numa_node": node,
                     "mem_info_vram_total": 32*G, "mem_info_vis_vram_total": visible}.items():
            (p / k).write_text(str(v))
        if not (p / "driver").exists():
            (p / "driver").symlink_to(self.root / "amdgpu")
        base += i * 64 * G
        doorbell = base + 32 * G
        (p / "resource").write_text(
            f"{base:#x} {base+bar_size-1:#x} 0x200\n0 0 0\n"
            f"{doorbell:#x} {doorbell+4095:#x} 0x200\n")

    def ready(self, ids=IDS):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return topology.inspect(self.root, ids)

    def test_one_to_four_same_node(self):
        for i in range(4):
            self.card(i, node=1)
        for n in range(1, 5):
            self.assertTrue(self.ready(IDS[:n]))

    def test_mixed_or_unknown_numa(self):
        for i in range(4):
            self.card(i)
        self.card(2, node=1)
        self.assertTrue(self.ready())  # mixed NUMA is inspected, not presumed peer-capable
        self.card(2, node=-1)
        self.assertFalse(self.ready())

    def test_address_limit(self):
        for i in range(4):
            self.card(i)
        self.card(2, base=1 << 44)
        self.assertFalse(self.ready())

    def test_partial_visibility(self):
        for i in range(4):
            self.card(i)
        self.card(2, visible=16*G, bar_size=16*G)
        self.assertFalse(self.ready())
        self.assertTrue(self.ready([IDS[2]]))  # single GPU does not require full peer BAR

    def test_staged_preconditions_do_not_require_full_peer_bar(self):
        for i in range(4):
            self.card(i, node=i//2, visible=16*G, bar_size=16*G)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(topology.inspect(self.root, IDS))
            self.assertTrue(topology.inspect(self.root, IDS, require_peer=False))
            self.card(3, node=-1, visible=16*G, bar_size=16*G)
            self.assertFalse(topology.inspect(self.root, IDS, require_peer=False))

    def test_duplicate_invalid_and_wrong_count(self):
        for ids in ([IDS[0]]*3, ["../bad", IDS[1]], [], IDS+["0000:05:00.0"]):
            with self.assertRaises(ValueError):
                topology.validate_ids(ids)

    def test_pair_plan(self):
        for i in range(4):
            self.card(i)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertTrue(topology.inspect(self.root, IDS))
        self.assertEqual(output.getvalue().count("Required peer pair:"), 6)


if __name__ == "__main__":
    unittest.main()
