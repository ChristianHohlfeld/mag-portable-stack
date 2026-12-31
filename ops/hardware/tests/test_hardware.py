#!/usr/bin/env python3
"""The hardware plan on made-up machines: today's Xeon, the EPYC with every
set of cards, broken cards, the launcher, the units, the benchmark. Nothing
here runs on a card and nothing is a measurement."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from machine import GIB, REPO, REV, Machine  # noqa: E402

HW = str(REPO / "ops/hardware/mag_hw.py")


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mag-hw-")
        self.addCleanup(self.tmp.cleanup)

    def machine(self, *a, **k):
        root = pathlib.Path(self.tmp.name) / f"m{len(os.listdir(self.tmp.name))}"
        return Machine(root, *a, **k)

    def hw(self, m, *args, fails=None, stdin=None):
        r = subprocess.run([sys.executable, "-I", HW, *args], env=m.env(), capture_output=True, text=True, input=stdin)
        if fails is None:
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            return r.stdout
        self.assertEqual(r.returncode, fails, r.stderr + r.stdout)
        return r.stderr + r.stdout

    def plan(self, m, *args):
        return json.loads(self.hw(m, "plan", *args))


class Planning(Case):
    def test_the_xeon_keeps_todays_layout(self):
        p = self.plan(self.machine("xeon", m10=1, nvidia=False, nvme=0))
        self.assertEqual(p["cpu"], {"model": "14-27", "model_nodes": "1", "service": "28-55", "background": "28-41", "background_nodes": "0"})
        self.assertEqual((p["model"]["backend"], p["model"]["slots"], p["model"]["ctx"], p["model"]["ctx_per_slot"]), ("cpu", 4, 262144, None))
        spec = json.loads((REPO / "ops/models/models.json").read_text())["bots"]["lena"]
        m = self.machine("xeon", m10=0, nvme=0)
        self.hw(m, "plan", "--write")
        self.assertEqual(json.loads(self.hw(m, "overlay", stdin=json.dumps(spec))), spec)

    def test_the_epyc_cpu_in_every_numa_setting(self):
        p = self.plan(self.machine())
        self.assertEqual(p["cpu"], {"model": "0-31", "model_nodes": "0", "service": "32-47,80-95", "background": "40-47,88-95", "background_nodes": "0"})
        self.assertEqual(p["model"]["threads"], 32)
        p = self.plan(self.machine(nodes=4))
        self.assertEqual((p["cpu"]["model_nodes"], p["cpu"]["background_nodes"]), ("0-3", "3"))
        p = self.plan(self.machine(), "--service-cores", "8")
        self.assertEqual((p["cpu"]["model"], p["cpu"]["service"]), ("0-39", "40-47,88-95"))

    def test_model_and_services_never_share_a_core(self):
        sys.path.insert(0, str(REPO / "ops/hardware"))
        import mag_hw
        for kind, nodes in (("xeon", 2), ("epyc", 1), ("epyc", 2), ("epyc", 4)):
            c = self.plan(self.machine(kind, nodes=nodes))["cpu"]
            size = 28 if kind == "xeon" else 48
            model, service = set(mag_hw.cpulist(c["model"])), set(mag_hw.cpulist(c["service"]))
            self.assertFalse(model & service)
            if kind == "epyc":
                self.assertFalse({x + size for x in model} & service)
            self.assertLessEqual(set(mag_hw.cpulist(c["background"])), service)

    def test_three_and_four_mi50(self):
        m = self.machine(mi50=3)
        p = self.plan(m, "--backend", "hip", "--context", "128k")
        self.assertEqual((len(p["model"]["devices"]), len(p["kern"]), p["model"]["devices"][0] in p["kern"]), (1, 2, False))
        self.assertEqual(p["idol"], p["kern"])
        self.assertIn("2 freie MI50 verlangt", self.hw(m, "plan", "--backend", "hip", "--count", "2", fails=78))
        self.assertIn("nichts gekürzt", self.hw(m, "plan", "--backend", "hip", "--context", "256k", fails=78))
        m = self.machine(mi50=4)
        p = self.plan(m, "--backend", "hip", "--context", "256k")
        self.assertEqual((len(p["model"]["devices"]), p["model"]["ctx_per_slot"], p["model"]["ctx"]), (2, 278528, 1114112))
        self.assertFalse(set(p["model"]["devices"]) & set(p["kern"]))

    def test_sixteen_m10_chips(self):
        m = self.machine()
        p = self.plan(m, "--backend", "cuda", "--context", "128k")
        self.assertEqual((len(p["model"]["devices"]), p["expect"]["m10"]), (8, 16))
        self.assertEqual(len(self.plan(m, "--backend", "cuda", "--count", "16", "--context", "256k")["model"]["devices"]), 16)
        self.assertIn("ganze Karten", self.hw(m, "plan", "--backend", "cuda", "--count", "6", fails=78))
        self.assertEqual(len(p["idol"]), 3)  # the MI50 stay Idol's and Kern's

    def test_context_is_what_a_bot_may_use_and_never_shrinks(self):
        m = self.machine()
        for text, usable, slot in (("128k", 131072, 147456), ("256k", 262144, 278528)):
            p = self.plan(m, "--context", text)["model"]
            self.assertEqual((p["usable_per_bot"], p["ctx_per_slot"], p["ctx"]), (usable, slot, slot * 4))
        self.assertIn("höchstens möglich: 1032192", self.hw(m, "plan", "--context", "2000k", fails=78))
        self.hw(m, "plan", "--context", "128k", "--write")
        self.assertIn("MAG_ROOM_CTX_TOKENS=131072\n", m.path("/etc/mag-stack/hardware.env").read_text())

    def test_no_card_never_means_the_cpu(self):
        m = self.machine(mi50=0, m10=0)
        for backend in ("hip", "cuda"):
            self.assertIn("nicht auf die CPU ausgewichen", self.hw(m, "plan", "--backend", backend, fails=78))
        self.assertFalse(m.path("/etc/mag-stack/hardware.json").exists())

    def test_broken_cards_are_named_and_left_out(self):
        m = self.machine(mi50=1, m10=1)
        small, dead = m.mi50(vram=16), m.mi50(driver="")
        chips = m.m10(chips=3)
        m.driver_state()
        gpus = {g["pci"]: g for g in json.loads(self.hw(m, "detect"))["gpus"]}
        self.assertIn("16.0 GiB", gpus[small]["why"])
        self.assertIn("amdgpu nicht gebunden", gpus[dead]["why"])
        p = self.plan(m, "--backend", "cuda", "--count", "4")
        self.assertFalse(set(p["model"]["devices"]) & set(chips))
        self.assertIn("nur 3 von 4 Chips", self.hw(m, "check", fails=1))
        self.assertIn("freie MI50 verlangt", self.hw(m, "plan", "--backend", "hip", fails=78))

    def test_memory_other_services_hold_on_a_card_counts(self):
        m = self.machine(m10=0)
        m.put("/sys/class/kfd/kfd/proc/77/vram_1002", 4 * GIB)
        m.put("/proc/77/cgroup", "0::/user.slice/s23-vision-model.service")
        self.assertIn("fremder Dienst 4.0 GiB", self.hw(m, "plan", "--backend", "hip", "--context", "128k", fails=78))
        m.put("/proc/77/cgroup", "0::/system.slice/mag-h3d.service")
        self.plan(m, "--backend", "hip", "--context", "128k")

    def test_a_plan_for_other_slots_is_refused(self):
        m = self.machine()
        self.hw(m, "plan", "--write")
        spec = dict(m.manifest["bots"]["lena"], slots=1)
        self.assertIn("4 Plätze", self.hw(m, "overlay", stdin=json.dumps(spec), fails=78))


class Checking(Case):
    def test_a_good_epyc_passes_and_says_what_nobody_can_measure(self):
        out = self.hw(self.machine(), "check")
        self.assertTrue(out.startswith("FIXTURE"))
        self.assertIn(" 0 FAIL", out)
        for name in ("Netzteil", "Kühlung", "Steckplätze", "BIOS", "Arbeitsspeicher", "Leistung"):
            self.assertIn(f"OPEN  {name}", out)

    def test_every_shortage_is_found_before_anything_starts(self):
        def fails(change, **k):
            m = self.machine(**k)
            change(m)
            m.driver_state(*([m.version] if hasattr(m, "version") else []))
            return self.hw(m, "check", "--m10", "16", fails=1)
        self.assertIn("FAIL  Arbeitsspeicher", fails(lambda m: None, ram=256))
        self.assertIn("FAIL  MI50: 2 von 3", fails(lambda m: None, mi50=2))
        self.assertIn("FAIL  M10-Chips: 12 von 16", fails(lambda m: None, m10=3))
        self.assertIn("FAIL  NVMe", fails(lambda m: None, nvme=0))
        self.assertIn("FAIL  KVM", fails(lambda m: m.path("/dev/kvm").unlink()))
        self.assertIn("x4 (Steckplatz x4", fails(lambda m: m.mi50(width=4)))
        self.assertIn("FAIL  Temperatur", fails(lambda m: m.mi50(temp=95)))
        self.assertIn("FAIL  ECC-Fehler", fails(lambda m: m.put("/sys/devices/system/edac/mc/mc0/ue_count", 1)))
        self.assertIn("FAIL  NVIDIA-Treiber", fails(lambda m: setattr(m, "version", "595.71.05")))
        self.assertIn("FAIL  Kern", fails(lambda m: m.put("/run/mag-lehrer-exclusive.json", "{}")))
        out = self.hw(self.machine("xeon"), "check", fails=1)
        self.assertIn("FAIL  Prozessor", out)

    def test_host_inventory(self):
        m = self.machine(m10=1, nvme=1, ram=384)
        m.put("/proc/meminfo", f"MemTotal: {378 * 1024 * 1024} kB")
        self.assertIn(" 0 FAIL", self.hw(m, "check"))
        self.assertIn("FAIL  Arbeitsspeicher", self.hw(m, "check", "--ram-gib", "512", fails=1))

    def slots(self, filled, mib=8192, **k):
        """The MZ32-AR0's sixteen slots, DIMM_P0_A0 to DIMM_P0_H1, with modules in the named ones."""
        m = self.machine(mi50=0, m10=0, nvme=1, **k)
        for ch in "ABCDEFGH":
            for n in "01":
                m.dimm(ch + n, mib if ch + n in filled else 0)
        m.put("/proc/meminfo", f"MemTotal: {len(filled) * mib * 1024} kB")
        return m

    def ram(self, m, *args, fails=None):
        gib = sum(int.from_bytes(p.read_bytes()[28:32], "little") for p in m.path("/sys/firmware/dmi/entries").glob("17-*/raw")) // 1024
        out = self.hw(m, "check", "--profile", "epyc", "--mi50", "0", "--m10", "0", "--nvme", "1", "--ram-gib", str(gib), *args, fails=fails)
        return next(line for line in out.splitlines() if "RAM-Kan" in line)

    def test_the_boards_own_slot_names(self):
        # Twelve modules as they are moved: every channel, four of them twice.
        twelve = [ch + "1" for ch in "ABCDEFGH"] + [ch + "0" for ch in "ABCD"]
        line = self.ram(self.slots(twelve, 32768))
        self.assertIn("ok", line)
        self.assertIn("A0, A1, B0, B1, C0, C1, D0, D1, E1, F1, G1, H1", line)
        self.plan(self.slots(twelve, 32768))
        # Slot 0 alone is a module in that channel like slot 1 alone.
        self.assertIn("ok", self.ram(self.slots([ch + "0" for ch in "ABCDEFGH"])))
        # Two slots of one channel are two modules and one channel.
        line = self.ram(self.slots(["A0", "A1"]), fails=1)
        self.assertIn("FAIL", line)
        self.assertIn("belegt: A0, A1.", line)
        self.assertIn("nicht nachweisbar: B, C, D, E, F, G, H", line)
        m = self.slots(["A0", "A1"])
        self.assertIn("nicht nachweisbar: B, C", self.hw(m, "plan", fails=78))

    def test_the_test_bench_names_its_slots(self):
        bench = ["H1", "C1", "G1", "D1"]
        self.assertIn("ok", self.ram(self.slots(bench), "--ram-slots", "H1,C1,G1,D1"))
        # The other slot of the same channel is not the one that was asked for.
        line = self.ram(self.slots(["H0", "C1", "G1", "D1"]), "--ram-slots", "H1,C1,G1,D1", fails=1)
        self.assertIn("belegt: C1, D1, G1, H0.", line)
        self.assertIn("nicht nachweisbar: H1", line)
        self.assertIn("ok", self.ram(self.slots(["H0", "C1", "G1", "D1"]), "--ram-slots", "H0,C1,G1,D1"))
        self.assertIn("RAM-Steckpl", self.hw(self.slots(bench), "check", "--profile", "epyc", "--ram-slots", "H3,C1", fails=78))

    def test_a_module_in_an_unnamed_slot_stops(self):
        for name, why in (("DIMM_P0_A3", "ohne eindeutige"), ("DIMM 7", "ohne eindeutige"), ("DIMM_P0_B1", "Doppelte DIMM-Bezeichnung B1")):
            m = self.slots([ch + "1" for ch in "ABCDEFGH"])
            raw = m.path("/sys/firmware/dmi/entries/17-0/raw")
            data = bytearray(raw.read_bytes()[:32])
            data[12:14] = (8192).to_bytes(2, "little")
            raw.write_bytes(bytes(data) + name.encode() + b"\0\0")
            with self.subTest(name=name):
                self.assertIn(why, self.ram(m, fails=1))
                self.assertIn(why, self.hw(m, "plan", fails=78))

    def test_before_the_driver_the_m10_are_counted_on_the_bus(self):
        m = self.machine(nvidia=False)
        self.assertIn("nicht gebunden", self.hw(m, "check", fails=1))
        self.assertIn("16 von 16 am Bus", self.hw(m, "check", "--bus-only", "--m10", "16"))


