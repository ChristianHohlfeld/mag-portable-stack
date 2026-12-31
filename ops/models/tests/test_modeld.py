#!/usr/bin/env python3
"""mag-modeld contract: a bot starts by itself once its GGUF is complete and
verified, a partial file is "downloading" (never an error), a wrong checksum
is never started and never modified, and control verbs reach systemctl."""
import hashlib, http.server, json, os, pathlib, socket, subprocess, sys, tempfile, threading, time

ROOT = pathlib.Path(__file__).resolve().parents[3]
BIN = pathlib.Path(os.environ.get("MAG_MODELD_BIN", ROOT / "build/mag-modeld"))
# The reference host's sets, whatever plan the machine running the test has.
os.environ["MAG_HARDWARE_ENV"] = "/nonexistent/hardware.env"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(getattr(self.server, "health", 200))
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def test_unit_refresh():
    """Install over the old 20s template with only a manager reload."""
    with tempfile.TemporaryDirectory(prefix="model-units-") as work:
        root = pathlib.Path(work)
        units = root / "units"
        units.mkdir()
        template = units / "mag-model@.service"
        template.write_text("[Service]\nTimeoutStopSec=20s\n")
        systemctl = root / "systemctl"
        systemctl.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$TEST_CALLS"\n')
        systemctl.chmod(0o755)
        calls = root / "calls"
        env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", TEST_CALLS=str(calls),
                   MAG_OWNER=subprocess.check_output(["id", "-un"], text=True).strip(), MAG_HOST_ENV=str(root / "no-host-env"))
        command = ["bash", str(ROOT / "ops/models/install-units.sh"), str(units)]
        subprocess.check_call(command, env=env)
        assert "TimeoutStopSec=5min" in template.read_text()
        assert f"User={env['MAG_OWNER']}" in template.read_text()
        # One model: the repository declares one CPU bot, and only its units
        # and its drop-in are installed.
        bots = json.loads((ROOT / "ops/models/models.json").read_text())["bots"]
        assert list(bots) == ["lena"], bots.keys()
        spec = bots["lena"]
        assert spec["cpus"] == "14-27" and spec["numa"] == 1 and "gpu" not in spec
        dropin = units / "mag-model@lena.service.d/20-cpu-numa.conf"
        assert dropin.read_text() == "[Service]\nCPUAffinity=14-27\nAllowedCPUs=14-27\nAllowedMemoryNodes=1\n"
        installed = sorted(p.name for p in units.iterdir())
        assert installed == ["mag-model-cpu-build.service", "mag-model-fetch@.service",
                             "mag-model@.service", "mag-model@lena.service.d", "mag-modeld.service"], installed
        assert calls.read_text() == "daemon-reload\n"


