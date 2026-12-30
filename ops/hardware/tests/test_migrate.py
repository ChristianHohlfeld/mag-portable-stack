#!/usr/bin/env python3
"""migrate.sh and rollback.sh from the first check to the way back, on a
made-up host: the disk moves from the Xeon to the EPYC and home again. The
system tools are stand-ins (fake_tools.py); the scripts, the planner, the unit
generator and the benchmark are the real ones."""
import hashlib
import json
import os
import pathlib
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from machine import REPO, Machine  # noqa: E402

TOOLS = ("df", "systemctl", "virsh", "apt-get", "apt-cache", "dpkg-query", "restic", "mountpoint", "modinfo", "curl", "ops-backup-system",
         "ops-models-build-runtime", "ops-hardware-build-gpu-runtime", "ops-models-install", "ops-health", "ops-install-live")
OLD = ["bash", "openssh-server", "nvidia-driver-595-open", "nvidia-utils-595", "linux-modules-nvidia-595-open-generic", "nvidia-cuda-toolkit", "libnvidia-compute-595"]


class Host:
    """One disk; new_board() puts it into other hardware."""

    def __init__(self, tmp):
        self.tmp = pathlib.Path(tmp)
        self.root = self.tmp / "host"
        m = Machine(self.root, "xeon", m10=1, nvidia=False, nvme=0)
        fake = self.root / "fake"
        (fake / "break").mkdir(parents=True)
        (fake / "packages").write_text("\n".join(OLD) + "\n")
        (fake / "vms").write_text("magbot-agent1\n")
        for t in TOOLS:
            (self.root / "bin" / t).symlink_to(HERE / "fake_tools.py")
        for path in ("usr/local/bin/magbot", "usr/local/lib/mag-models/mag-modeld"):
            p = self.root / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.symlink_to(HERE / "fake_tools.py")
        (self.root / "usr/local/lib/mag-models/run.sh").write_text("# ctx_per_slot\n")
        (self.root / "usr/local/bin/magbot").unlink()
        (self.root / "usr/local/bin/magbot").write_text('#!/bin/sh\n# pin-all\necho "magbot $*" >> "$MAG_MIGRATE_ROOT/calls"\n')
        (self.root / "usr/local/bin/magbot").chmod(0o755)
        m.put("/etc/fstab", "UUID=1 / ext4 defaults 0 1\nUUID=2 /boot/efi vfat defaults 0 1")
        m.put("/etc/netplan/50-cloud-init.yaml", "network: {}")
        m.put("/etc/initramfs-tools/initramfs.conf", "MODULES=most")
        import struct
        for rel in ["BOOT/BOOTX64.EFI","ubuntu/grubx64.efi"]:
            path = "/boot/efi/EFI/" + rel
            m.put(path, "")
            data = bytearray(4096)
            data[:2] = b'MZ'
            struct.pack_into('<I',data,60,128)
            data[128:134] = b'PE\x00\x00d\x86'
            data[220] = 10
            m.path(path).write_bytes(data)
        m.put("/boot/grub/grub.cfg","linux /vmlinuz-6.8\ninitrd /initrd.img-6.8")
        m.put("/boot/vmlinuz-6.8","fixture")
        m.put("/boot/initrd.img-6.8","lib/modules/6.8/drivers/ahci.ko\nkernel/x86/microcode/AuthenticAMD.bin")
        m.put("/etc/mag-stack/printer.mac","02:00:00:00:00:01")
        m.put("/etc/credstore/mag-bambu.psk",os.urandom(16).hex())
        m.path("/etc/credstore/mag-bambu.psk").chmod(0o600)
        m.put("/var/lib/kern-lehrer/jobs/ente/policy.onnx", "gelernt")
        m.put("/var/lib/kern-lehrer/jobs/ente/stand.ckpt", "stand")
        m.put("/opt/kern-lehrer/duck.toml", "zero = 1")
        m.put("/var/lib/magbot/room/chat.json", "Chat")
        m.put("/var/lib/mag-models/slots/lena/prefix.bin", "Platz")
        # Paths in the manifest are absolute on the disk, as on the real host.
        conf = json.loads(self.read("/usr/local/lib/mag-models/models.json"))
        conf["runtime"]["dir"], conf["state_dir"] = "/home/chris/rt", "/var/lib/mag-models"
        m.put("/usr/local/lib/mag-models/models.json", json.dumps(conf, indent=2))
        old = self.runtime()
        old.write_text("#!/bin/sh\n# built on the Xeon\n")
        for u in ("mag-modeld", "mag-model@lena", "mag-idol", "mag-h3d", "mag-120", "mag-stt"):
            m.put(f"/fake/active/{u}.service", "")
        self.tool("mag-modeld", "ctl", "lena", "restart")

    def runtime(self):
        return next((self.root / "home/chris/rt").glob("*/bin/llama-server"))

    def read(self, name):
        return (self.root / name.lstrip("/")).read_text()

    def exists(self, name):
        return (self.root / name.lstrip("/")).exists()

    def env(self):
        return dict(os.environ, MAG_MIGRATE_ROOT=str(self.root), MAG_HW_NVIDIA_SMI=str(self.root / "bin/nvidia-smi"), MAG_MIGRATE_WAIT="0",
                    MAG_HW_ROOT=str(self.root), MAG_MIGRATE_TRIES="445",
                    MAG_OWNER=pwd.getpwuid(os.getuid()).pw_name, MAG_HOST_ENV=str(self.root / "no-host-env"), PATH=f"{self.root}/bin:{os.environ['PATH']}")

    def tool(self, *command):
        subprocess.run([str(self.root / "usr/local/lib/mag-models" / command[0]), *command[1:]], env=self.env(), check=True)

    def boot(self, number):
        """Another start: what is held stays off, /run is empty."""
        (self.root / "proc/sys/kernel/random/boot_id").write_text(f"boot-{number}\n")
        shutil.rmtree(self.root / "run", ignore_errors=True)
        for f in (self.root / "fake/active").glob("*"):
            f.unlink()
        (self.root / "fake/running.json").unlink(missing_ok=True)
        subprocess.run([str(self.root / "bin/systemctl"), "start", "mag-120.service", "mag-modeld.service", "mag-idol.service", "mag-h3d.service"], env=self.env(), check=True)

    def new_board(self, number=2, **k):
        for d in ("sys", "proc", "dev"):
            shutil.rmtree(self.root / d, ignore_errors=True)
        (self.root / "bin/nvidia-smi").unlink(missing_ok=True)
        other = Machine(self.tmp / f"board{number}", **k)
        for d in ("sys", "proc", "dev"):
            shutil.copytree(other.root / d, self.root / d, symlinks=True)
        # The links point into the other root; the same places are here.
        for p in (self.root / "sys").rglob("*"):
            if p.is_symlink():
                target = pathlib.Path(os.readlink(p))
                p.unlink()
                p.symlink_to(self.root / target.relative_to(other.root))
        shutil.copy(other.root / "bin/nvidia-smi", self.root / "bin/nvidia-smi")
        self.boot(number)

    def driver(self):
        """After the restart the installed driver has the M10."""
        d = self.root / "sys/bus/pci/drivers/nvidia"
        d.mkdir(parents=True, exist_ok=True)
        for p in (self.root / "sys/bus/pci/devices").iterdir():
            if (p / "device").read_text().strip() == "0x13bd" and not (p / "driver").exists():
                (p / "driver").symlink_to(d)
        v = self.root / "proc/driver/nvidia/version"
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_text("NVRM version: NVIDIA UNIX x86_64 Kernel Module  580.196.07  Test\n")