class Boot(Case):
    def test_cards_as_planned(self):
        m = self.machine()
        self.hw(m, "plan", "--backend", "hip", "--context", "128k", "--write")
        self.hw(m, "boot")
        self.assertTrue(json.loads(m.path("/run/mag-hw/status.json").read_text())["ok"])
        env = dict(line.split("=", 1) for line in m.path("/run/mag-hw/idol.env").read_text().splitlines())
        self.assertEqual((env["ROCR_VISIBLE_DEVICES"].count("GPU-"), env["HIP_VISIBLE_DEVICES"], env["MAG_H3_CARDS"]), (2, "0,1", "0,1"))

    def test_a_lost_or_swapped_card_and_another_host_are_seen(self):
        m = self.machine(m10=0)
        self.hw(m, "plan", "--write")
        plan = json.loads(m.path("/etc/mag-stack/hardware.json").read_text())
        other = self.machine(mi50=2, m10=0)
        other.put("/etc/mag-stack/hardware.json", json.dumps(plan))
        out = self.hw(other, "boot", fails=1)
        self.assertIn("fehlt", out)
        plan["uuid"][plan["idol"][0]] = "GPU-0000000000000001"
        m.put("/etc/mag-stack/hardware.json", json.dumps(plan))
        self.assertIn("andere Karte", self.hw(m, "boot", fails=1))
        xeon = self.machine("xeon")
        xeon.put("/etc/mag-stack/hardware.json", json.dumps(plan))
        self.assertIn("anderer Prozessor", self.hw(xeon, "boot", fails=1))

    def test_an_epyc_before_its_cards_are_in(self):
        # install.sh --interim: a plan that names no card is as planned, and
        # the cards put in later are a difference until the machine is planned anew.
        m = self.machine(mi50=0, m10=0)
        self.hw(m, "plan", "--write")
        plan = json.loads(m.path("/etc/mag-stack/hardware.json").read_text())
        self.assertEqual((plan["kern"], plan["idol"], plan["expect"]["mi50"], plan["model"]["backend"]), ([], [], 0, "cpu"))
        self.hw(m, "boot")
        self.assertTrue(json.loads(m.path("/run/mag-hw/status.json").read_text())["ok"])
        full = self.machine(m10=0)
        full.put("/etc/mag-stack/hardware.json", json.dumps(plan))
        self.assertIn("MI50: 3 statt 0", self.hw(full, "boot", fails=1))

    def test_without_a_plan_nothing_happens(self):
        m = self.machine("xeon")
        self.assertIn("nichts zu tun", self.hw(m, "boot"))
        self.assertFalse(m.path("/run/mag-hw").exists())


