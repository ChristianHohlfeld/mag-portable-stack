#!/usr/bin/env python3
"""Crash/reboot transaction fixtures; no real systemd, GPU or model files."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("recovery", Path(__file__).resolve().parents[1] / "maya-recovery.py")
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lib = Path(self.temp.name) / "lib"
        self.state = Path(self.temp.name) / "state"
        self.lib.mkdir()
        (self.state / "control").mkdir(parents=True)
        self.state_patch = patch.object(r, "state_path", return_value=self.state)
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.qwen = {"gpu": "mi50", "cpus": "28-55", "threads": 28, "port": 8193,
                     "room_name": "Qwen", "model": {"path": "/qwen.gguf"}}
        self.maya = {"gpu": "mi50", "gpu_runtime_variant": "maya-glm53", "model": {"path": "/glm.gguf"}}
        self.other = {"gpu": None, "port": 8191, "model": {"path": "/cpu.gguf"}}
        self.conf = self.lib / "models.json"
        self.journal = self.lib / "maya-qualification.json"
        self.backup = self.lib / "maya-original-qwen.json"
        r.write_json(self.conf, {"state_dir": str(self.state), "bots": {"qwen": self.qwen, "lena": self.other}}, 0o644)
        (self.state / "lena.stopped").write_text("1\n")

    def current(self):
        return r.read_json(self.conf)["bots"]["qwen"]

    def set_current(self, spec):
        conf = r.read_json(self.conf)
        conf["bots"]["qwen"] = spec
        r.write_json(self.conf, conf, 0o644)

    def verify_other(self):
        self.assertEqual(r.read_json(self.conf)["bots"]["lena"], self.other)
        self.assertEqual((self.state / "lena.stopped").read_text(), "1\n")

    def test_no_journal_no_mutation(self):
        data = self.conf.read_bytes()
        self.assertFalse(r.recover(self.lib, "new", lambda: self.fail("unexpected systemd call")))
        self.assertEqual(self.conf.read_bytes(), data)

    def test_power_loss_after_begin_before_backup(self):
        tx = r.begin(self.lib, "old", self.qwen)
        self.assertIsNone(tx["stopped"])
        (self.state / "qwen.stopped").write_text("1\n")
        self.assertTrue(r.recover(self.lib, "new", lambda: True))
        self.assertEqual(self.current(), self.qwen)
        self.assertFalse((self.state / "qwen.stopped").exists())
        self.assertFalse(self.journal.exists())
        self.verify_other()

    def test_power_loss_during_active_candidate_keeps_original_stop(self):
        (self.state / "qwen.stopped").write_text("1\n")
        (self.state / "qwen.hardware").write_text("old\n")
        r.begin(self.lib, "old", self.qwen)
        r.write_json(self.backup, self.qwen)
        self.set_current(self.maya)
        (self.state / "qwen.hardware").write_text("g15-i-128-m\n")
        (self.state / "qwen.stopped").unlink()
        (self.state / "control/qwen").write_text("start\n")
        self.assertFalse(r.recover(self.lib, "old", lambda: self.fail("same boot")))
        self.assertTrue(r.recover(self.lib, "new", lambda: True))
        self.assertEqual(self.current(), self.qwen)
        self.assertEqual((self.state / "qwen.hardware").read_text(), "old\n")
        self.assertEqual((self.state / "qwen.stopped").read_text(), "1\n")
        self.assertFalse((self.state / "control/qwen").exists())
        self.assertFalse(self.backup.exists())
        self.verify_other()

    def test_recovery_retries_after_second_power_cut(self):
        r.begin(self.lib, "old", self.qwen)
        r.write_json(self.backup, self.qwen)
        self.set_current(self.maya)
        orig = r.restore_flag

        def fail_once(path, value):
            if path.name == "qwen.stopped":
                raise OSError("second cut")
            return orig(path, value)

        with patch.object(r, "restore_flag", side_effect=fail_once):
            with self.assertRaises(OSError):
                r.recover(self.lib, "new", lambda: True)
        self.assertTrue(self.journal.exists())
        self.assertEqual(self.current(), self.qwen)
        self.assertTrue(r.recover(self.lib, "newer", lambda: True))
        self.assertFalse(self.journal.exists())
        self.verify_other()

    def test_recovery_refuses_active_or_independently_changed_qwen(self):
        r.begin(self.lib, "old", self.qwen)
        self.set_current(self.maya)
        with self.assertRaisesRegex(ValueError, "already active"):
            r.recover(self.lib, "new", lambda: False)
        self.set_current(dict(self.qwen, threads=99))
        with self.assertRaisesRegex(ValueError, "changed independently"):
            r.recover(self.lib, "new", lambda: True)
        self.assertTrue(self.journal.exists())
        self.verify_other()

    def test_owner_identity_is_pid_reuse_safe(self):
        with patch.object(r, "process_identity", return_value="100"):
            r.begin(self.lib, "old", self.qwen, owner_pid=123)
            tx = r.read_json(self.journal)
            self.assertTrue(r.owner_alive(tx))
            self.assertFalse(r.recover_orphan(self.lib, "old"))
        with patch.object(r, "process_identity", return_value="101"):
            self.assertFalse(r.owner_alive(tx))

    def test_same_boot_orphan_recovery_restores_only_qwen(self):
        with patch.object(r, "process_identity", return_value="100"):
            r.begin(self.lib, "old", self.qwen, owner_pid=123)
        r.write_json(self.backup, self.qwen)
        self.set_current(self.maya)
        with patch.object(r, "process_identity", return_value=None), \
                patch.object(r, "systemctl") as service, \
                patch.object(r, "unit_property", return_value="inactive"):
            self.assertTrue(r.recover_orphan(self.lib, "old"))
            self.assertEqual(service.call_args_list[0].args, ("stop", "mag-model@qwen.service"))
            self.assertEqual(service.call_args_list[1].args, ("restart", "mag-modeld.service"))
        self.assertEqual(self.current(), self.qwen)
        self.assertFalse(self.journal.exists())
        self.assertFalse((self.state / "qwen.stopped").exists())
        self.verify_other()

    def test_orphan_recovery_preserves_journal_if_stop_fails(self):
        with patch.object(r, "process_identity", return_value="100"):
            r.begin(self.lib, "old", self.qwen, owner_pid=123)
        self.set_current(self.maya)
        with patch.object(r, "process_identity", return_value=None), \
                patch.object(r, "systemctl", side_effect=OSError("stop failed")):
            with self.assertRaises(OSError):
                r.recover_orphan(self.lib, "old")
        self.assertTrue(self.journal.exists())
        self.assertEqual(self.current(), self.maya)

    def test_finish_requires_original_and_original_start_intent(self):
        r.begin(self.lib, "old", self.qwen)
        self.set_current(self.maya)
        with self.assertRaises(ValueError):
            r.finish(self.lib, "old")
        self.set_current(self.qwen)
        (self.state / "qwen.stopped").write_text("1\n")
        with self.assertRaises(ValueError):
            r.finish(self.lib, "old")
        (self.state / "qwen.stopped").unlink()
        r.finish(self.lib, "old")
        self.assertFalse(self.journal.exists())

    def register_fixture(self):
        r.write_json(self.lib / "maya-registered.json", {"candidate": self.maya, "evidence": {}})

    def stopped(self, lib, state):
        (state / "qwen.stopped").write_text("1\n")

    def resumed(self, lib, state, original_stopped, expect_maya, timeout=1800):
        self.assertEqual(r.backend(self.current()) == "maya-glm53", expect_maya)
        if original_stopped is None:
            (state / "qwen.stopped").unlink(missing_ok=True)

    def test_permanent_switch_both_directions_persists_after_boot(self):
        self.register_fixture()
        with patch.object(r, "preflight", side_effect=lambda c, o: c), \
                patch.object(r, "stop_qwen", side_effect=self.stopped), \
                patch.object(r, "resume", side_effect=self.resumed), \
                patch.object(r, "systemctl") as service:
            r.switch(self.lib, "old", "maya")
            self.assertEqual(r.backend(self.current()), "maya-glm53")
            self.assertEqual(r.read_json(self.backup), self.qwen)
            self.assertFalse(self.journal.exists())
            self.assertFalse(r.recover(self.lib, "new", lambda: True))
            r.switch(self.lib, "new", "qwen")
            self.assertEqual(self.current(), self.qwen)
            self.assertFalse(self.backup.exists())
            self.assertFalse(self.journal.exists())
            self.assertFalse((self.state / "qwen.stopped").exists())
            self.assertTrue(all(call.args == ("restart", "mag-modeld.service") for call in service.call_args_list))
        self.verify_other()

    def test_preflight_failure_does_not_stop_existing_model(self):
        self.register_fixture()
        with patch.object(r, "preflight", side_effect=ValueError("Insufficient RAM")), patch.object(r, "stop_qwen") as stop:
            with self.assertRaisesRegex(ValueError, "Insufficient RAM"):
                r.switch(self.lib, "old", "maya")
            stop.assert_not_called()
        self.assertEqual(self.current(), self.qwen)
        self.assertFalse(self.journal.exists())

    def test_crash_switch_to_maya_rolls_back_on_reboot(self):
        self.register_fixture()
        with patch.object(r, "preflight", side_effect=lambda c, o: c), \
                patch.object(r, "stop_qwen", side_effect=self.stopped), \
                patch.object(r, "systemctl", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                r.switch(self.lib, "old", "maya")
        self.assertEqual(r.backend(self.current()), "maya-glm53")
        self.assertTrue(self.journal.exists())
        self.assertTrue(r.recover(self.lib, "new", lambda: True))
        self.assertEqual(self.current(), self.qwen)
        self.assertFalse(self.backup.exists())
        self.assertFalse((self.state / "qwen.stopped").exists())
        self.verify_other()

    def test_crash_switch_back_restores_previous_maya_and_backup(self):
        self.set_current(self.maya)
        r.write_json(self.backup, self.qwen)
        (self.state / "qwen.stopped").write_text("1\n")
        (self.state / "qwen.hardware").write_text("g7-i-128-m\n")
        with patch.object(r, "stop_qwen", side_effect=self.stopped), \
                patch.object(r, "systemctl", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                r.switch(self.lib, "old", "qwen")
        self.assertEqual(self.current(), self.qwen)
        self.assertTrue(r.recover(self.lib, "new", lambda: True))
        self.assertEqual(self.current(), self.maya)
        self.assertEqual(r.read_json(self.backup), self.qwen)
        self.assertEqual((self.state / "qwen.hardware").read_text(), "g7-i-128-m\n")
        self.assertTrue((self.state / "qwen.stopped").exists())
        self.verify_other()

    def test_register_restricts_to_measured_fixed_count(self):
        for count in range(1, 5):
            cards = [f"0000:0{i+1}:00.0" for i in range(count)]
            pid = f"g{(1 << count)-1}-i-32-n"
            p = {"devices": cards, "ctx": 32768, "room_ctx": 24576}
            candidate = dict(self.maya, maya={"devices": cards, "numa_nodes": [0]*count, "transfer": "native"},
                             hardware_profiles={pid: p, "other": p})
            run = {"passed": True, "actual_prompt_tokens": 8192, "completion_tokens": 256, "decode_tps": 17.0}
            comparison = {"devices": cards, "numa_nodes": [0]*count, "transfer": "native", "winner": pid,
                          "minimum_prompt_tokens": 8192, "minimum_decode_tps": 17.0,
                          "profiles": [{"profile": pid, "runs": [run, run], "minimum_decode_tps": 17.0}]}
            chosen, evidence = r.selected_candidate(candidate, comparison)
            self.assertEqual(list(chosen["hardware_profiles"]), [pid])
            self.assertFalse(evidence["met_target"])
            comparison["devices"] = []
            with self.assertRaises(ValueError):
                r.selected_candidate(candidate, comparison)


if __name__ == "__main__":
    unittest.main()