class Migration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mag-mig-")
        self.addCleanup(self.tmp.cleanup)
        self.h = Host(self.tmp.name)

    def run_(self, script, *args, fails=None):
        r = subprocess.run(["bash", str(REPO / "ops/hardware" / script), *args], env=self.h.env(), capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        if fails is None:
            self.assertEqual(r.returncode, 0, f"{script} {args}\n{out}")
        else:
            self.assertNotEqual(r.returncode, 0, out)
            self.assertIn(fails, out)
        return out

    def migrate(self, *args, fails=None):
        return self.run_("migrate.sh", *args, fails=fails)

    def calls(self, clear=False):
        text = self.h.read("/calls")
        if clear:
            (self.h.root / "calls").write_text("")
        return text

    def flag(self, name, on=True):
        p = self.h.root / "fake/break" / name
        p.touch() if on else p.unlink()

    def data(self):
        """What must never change, whatever is run."""
        return {n: hashlib.sha256((self.h.root / n).read_bytes()).hexdigest() for n in (
            "var/lib/kern-lehrer/jobs/ente/policy.onnx", "var/lib/kern-lehrer/jobs/ente/stand.ckpt", "opt/kern-lehrer/duck.toml",
            "var/lib/magbot/room/chat.json", "var/lib/mag-models/slots/lena/prefix.bin", "etc/netplan/50-cloud-init.yaml")}

    def to_the_new_board(self, **k):
        self.migrate("backup")
        self.migrate("hold", "--yes")
        self.h.new_board(nvidia=False, **k)

    def ready_to_configure(self, **k):
        self.to_the_new_board(**k)
        self.migrate("preflight")
        self.migrate("drivers", "--yes")
        self.h.boot(3)
        self.h.driver()
        self.migrate("preflight")
        self.migrate("memory","--passed","--yes")
        self.migrate("runtime")

    def test_the_whole_way_and_back(self):
        h, before, manifest = self.h, self.data(), self.h.read("/usr/local/lib/mag-models/models.json")
        self.assertIn("Bereit", self.migrate("check"))
        self.migrate("hold", "--yes", fails="erst migrate.sh backup")
        self.migrate("backup")
        self.migrate("hold", fails="--yes")
        self.migrate("hold", "--yes")
        self.assertFalse(list((h.root / "fake/active").glob("mag-model*")))
        self.assertEqual(h.read("/fake/vms"), "")
        self.assertIn('en*', h.read("/etc/netplan/90-mag-any-port.yaml"))
        h.new_board(nvidia=False)
        # First start on the new board: the room and compute services stay down.
        self.assertEqual({p.name for p in (h.root / "fake/active").iterdir()}, set())
        self.migrate("configure", fails="erst migrate.sh preflight")
        self.migrate("start", fails="kein Plan")
        self.assertIn("drivers --yes", self.migrate("preflight", "--m10", "16"))
        self.migrate("runtime", fails="erst migrate.sh preflight")
        self.migrate("drivers", fails="--yes")
        self.assertIn("nvidia-driver-595-open", h.read("/fake/packages"))
        self.migrate("drivers", "--yes")
        self.assertIn("nvidia-headless-no-dkms-580", h.read("/fake/packages"))
        self.assertNotIn("595", h.read("/fake/packages"))
        self.assertIn("nvidia-cuda-toolkit", h.read("/fake/packages"))
        h.boot(3)
        h.driver()
        self.migrate("preflight")
        self.migrate("memory","--passed","--yes")
        self.migrate("runtime")
        self.assertEqual(len(h.read("/var/lib/mag-hardware/probe-cuda.jsonl").splitlines()), 16)
        self.migrate("configure")
        self.assertFalse((h.root / "fake/active/mag-modeld.service").exists())  # configured, still held
        self.calls(clear=True)
        self.migrate("start")
        order = [line for line in self.calls().splitlines() if line.startswith("systemctl restart")]
        self.assertEqual(order, ["systemctl restart " + u + ".service" for u in ("mag-hw", "mag-cpu-tune", "mag-modeld", "mag-h3d", "mag-idol", "mag-120")])
        self.assertIn("4 Plätze zu 65536", self.migrate("accept"))
        self.assertIn("erledigt  accept", self.migrate("status"))
        self.assertNotIn("lehrer", self.calls().replace("kern-lehrer", ""))
        self.assertEqual(self.data(), before)
        # Home again: taken back on the new board, then the disk moves.
        self.run_("rollback.sh", "old", fails="--yes")
        self.run_("rollback.sh", "old", "--yes")
        h.new_board(4, name="xeon", m10=1, nvidia=False, nvme=0)
        self.assertFalse((h.root / "fake/active/mag-modeld.service").exists())
        self.migrate("release")
        self.assertEqual(json.loads(h.read("/usr/local/lib/mag-models/models.json")), json.loads(manifest))
        for gone in ("/etc/mag-stack/hardware.json", "/etc/mag-stack/hardware.env", "/etc/mag-stack/hardware-hold", "/etc/netplan/90-mag-any-port.yaml",
                     "/etc/systemd/system/mag-hw.service"):
            self.assertFalse(h.exists(gone), gone)
        self.assertFalse(list((h.root / "etc/systemd/system.control").rglob("*.conf")))
        self.assertIn("built on the Xeon", h.runtime().read_text())
        self.assertEqual(sorted(h.read("/fake/packages").split()), sorted(OLD))
        self.assertTrue((h.root / "fake/active/mag-model@lena.service").exists())
        self.assertEqual(self.data(), before)

    def test_every_phase_twice_is_the_same_as_once(self):
        self.ready_to_configure()
        for args in (("preflight",), ("drivers", "--yes"), ("runtime",), ("configure", "--backend", "hip", "--context", "128k"), ("start",), ("accept",)):
            self.migrate(*args)
            tree = {p: p.read_text() for d in ("etc", "usr") for p in (self.h.root / d).rglob("*")
                    if p.is_file() and p.suffix in (".conf", ".json", ".env", ".service", ".yaml")}
            packages = self.h.read("/fake/packages")
            self.migrate(*args)
            again = {p: p.read_text() for p in tree}
            for t in (tree, again):  # the plan carries the time it was made
                for p in t:
                    if p.name == "hardware.json":
                        t[p] = {k: v for k, v in json.loads(t[p]).items() if k != "created"}
            self.assertEqual(tree, again, args)
            self.assertEqual(packages, self.h.read("/fake/packages"))

    def test_another_backend_and_the_last_one_again(self):
        self.ready_to_configure()
        self.migrate("configure")
        self.migrate("start")
        self.migrate("configure", "--backend", "hip", "--context", "128k")
        self.migrate("accept", fails="noch mit der vorigen Konfiguration")
        self.migrate("start")
        self.assertIn("Backend hip, 4 Plätze zu 147456", self.migrate("accept"))
        self.assertIn("MAG_ROOM_CTX_TOKENS=131072", self.h.read("/etc/mag-stack/hardware.env"))
        self.run_("rollback.sh", "last")
        self.assertIn("Backend cpu, 4 Plätze zu 65536", self.migrate("accept"))
        self.assertNotIn("MAG_ROOM_CTX_TOKENS", self.h.read("/etc/mag-stack/hardware.env"))

    def test_a_failed_configure_leaves_the_old_one(self):
        self.ready_to_configure()
        self.migrate("configure")
        self.migrate("start")
        plan, spec = self.h.read("/etc/mag-stack/hardware.json"), self.h.read("/usr/local/lib/mag-models/models.json")
        self.flag("install")
        self.migrate("configure", "--backend", "hip", "--context", "128k", fails="wird zurückgelegt")
        self.assertEqual((plan, spec), (self.h.read("/etc/mag-stack/hardware.json"), self.h.read("/usr/local/lib/mag-models/models.json")))
        self.flag("install", False)
        self.migrate("configure", "--backend", "hip", "--count", "3", fails="nichts geändert")
        self.assertEqual(plan, self.h.read("/etc/mag-stack/hardware.json"))

    def teacher(self):
        jobs = self.h.root / "var/lib/kern-lehrer/jobs"
        jid = "11111111-2222-3333-4444-555555555555"
        (jobs / jid).mkdir()
        (jobs / "current.json").write_text(json.dumps({"id": jid}))
        (jobs / jid / "job.json").write_text(json.dumps({"config":{"task":"stand","iterations":10000,"seed":1,"envs":1},"public": {
            "id": jid, "state": "stopped", "interrupted": True, "build": "original"}}))
        import struct
        sections = [b'KERNPPO3', b'physics', b'', b'onnx', b'{"iteration":6500}']
        (jobs / jid / "learner.ckpt").write_bytes(struct.pack('<Ii', 0x4b4c4e33, 6500) +
            b''.join(struct.pack('<Q', len(v)) + v for v in sections))
        (jobs / jid / "workers.json").write_text('{"workers":56}')
        binary = self.h.root / "opt/kern-lehrer-dienst/build-hip"
        binary.mkdir(parents=True)
        (binary / "kern_lehrer").write_text("fixture")
        (binary / "kern_lehrer").chmod(0o755)
        (binary / "BUILD").write_text("original")
        return jobs / jid

    def test_uncorrected_ecc_blocks_prepare(self):
        ue = self.h.root / "sys/devices/system/edac/mc/mc0/ue_count"
        ue.parent.mkdir(parents=True, exist_ok=True)
        ue.write_text("1")
        self.migrate("prepare", "--yes", fails="Hardwareprüfung des bisherigen")
        self.assertFalse(self.h.exists("/etc/mag-stack/hardware-hold"))
        self.assertFalse(self.h.exists("/etc/mag-stack/kern-hold"))

    def test_one_m10_two_boots_and_separate_teacher_unlock(self):
        self.flag("space")
        self.migrate("check", "--local-only", fails="nur 5 GB frei")
        self.flag("space", False)
        self.teacher()
        self.flag("target")
        h = self.h
        timer = h.root / "fake/active/mag-lehrer-update.timer"
        timer.touch()
        self.migrate("prepare", "--yes", fails="Update-Timer aktiv")
        self.assertTrue(timer.exists())
        timer.unlink()
        self.migrate("prepare", "--yes")
        self.assertFalse(timer.exists())
        self.assertTrue(h.exists("/fake/autostart-disabled"))
        self.assertTrue(h.exists("/etc/systemd/system.control/mag-lehrer-update.service.d/95-mag-move.conf"))
        self.migrate("kern", "--yes", fails="angehalten")
        h.new_board(nvidia=False, m10=1, nvme=1)
        self.assertIn("4 von 4", self.migrate("preflight"))
        self.migrate("drivers", "--yes")
        h.boot(3)
        h.driver()
        self.assertIn("4 von 4", self.migrate("preflight"))
        self.migrate("memory","--passed","--yes")
        self.migrate("runtime")
        self.migrate("configure")
        self.migrate("start")
        self.assertFalse(h.exists("/fake/autostart-disabled"))
        self.assertTrue(h.exists("/etc/mag-stack/kern-hold"))
        self.migrate("kern", "--yes", fails="erst accept")
        self.assertIn("Kern-Kopie", self.migrate("accept"))
        (h.root / "proc/sys/kernel/random/boot_id").write_text("another-boot")
        self.migrate("kern", "--yes", fails="erst accept auf dem aktuellen Boot")
        self.migrate("accept",fails="neu gestartet")
        (h.root/"proc/sys/kernel/random/boot_id").write_text("boot-3")
        self.migrate("accept")
        sums = h.root / "var/lib/mag-hardware/before/recovery.sha256"
        saved = sums.read_bytes()
        sums.unlink()
        self.migrate("kern", "--yes", fails="Kern-Kopie fehlt")
        self.assertTrue(h.exists("/etc/mag-stack/kern-hold"))
        sums.write_bytes(saved)
        self.migrate("accept")
        self.migrate("kern", "--yes")
        self.assertFalse(h.exists("/etc/mag-stack/kern-hold"))
        self.assertFalse(timer.exists())
        self.migrate("updates", "--yes", fails="Fortsetzung")
        job = next((h.root/"var/lib/kern-lehrer/jobs").glob("*/job.json"))
        meta = json.loads(job.read_text())
        meta["public"].update(state="done",interrupted=False)
        job.write_text(json.dumps(meta))
        ckpt = job.with_name("learner.ckpt")
        ckpt.write_bytes(ckpt.read_bytes().replace((6500).to_bytes(4,"little"),(6501).to_bytes(4,"little")).replace(b"6500",b"6501"))
        self.migrate("updates", "--yes")
        self.assertFalse(timer.exists())
        self.assertNotIn("systemctl stop mag-lehrer.service", self.calls())

    def test_bad_checkpoint_and_worker_change_block_the_move(self):
        job = self.teacher()
        saved = (job / "learner.ckpt").read_bytes()
        (job / "learner.ckpt").write_bytes(saved[:-1])
        self.migrate("backup", "--local-only", fails="Kern-Stand prüfen")
        (job / "learner.ckpt").write_bytes(saved)
        (job / "workers.json").write_text('{"workers":96}')
        self.migrate("backup", "--local-only")
        self.migrate("hold", "--yes", fails="Kern-Stand prüfen")
        self.assertTrue(self.h.exists("/etc/mag-stack/kern-hold"))

    def test_busy_or_damaged_teacher_is_never_restarted(self):
        job = self.teacher()
        active = self.h.root / "fake/active/mag-lehrer.service"
        active.touch()
        self.migrate("backup", "--local-only", fails="aktiv oder unbekannt")
        self.assertTrue(active.exists())
        active.unlink()
        self.migrate("backup", "--local-only")
        (job / "learner.ckpt").write_bytes(b"bad")
        self.migrate("hold", "--yes", fails="weicht")
        self.assertTrue(self.h.exists("/etc/mag-stack/kern-hold"))
        self.assertNotIn("systemctl stop mag-lehrer.service", self.calls())

    def test_vm_failure_and_model_cpuset_restore(self):
        conf = self.h.root / "etc/systemd/system/mag-model@lena.service.d/20-cpu-numa.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text("original")
        self.flag("virsh")
        self.migrate("backup", "--local-only", fails="failure: virsh")
        self.flag("virsh", False)
        self.migrate("backup", "--local-only")
        self.migrate("hold", "--yes")
        conf.write_text("changed")
        self.run_("rollback.sh", "old", "--yes")
        self.assertEqual(conf.read_text(), "original")
        self.assertFalse(self.h.exists("/fake/autostart-disabled"))

    def test_bad_hardware_stops_before_anything_is_activated(self):
        self.to_the_new_board(mi50=2, ram=256, nvme=0)
        out = self.migrate("preflight", fails="Nicht abgenommen")
        for name in ("MI50: 2 von 3", "FAIL  Arbeitsspeicher", "FAIL  NVMe"):
            self.assertIn(name, out)
        self.migrate("configure", fails="preflight")
        self.assertFalse(self.h.exists("/etc/mag-stack/hardware.json"))
        self.assertTrue(self.h.exists("/etc/mag-stack/hardware-hold"))

    def test_fewer_cards_on_purpose(self):
        self.to_the_new_board(m10=2)
        self.migrate("preflight", "--m10", "16", fails="8 von 16")
        self.migrate("preflight", "--m10", "8")
        self.migrate("drivers", "--yes")
        self.h.boot(3)
        self.h.driver()
        self.migrate("runtime", fails="preflight")
        self.migrate("preflight", "--m10", "8")
        self.migrate("memory","--passed","--yes")
        self.flag("card-cuda")
        self.migrate("runtime", fails="Speichertest nicht bestanden")
        self.flag("card-cuda", False)
        self.migrate("memory","--passed","--yes")
        self.migrate("runtime")
        self.migrate("configure", "--backend", "cuda", "--count", "8", "--context", "128k")
        self.migrate("start")

    def test_a_card_that_vanishes_stops_the_start(self):
        self.ready_to_configure()
        self.migrate("configure", "--backend", "hip", "--context", "128k")
        pci = json.loads(self.h.read("/etc/mag-stack/hardware.json"))["model"]["devices"][0]
        (self.h.root / "sys/bus/pci/devices" / pci).unlink()
        self.migrate("start", fails=f"{pci}: fehlt")
        self.assertTrue(self.h.exists("/etc/mag-stack/hardware-hold"))
        self.assertFalse((self.h.root / "fake/active/mag-modeld.service").exists())

    def test_nothing_starts_without_a_backup_or_beside_a_training(self):
        self.flag("target")
        self.migrate("check", fails="kein Sicherungsziel")
        self.migrate("backup", fails="kein Ziel")
        self.flag("target", False)
        self.flag("snapshot")
        self.migrate("backup", fails="0 von 3 Kern-Dateien")
        self.flag("snapshot", False)
        self.migrate("hold", "--yes", fails="erst migrate.sh backup")
        self.migrate("backup")
        marker = self.h.root / "run/mag-lehrer-exclusive.json"
        marker.write_text("{}")
        for args in (("check",), ("backup",), ("hold", "--yes")):
            self.migrate(*args, fails="Kern-Training")
        marker.unlink()
        job = self.h.root / "var/lib/mag-idol/jobs/1/status.json"
        job.parent.mkdir(parents=True)
        job.write_text('{"state": "running"}')
        self.migrate("hold", "--yes", fails="ein Auftrag geht vor")

    def test_without_a_backup_disk_the_way_there_and_back(self):
        h, before, manifest = self.h, self.data(), self.h.read("/usr/local/lib/mag-models/models.json")
        self.flag("target")  # no other disk
        self.migrate("check", fails="kein Sicherungsziel")
        out = self.migrate("check", "--local-only")
        self.assertIn("backup --local-only", out)
        self.assertEqual(out.count("nicht abgesichert"), 1)
        self.migrate("backup", fails="kein Ziel")
        self.assertFalse(h.exists("/var/lib/mag-hardware/before"))
        self.migrate("hold", "--yes", fails="backup --local-only")
        self.calls(clear=True)
        out = self.migrate("backup", "--local-only")
        self.assertEqual(len([line for line in out.splitlines() if "Defekt der SSD" in line and "nicht abgesichert" in line]), 1)
        calls = self.calls()
        self.assertNotIn("ops-backup-system", calls)
        self.assertNotIn("restic", calls)
        self.assertFalse(h.exists("/var/lib/mag-backup/system-status.json"))
        b = "/var/lib/mag-hardware/before/"
        for name in ("hardware.json", "files/usr/local/lib/mag-models/models.json", "files/etc/fstab", "files/etc/netplan/50-cloud-init.yaml",
                     "packages.txt", "nvidia-packages.txt", "magbot-agent1.xml", "runtime-bin/llama-server", "local-only"):
            self.assertTrue(h.exists(b + name), name)
        self.assertFalse(h.exists(b + "kern.sha256"))
        self.assertIn("nvidia-driver-595-open", h.read(b + "nvidia-packages.txt"))
        self.assertIn("nur lokal", self.migrate("status"))
        self.migrate("hold", "--yes")
        self.assertFalse(list((h.root / "fake/active").glob("mag-model*")))
        h.new_board(nvidia=False)
        self.migrate("backup", "--local-only", fails="schon die neue Hardware")
        self.migrate("preflight")
        self.migrate("drivers", "--yes")
        h.boot(3)
        h.driver()
        self.migrate("preflight")
        self.migrate("memory","--passed","--yes")
        self.migrate("runtime")
        self.migrate("configure")
        self.migrate("start")
        out = self.migrate("accept")
        self.assertNotIn("FAIL", out)
        self.assertIn("OPEN  Kern-Daten: keine Prüfsummen von vorher", out)
        self.assertIn("OPEN  Ohne Sicherung", out)
        self.assertIn("erledigt  accept", self.migrate("status"))
        self.migrate("configure", "--backend", "hip", "--context", "128k")
        self.migrate("start")
        self.run_("rollback.sh", "last")
        self.assertIn("Backend cpu, 4 Plätze zu 65536", self.migrate("accept"))
        self.assertEqual(self.data(), before)
        self.run_("rollback.sh", "old", "--yes")
        h.new_board(4, name="xeon", m10=1, nvidia=False, nvme=0)
        self.migrate("release")
        self.assertEqual(json.loads(h.read("/usr/local/lib/mag-models/models.json")), json.loads(manifest))
        self.assertFalse(h.exists("/etc/mag-stack/hardware.json"))
        self.assertIn("built on the Xeon", h.runtime().read_text())
        self.assertEqual(sorted(h.read("/fake/packages").split()), sorted(OLD))
        self.assertTrue((h.root / "fake/active/mag-model@lena.service").exists())
        self.assertEqual(self.data(), before)
        self.assertNotIn("ops-backup-system", self.calls())

    def test_rollback_old_on_the_xeon_after_local_only(self):
        h, manifest = self.h, self.h.read("/usr/local/lib/mag-models/models.json")
        self.flag("target")
        self.run_("rollback.sh", "old", "--yes", fails="lief nie")
        self.migrate("backup", "--local-only")
        self.migrate("hold", "--yes")
        self.assertIn("wie vor dem Umbau", self.run_("rollback.sh", "old", "--yes"))
        self.assertEqual(json.loads(h.read("/usr/local/lib/mag-models/models.json")), json.loads(manifest))
        self.assertFalse(h.exists("/etc/mag-stack/hardware-hold"))
        self.assertTrue((h.root / "fake/active/mag-model@lena.service").exists())

    def test_local_only_keeps_every_other_guard(self):
        self.flag("target")
        self.migrate("hold", "--local-only", "--yes", fails="nur für check und backup")
        marker = self.h.root / "run/mag-lehrer-exclusive.json"
        marker.write_text("{}")
        self.migrate("check", "--local-only", fails="Kern-Training")
        self.migrate("backup", "--local-only", fails="Kern-Training")
        marker.unlink()
        self.migrate("backup", "--local-only")
        marker.write_text("{}")
        self.migrate("hold", "--yes", fails="Kern-Training")
        marker.unlink()
        job = self.h.root / "var/lib/mag-idol/jobs/1/status.json"
        job.parent.mkdir(parents=True)
        job.write_text('{"state": "queued"}')
        self.migrate("check", "--local-only", fails="Idol rechnet")
        self.migrate("hold", "--yes", fails="ein Auftrag geht vor")
        job.unlink()
        self.migrate("hold", fails="--yes")
        self.flag("vm-stays")
        self.migrate("hold", "--yes", fails="VMs laufen noch")
        self.flag("vm-stays", False)
        self.flag("managed-save")
        self.migrate("hold", "--yes", fails="eingefrorene VM-Zustände")
        self.flag("managed-save", False)
        self.migrate("hold", "--yes")
        self.assertNotIn("ops-backup-system", self.calls())

    def test_a_full_backup_without_a_disk_still_fails_after_local_only(self):
        self.flag("target")
        self.migrate("backup", "--local-only")
        self.migrate("backup", fails="kein Ziel")
        self.assertTrue(self.h.exists("/var/lib/mag-hardware/before/local-only"))
        self.flag("target", False)
        self.migrate("backup")
        self.assertFalse(self.h.exists("/var/lib/mag-hardware/before/local-only"))
        self.assertTrue(self.h.exists("/var/lib/mag-hardware/before/kern.sha256"))
        self.assertNotIn("nur lokal", self.migrate("status"))

    def test_a_driver_change_that_removes_more_is_refused(self):
        self.to_the_new_board()
        self.migrate("preflight")
        self.flag("apt-removes-more")
        self.migrate("drivers", "--yes", fails="openssh-server")
        self.assertIn("nvidia-driver-595-open", self.h.read("/fake/packages"))

    def test_hold_can_be_undone_without_a_conversion(self):
        self.migrate("backup")
        self.migrate("hold", "--yes")
        self.migrate("release")
        self.assertTrue((self.h.root / "fake/active/mag-model@lena.service").exists())
        self.assertFalse(list((self.h.root / "etc/systemd/system.control").rglob("*.conf")))

    def test_the_new_board_died_and_the_disk_is_back(self):
        h, manifest = self.h, self.h.read("/usr/local/lib/mag-models/models.json")
        self.ready_to_configure()
        self.migrate("configure", "--backend", "hip", "--context", "128k")
        self.migrate("start")
        h.new_board(5, name="xeon", m10=1, nvidia=False, nvme=0)
        self.migrate("start", fails="anderer Prozessor")
        self.assertIn("wie vor dem Umbau", self.run_("rollback.sh", "old", "--yes"))
        self.assertEqual(json.loads(h.read("/usr/local/lib/mag-models/models.json")), json.loads(manifest))
        self.assertEqual(json.loads(h.read("/run/mag-models/status.json"))["bots"]["lena"]["backend"], "cpu")
        self.assertIn("built on the Xeon", h.runtime().read_text())
        self.run_("rollback.sh", "old", "--yes")  # once more changes nothing
        self.assertTrue((h.root / "fake/active/mag-model@lena.service").exists())

    def test_the_state_before_is_never_overwritten_by_the_new_hardware(self):
        self.to_the_new_board()
        was = self.h.read("/var/lib/mag-hardware/before/hardware.json")
        self.migrate("backup", fails="schon die neue Hardware")
        self.migrate("release", fails="andere Hardware")
        self.assertEqual(was, self.h.read("/var/lib/mag-hardware/before/hardware.json"))

    def test_a_model_that_was_switched_off_stays_off(self):
        self.h.tool("mag-modeld", "ctl", "lena", "stop")
        self.ready_to_configure()
        self.migrate("configure")
        self.assertIn("bleibt es", self.migrate("start"))
        self.assertTrue((self.h.root / "fake/off").exists())

    def test_the_benchmark_gives_the_bots_their_model_back(self):
        self.ready_to_configure()
        self.migrate("configure")
        self.migrate("start")
        self.migrate("bench", "smoke", fails="--yes")
        self.calls(clear=True)
        # Refused (three cards, two are Kern's): everything runs again all the same.
        self.migrate("bench", "--yes", "smoke", "--config", "hip:3", "--out", str(self.h.root / "bench"), fails="freie MI50")
        calls = self.calls()
        self.assertLess(calls.index("mag-modeld ctl lena stop"), calls.index("mag-modeld ctl lena start"))
        for unit in ("mag-model@lena", "mag-idol", "mag-h3d"):
            self.assertTrue((self.h.root / f"fake/active/{unit}.service").exists(), unit)

    def test_a_made_up_root_never_uses_the_real_tools(self):
        (self.h.root / "bin/systemctl").unlink()
        self.migrate("status", fails="ohne eigene Attrappen")


if __name__ == "__main__":
    unittest.main()