class Launcher(Case):
    """ops/models/run.sh itself, up to the command line of the server."""

    def launch(self, m, fails=None, **more):
        lib = m.path("/usr/local/lib/mag-models")
        conf = json.loads((lib / "models.json").read_text())
        state = pathlib.Path(conf["state_dir"])
        state.mkdir(parents=True, exist_ok=True)
        spec = conf["bots"]["lena"]
        for kind in ("model", "draft"):
            real = m.path(spec[kind]["path"]) if not spec[kind]["path"].startswith(str(m.root)) else pathlib.Path(spec[kind]["path"])
            spec[kind]["path"] = str(real)
            (state / f"lena.{kind}.ok").write_text(f"{real.stat().st_size} {int(real.stat().st_mtime)} x\n")
        (lib / "models.json").write_text(json.dumps(conf))
        if not (lib / "mag_hw.py").exists():
            (lib / "mag_hw.py").symlink_to(HW)
        tools = m.path("/tools")
        tools.mkdir(exist_ok=True)
        (tools / "numactl").write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$FAKE_NUMA"\nwhile [[ $1 == --* ]]; do shift; done\nexec "$@"\n')
        (tools / "numactl").chmod(0o755)
        out, numa = m.path("/argv.json"), m.path("/numa")
        out.unlink(missing_ok=True)
        env = m.env(MAG_MODELS_CONF=str(lib / "models.json"), FAKE_ARGV=str(out), FAKE_NUMA=str(numa), PATH=f"{tools}:{os.environ['PATH']}", **more)
        r = subprocess.run(["bash", str(REPO / "ops/models/run.sh"), "lena"], env=env, capture_output=True, text=True)
        reason = state / "slots/lena/.reason"
        if fails is not None:
            self.assertEqual(r.returncode, 78, r.stderr)
            self.assertFalse(out.exists(), "the server was started all the same")
            self.assertIn(fails, reason.read_text())
            return None
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(reason.exists())
        got = json.loads(out.read_text())
        got["numa"] = [x for x in numa.read_text().splitlines() if x.startswith(("--physcpubind", "--membind", "--interleave"))]
        got["spec"] = spec
        return got

    def configure(self, m, *args):
        self.hw(m, "plan", "--write", *args)
        lib = m.path("/usr/local/lib/mag-models/models.json")
        conf = json.loads(lib.read_text())
        conf["bots"]["lena"] = json.loads(self.hw(m, "overlay", stdin=json.dumps(conf["bots"]["lena"])))
        lib.write_text(json.dumps(conf))

    def test_the_xeon_command_line_is_the_one_of_today(self):
        m = self.machine("xeon")
        got = self.launch(m)
        spec, state = got["spec"], m.manifest["state_dir"]
        # Word for word what main 3152a7ab starts.
        self.assertEqual(got["argv"], [
            "--model", spec["model"]["path"], "--alias", "lena", "--host", "127.0.0.1", "--port", "8191",
            "--ctx-size", "262144", "--parallel", "4", "--kv-unified", "--threads", "14", "--threads-batch", "14", "--numa", "numactl",
            "--load-mode", "mlock", "--lazy-mode", "off", "--device", "none", "--n-gpu-layers", "0",
            "--jinja", "--reasoning-format", "auto", "--cache-ram", "0", "--batch-size", "512", "--ubatch-size", "512",
            "--temp", "1.0", "--top-p", "0.95", "--spec-type", "draft-mtp", "--spec-draft-n-max", "3", "--spec-draft-p-min", "0.75",
            "--spec-draft-model", spec["draft"]["path"], "--slots", "--slot-save-path", state + "/slots/lena", "--no-ui"])
        self.assertEqual(got["numa"], ["--physcpubind=14-27", "--membind=1"])
        self.assertEqual(got["env"], {})

    def test_four_slots_and_everything_else_stay_on_every_backend(self):
        for args, bin_, env, count in ((("--context", "128k"), f"{REV}/bin", None, 0),
                                       (("--backend", "hip", "--context", "128k"), f"{REV}/hip/bin", "ROCR_VISIBLE_DEVICES", 1),
                                       (("--backend", "cuda", "--count", "16", "--context", "256k"), f"{REV}/cuda/bin", "CUDA_VISIBLE_DEVICES", 16)):
            m = self.machine()
            self.configure(m, *args)
            got = self.launch(m)
            a = got["argv"]
            self.assertIn(bin_, got["bin"].replace("//", "/"))
            for pair in (("--parallel", "4"), ("--slot-save-path", m.manifest["state_dir"] + "/slots/lena"), ("--spec-type", "draft-mtp"),
                         ("--cache-ram", "0"), ("--kv-unified-per-slot", "278528" if "256k" in args else "147456")):
                self.assertEqual(a[a.index(pair[0]) + 1], pair[1])
            self.assertIn("--kv-unified", a)
            self.assertNotIn("--cache-reuse", a)
            self.assertNotIn("--ctx-checkpoints", a)  # the server's default stays
            self.assertEqual(int(a[a.index("--ctx-size") + 1]), 4 * int(a[a.index("--kv-unified-per-slot") + 1]))
            if count:
                self.assertEqual(a[a.index("--n-gpu-layers") + 1], "all")
                self.assertEqual(a[a.index("--fit") + 1], "off")
                self.assertEqual(len(a[a.index("--device") + 1].split(",")), count)
                self.assertEqual(got["env"][env].count("GPU-"), count)
            else:
                self.assertEqual(a[a.index("--device") + 1], "none")
        self.assertEqual(got["env"]["CUDA_DEVICE_ORDER"], "PCI_BUS_ID")

    def test_nodes_of_one_socket_are_interleaved(self):
        m = self.machine(nodes=4)
        self.configure(m)
        self.assertEqual(self.launch(m)["numa"], ["--physcpubind=0-31", "--interleave=0-3"])

    def test_a_missing_card_ends_the_start_and_never_falls_back(self):
        m = self.machine()
        self.configure(m, "--backend", "hip", "--context", "128k")
        self.launch(m, fails="sieht ROCm0 nicht", FAKE_BLIND="1")
        pci = json.loads(m.path("/etc/mag-stack/hardware.json").read_text())["model"]["devices"][0]
        m.path(f"/sys/bus/pci/devices/{pci}").unlink()
        self.launch(m, fails=f"Karte {pci} fehlt")
        m = self.machine()
        self.configure(m, "--backend", "cuda", "--count", "8")
        m.path("/proc/driver/nvidia/version").unlink()
        self.launch(m, fails="kein NVIDIA-Treiber geladen")
        m = self.machine()
        self.configure(m, "--backend", "hip")
        (m.path("/home/chris/rt") / REV / "hip/bin/llama-server").unlink()
        self.launch(m, fails="(hip) fehlt")