def test_runtime_build():
    """A binary without this build's profile and a stale build tree cannot satisfy the build."""
    rev = json.loads((ROOT / "ops/models/models.json").read_text())["runtime"]["rev"]
    with tempfile.TemporaryDirectory(prefix="model-runtime-") as work:
        home = pathlib.Path(work)
        src = home / ".local/src/mag-coding-llama.cpp"
        stale = src / "build-mag-models"
        stale.mkdir(parents=True)
        (src / ".git").mkdir()
        (src / "src").mkdir()
        (src / "src/llama-arch.cpp").write_text("LLM_ARCH_NEMOTRON_H_MOE\n")

        def executable(path, script):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/bash\nset -euo pipefail\n" + script)
            path.chmod(0o755)

        bin_dir = home / ".local/mag-coding-rt" / rev / "bin"
        executable(bin_dir / "llama-server", "echo legacy\n")
        (bin_dir / "source-commit").write_text(rev + "\n")
        tools = home / "tools"
        executable(tools / "getent", 'printf "user:x:0:0::%s:/bin/bash\\n" "$TEST_HOME"\n')
        executable(tools / "git", 'if [[ $3 == rev-parse ]]; then echo "$TEST_REV"; fi\n')
        executable(tools / "cmake", r"""printf '%s\n' "$*" >> "$TEST_HOME/cmake.log"
if [[ $1 == --build ]]; then
  mkdir -p "$2/bin"
  printf '#!/bin/bash\necho rebuilt\n' > "$2/bin/llama-server"
  chmod +x "$2/bin/llama-server"
fi
""")
        env = dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}", MAG_BUILD_PINNED="1",
                   MAG_OWNER=subprocess.check_output(["id", "-un"], text=True).strip(),
                   MAG_HOST_ENV=str(home / "no-host-env"), TEST_HOME=work, TEST_REV=rev)
        command = ["bash", str(ROOT / "ops/models/build-runtime.sh")]
        assert "rebuilt" in subprocess.check_output(command, env=env, text=True)
        log = (home / "cmake.log").read_text().splitlines()
        assert len(log) == 2 and str(stale) + "-shutdown-" + rev in log[0], log
        assert "-DGGML_HIP=OFF" in log[0] and "-DGGML_VULKAN=OFF" in log[0] and "-DGGML_CUDA=OFF" in log[0], log
        assert "already built" in subprocess.check_output(command, env=env, text=True)
        assert (home / "cmake.log").read_text().splitlines() == log
        # There is no other runtime to build.
        assert subprocess.run(command + ["gpu"], env=env, capture_output=True).returncode == 4


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="modeld-"))
    state, run, models = tmp / "state", tmp / "run", tmp / "models"
    for d in (state / "control", state / "slots", run, models):
        d.mkdir(parents=True)
    good, bad = b"GGUF" + os.urandom(300_000), b"GGUF" + os.urandom(1000)
    ports = {"lena": free_port(), "other": free_port()}
    draft, mmproj = b"GGUF" + os.urandom(500), b"GGUF" + os.urandom(700)
    conf = {"runtime": {"rev": "0" * 40, "dir": str(tmp)}, "state_dir": str(state), "bots": {
        "lena": {"label": "L", "numa": 0, "port": ports["lena"], "ctx": 4096, "model": {
            "path": str(models / "lena.gguf"), "url": "https://models.invalid/lena.gguf", "size": len(good),
            "sha256": hashlib.sha256(good).hexdigest()},
            "draft": {"path": str(models / "lena-draft.gguf"), "url": "https://models.invalid/draft.gguf",
                      "size": len(draft), "sha256": hashlib.sha256(draft).hexdigest()},
            "mmproj": {"path": str(models / "lena-mmproj.gguf"), "url": "https://models.invalid/mmproj.gguf",
                       "size": len(mmproj), "sha256": hashlib.sha256(mmproj).hexdigest()}},
        "other": {"label": "O", "numa": 1, "port": ports["other"], "ctx": 4096, "model": {
            "path": str(models / "other.gguf"), "url": "", "size": len(bad),
            "sha256": "0" * 64}}}}
    (tmp / "models.json").write_text(json.dumps(conf))
    # Fake systemctl: a unit is "active" once started, and knows since when; every call is logged.
    fake = tmp / "systemctl"
    fake.write_text(f"""#!/bin/sh
echo "$@" >> {tmp}/calls
case "$1" in
  show) if [ -e {tmp}/active.$2 ]; then echo ActiveState=active; echo ActiveEnterTimestampMonotonic=$(cat {tmp}/active.$2); else echo ActiveState=inactive; fi
        echo SubState=running
        echo Result=success
        if [ -e {tmp}/restarts.$2 ]; then echo NRestarts=1; else echo NRestarts=0; fi
        if [ -e {tmp}/frozen.$2 ]; then echo FreezerState=frozen; else echo FreezerState=running; fi ;;
  thaw) [ "$2" != "--no-block" ] || exit 99
        [ -e {tmp}/frozen.$2 ] && rm {tmp}/frozen.$2 ;;
  start|restart) date +%s%N | cut -c1-16 > {tmp}/active.$3 ;;
  freeze) touch {tmp}/frozen.$2 ;;
  stop) rm -f {tmp}/active.$3 ;;
esac
""")
    fake.chmod(0o755)
    env = dict(os.environ, MAG_MODELS_RUN=str(run), MAG_MODELD_SYSTEMCTL=str(fake), MAG_MODELD_POLL_MS="300", MAG_MODELD_QUIET_S="2",
               MAG_MODELD_SYSFS=str(tmp / "sys"), MAG_MODELD_NO_DOWNLOAD=str(tmp / "no-model-download"))  # not this host's own switch
    proc = subprocess.Popen([str(BIN), "--config", str(tmp / "models.json")], env=env,
                            stderr=subprocess.PIPE, text=True)

    def status(bot):
        try:
            return json.loads((run / "status.json").read_text())["bots"][bot]
        except Exception:
            return {}

    def wait(bot, want, seconds=40):
        end = time.time() + seconds
        while time.time() < end:
            if status(bot).get("state") == want:
                return status(bot)
            time.sleep(0.2)
        raise AssertionError(f"{bot}: wanted {want}, got {status(bot)}")

    def calls():
        p = tmp / "calls"
        return p.read_text() if p.exists() else ""

    try:
        # 1. Partial download with a foreign writer (somebody's wget): reported
        #    with progress, nothing started, and above all no second writer.
        (models / "lena.gguf").write_bytes(good[:100_000])
        writer = open(models / "lena.gguf", "ab")
        s = wait("lena", "downloading")
        assert s["model"]["bytes"] == 100_000 and s["model"]["total"] == len(good), s
        missing = wait("other", "missing")
        # Says which file is missing and since when, not "size unknown".
        assert missing["detail"].startswith("Datei fehlt: ") and missing["detail"].endswith("other.gguf (keine Download-URL)"), missing
        assert abs(missing["state_since"] - time.time()) < 60, missing
        time.sleep(4)  # twice the quiet time
        assert "start --no-block mag-model@" not in calls()
        assert "start --no-block mag-model-fetch@" not in calls(), calls()
        # The writer is gone and the file is still partial: resume exactly this
        # file, and never the drafter before the model is complete.
        writer.close()
        end = time.time() + 20
        while "start --no-block mag-model-fetch@lena-model.service" not in calls() and time.time() < end:
            time.sleep(0.2)
        assert "start --no-block mag-model-fetch@lena-model.service" in calls(), calls()
        assert "start --no-block mag-model-fetch@lena-draft" not in calls(), calls()
        # 2. Complete and correct: verified, started, ready when /health is 200.
        httpd = http.server.HTTPServer(("127.0.0.1", ports["lena"]), Health)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        with open(models / "lena.gguf", "ab") as f:
            f.write(good[100_000:])
        wait("lena", "ready")
        assert "start --no-block mag-model@lena.service" in calls()
        assert (state / "lena.model.ok").read_text().split()[2] == conf["bots"]["lena"]["model"]["sha256"]
        # The optional drafter is fetched on its own once the model is complete.
        end = time.time() + 20
        while "start --no-block mag-model-fetch@lena-draft.service" not in calls() and time.time() < end:
            time.sleep(0.2)
        assert "start --no-block mag-model-fetch@lena-draft.service" in calls(), calls()
        # The vision projector follows the same way: one file at a time.
        assert "mag-model-fetch@lena-mmproj" not in calls(), calls()
        (models / "lena-draft.gguf").write_bytes(draft)
        end = time.time() + 20
        while "start --no-block mag-model-fetch@lena-mmproj.service" not in calls() and time.time() < end:
            time.sleep(0.2)
        assert "start --no-block mag-model-fetch@lena-mmproj.service" in calls(), calls()
        assert status("lena")["mmproj"]["ok"] is False and status("lena")["mmproj"]["total"] == len(mmproj)
        # 3. Complete but wrong checksum: never started, file untouched.
        (models / "other.gguf").write_bytes(bad)
        wait("other", "corrupt")
        assert "mag-model@other.service" not in calls().replace("show mag-model@other.service", "")
        assert (models / "other.gguf").read_bytes() == bad
        # 4. Control verbs: stop keeps the bot down until start.
        subprocess.check_call([str(BIN), "--config", str(tmp / "models.json"), "ctl", "lena", "stop"], env=env)
        wait("lena", "stopped")
        assert "stop --no-block mag-model@lena.service" in calls()
        time.sleep(1.5)
        assert status("lena")["state"] == "stopped"
        (state / "control" / "lena").write_text("rm -rf /\n")  # not a verb: ignored
        (state / "control" / "other").write_text("start\n")     # corrupt stays down
        subprocess.check_call([str(BIN), "--config", str(tmp / "models.json"), "ctl", "lena", "start"], env=env)
        wait("lena", "ready")
        assert status("other")["state"] == "corrupt"
        # Re-adopt a live, busy process after restarting the supervisor.
        # The old restart-count fallback would restart the process after a
        # counter increase before checking health, even though it was alive.
        unit = tmp / "active.mag-model@lena.service"
        since = status("lena")["since"]
        assert since == int(unit.read_text()), (since, unit.read_text())
        proc.terminate()
        proc.communicate(timeout=10)
        (run / "status.json").unlink()
        slot = state / "slots/lena"
        slot.mkdir()
        (slot / ".spec").write_text(f"{'0' * 64} draft=0 mmproj=2\n")
        httpd.health = 503
        proc = subprocess.Popen([str(BIN), "--config", str(tmp / "models.json")], env=env, stderr=subprocess.PIPE, text=True)
        assert wait("lena", "loading")["restart_pending"]
        (tmp / "restarts.mag-model@lena.service").touch()
        time.sleep(1)
        assert int(unit.read_text()) == since and not (state / "lena.mmproj.off").exists()
        httpd.health = 200
        assert wait("lena", "ready")["since"] == since, status("lena")
        lease = state / "control" / "lena.background"
        lease.touch()
        weight = "set-property --runtime mag-model@lena.service CPUWeight="
        end = time.time() + 5
        while weight + "10\n" not in calls() and time.time() < end:
            time.sleep(0.1)
        assert weight + "10\n" in calls(), calls()
        os.utime(lease, (time.time() - 20, time.time() - 20))
        end = time.time() + 5
        while not calls().rpartition(weight + "10\n")[2].count(weight + "100\n") and time.time() < end:
            time.sleep(0.1)
        assert weight + "100\n" in calls().rpartition(weight + "10\n")[2], calls()
        assert "thaw " not in calls(), "stop and start must leave an unfrozen unit alone"
        (tmp / "frozen.mag-model@lena.service").touch()
        subprocess.check_call([str(BIN), "--config", str(tmp / "models.json"), "ctl", "lena", "restart"], env=env)
        end = time.time() + 20
        while status("lena").get("since") == since and time.time() < end:
            time.sleep(0.2)
        assert wait("lena", "ready")["since"] not in (since, None), status("lena")
        assert "thaw mag-model@lena.service\n" in calls()
        assert "thaw --no-block" not in calls()
        # Freeze and thaw reach the unit; what is no verb reaches nothing.
        subprocess.check_call([str(BIN), "--config", str(tmp / "models.json"), "ctl", "lena", "freeze"], env=env)
        end = time.time() + 5
        while "freeze mag-model@lena.service\n" not in calls() and time.time() < end:
            time.sleep(0.1)
        assert "freeze mag-model@lena.service\n" in calls(), calls()
        subprocess.check_call([str(BIN), "--config", str(tmp / "models.json"), "ctl", "lena", "thaw"], env=env)
        wait("lena", "ready")
        before = calls().replace("show mag-model@lena.service", "").count("mag-model@lena.service")
        for verb in ("hw:g1", "mode:other", "reboot"):
            (state / "control" / "lena").write_text(verb + "\n")
            time.sleep(0.8)
            assert not (state / "control" / "lena").exists()
        assert calls().replace("show mag-model@lena.service", "").count("mag-model@lena.service") == before
        # A removed bot's saved system prompt goes when the room says so; only such a file, by its name.
        mine, other = (slot / ("prefix-%s-m%s.bin" % (c * 16, "0" * 12)) for c in "ab")
        for one in (mine, other, state / "keep.bin"):
            one.write_bytes(b"x")
        for name in ("../../keep.bin", mine.name):
            (state / "control" / "lena.forget").write_text(name + "\n")
            end = time.time() + 5
            while (state / "control" / "lena.forget").exists() and time.time() < end:
                time.sleep(0.1)
        time.sleep(0.2)
        assert (mine.exists(), other.exists(), (state / "keep.bin").exists()) == (False, True, True)
        # What the room reads about the model, and nothing else.
        s = status("lena")
        assert s["backend"] == "cpu" and s["ctx"] == 4096
        assert s["numa"] == 0 and s["slot_dir"] == str(state / "slots/lena") and len(s["spec_hash"]) == 64, s
        assert set(s) == {"state", "state_since", "label", "file", "port", "numa", "backend", "ctx", "slots", "spec_hash",
                          "slot_dir", "detail", "model", "draft", "mmproj", "since", "restart_pending"}, sorted(s)
        for gone in ("model-path", "mode"):
            assert subprocess.run([str(BIN), "--config", str(tmp / "models.json"), gone, "lena"],
                                  capture_output=True).returncode == 64
        # On an MI50 the supervisor watches the heat: held from 90 C, on again at 80 C,
        # also across its own restart; a freeze that is not its own stays.
        proc.terminate()
        proc.communicate(timeout=10)
        conf["bots"]["lena"].update(placement={"backend": "hip", "devices": ["0000:0a:00.0"]}, ctx_per_slot=4096)
        (tmp / "models.json").write_text(json.dumps(conf))
        heat = tmp / "sys/bus/pci/devices/0000:0a:00.0/hwmon/hwmon3/temp1_input"
        heat.parent.mkdir(parents=True)
        heat.write_text("70000\n")
        frozen = tmp / "frozen.mag-model@lena.service"
        frozen.touch()

        def supervisor():
            return subprocess.Popen([str(BIN), "--config", str(tmp / "models.json")], env=env, stderr=subprocess.PIPE, text=True)
        (run / "status.json").unlink()
        proc = supervisor()
        assert wait("lena", "paused")["detail"] == "", status("lena")
        time.sleep(1)
        assert frozen.exists()
        frozen.unlink()
        assert wait("lena", "ready")["backend"] == "hip"
        heat.write_text("91000\n")
        assert "91 °C" in wait("lena", "paused")["detail"], status("lena")
        heat.write_text("85000\n")
        time.sleep(1)
        assert frozen.exists() and status("lena")["state"] == "paused"
        proc.terminate()
        proc.communicate(timeout=10)
        proc = supervisor()
        heat.write_text("80000\n")
        wait("lena", "ready")
        assert not frozen.exists()
        print("ok")
    finally:
        proc.terminate()
        err = proc.communicate(timeout=10)[1]
        if sys.exc_info()[0]:
            sys.stderr.write(err)


if __name__ == "__main__":
    test_unit_refresh()
    test_runtime_build()
    main()