class Units(Case):
    def test_no_unit_of_the_repository_is_forgotten(self):
        m = self.machine()
        self.hw(m, "plan", "--write")
        units = [sys.executable, "-I", str(REPO / "ops/hardware/units.py")]
        subprocess.run(units + ["apply", "--root", str(m.root)], check=True, stdout=subprocess.DEVNULL)
        control = m.path("/etc/systemd/system.control")
        made = {p.parent.name[:-2]: p.read_text() for p in control.glob("*/80-mag-hardware.conf")}
        for unit in sorted((REPO / "ops").rglob("*.service")):
            lines = [x for x in unit.read_text().splitlines() if not x.startswith("#")]
            if any(x.split("=")[0] in ("CPUAffinity", "AllowedCPUs", "AllowedMemoryNodes", "NUMAMask") for x in lines):
                self.assertIn(unit.name, made)
        for name, text in made.items():
            for old in ("28-55", "28-41", "14-27"):
                self.assertNotIn(old, text, name)
        self.assertIn("hardware.env", made["mag-120.service"])
        before = {p: p.read_text() for p in control.rglob("*.conf")}
        subprocess.run(units + ["apply", "--root", str(m.root)], check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(before, {p: p.read_text() for p in control.rglob("*.conf")})
        (control / "mag-120.service.d/other.conf").write_text("[Service]\n")
        subprocess.run(units + ["remove", "--root", str(m.root)], check=True)
        self.assertEqual([p.name for p in control.rglob("*.conf")], ["other.conf"])

    def test_the_repository_holds_no_plan(self):
        spec = json.loads((REPO / "ops/models/models.json").read_text())["bots"]["lena"]
        self.assertFalse({"placement", "ctx_per_slot"} & set(spec))
        self.assertEqual((spec["slots"], spec["ctx"]), (4, 262144))


class Bench(Case):
    def bench(self, m, *args, code=0, **more):
        out = m.path("/bench")
        for old in out.glob("*.json"):
            old.unlink()
        r = subprocess.run([sys.executable, str(REPO / "ops/hardware/bench.py"), *args, "--out", str(out), "--port", str(self.port()),
                            "--smoke-tokens", "300", "--smoke-write", "8", "--load-timeout", "30"], env=m.env(PATH=f"{self.tools(m)}:{os.environ['PATH']}", **more),
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        results = [json.loads(p.read_text()) for p in sorted(out.glob("*.json"))]
        self.assertTrue(all(x["source"] == "fixture" and x["target"] == "nicht gemessen" for x in results), results)
        self.assertIn("FIXTURE", r.stdout)
        return results[-1], r.stdout

    def port(self):
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def tools(self, m):
        t = m.path("/tools")
        t.mkdir(exist_ok=True)
        (t / "numactl").write_text('#!/bin/bash\nwhile [[ $1 == --* ]]; do shift; done\nexec "$@"\n')
        (t / "numactl").chmod(0o755)
        return t

    def small(self, **k):
        """Its model files are found under the made-up root by launcher and planner alike."""
        m = self.machine(**k)
        lib = m.path("/usr/local/lib/mag-models/models.json")
        conf = json.loads(lib.read_text())
        for kind in ("model", "draft"):
            path = conf["bots"]["lena"][kind]["path"]
            m.path(str(m.path(path))).parent.mkdir(parents=True, exist_ok=True)
            m.path(str(m.path(path))).symlink_to(m.path(path))
            conf["bots"]["lena"][kind]["path"] = str(m.path(path))
        lib.write_text(json.dumps(conf))
        return m

    def test_smoke_and_long_are_two_runs_and_a_fixture_is_never_a_measurement(self):
        m = self.small()
        r, _ = self.bench(m, "smoke", "--config", "cpu", "--context", "128k")
        self.assertTrue(all(c["ok"] for c in r["checks"]) and len(r["checks"]) == 5, r)
        self.assertNotIn("occupied_tokens", r)
        r, out = self.bench(m, "long", "--config", "hip:1", "--context", "128k", "--tokens", "16")
        self.assertGreaterEqual(r["occupied_tokens"], 131072)
        self.assertEqual((r["prompt_tokens"], r["quantisation"], r["offload"]["complete"]), (131072, "Q4_K_M", True))
        for key in ("prefill_tps", "warm_decode_tps", "generated_tokens", "stop_s", "ram_bytes", "peak"):
            self.assertIn(key, r)

    def test_what_does_not_fit_or_is_busy_is_a_result_not_a_smaller_run(self):
        m = self.small()
        self.assertIn("nichts gekürzt", self.bench(m, "long", "--config", "hip:1", "--context", "256k", code=78)[0]["refused"])
        self.assertIn("freie MI50", self.bench(m, "long", "--config", "hip:3", code=78)[0]["refused"])
        self.assertNotIn("refused", self.bench(m, "smoke", "--config", "hip:3", "--with-kern-cards", code=0)[0])
        m.put("/run/mag-lehrer-exclusive.json", "{}")
        self.assertIn("Kern-Training", self.bench(m, "smoke", "--config", "cpu", code=75)[0]["refused"])

    def test_layers_left_on_the_cpu_fail(self):
        r, _ = self.bench(self.small(), "smoke", "--config", "cuda:16", code=1, FAKE_LAYERS="40/54")
        self.assertEqual([c["name"] for c in r["checks"] if not c["ok"]], ["Alles auf den Karten"])


if __name__ == "__main__":
    unittest.main()
