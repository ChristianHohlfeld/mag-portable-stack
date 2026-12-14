#!/usr/bin/env python3
"""The Idol worker's promise: a job survives a restart of the worker (its
stage keeps running and is followed again), a reboot (the lost stage starts
again, a finished one is not repeated) and an earlier worker's "Unterbrochen".
The stages are scripted stand-ins; this proves the worker's bookkeeping, not
the GPU pipeline."""
import fcntl
import http.server
import json
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import threading
import urllib.error
import urllib.request

WORKER = pathlib.Path(__file__).resolve().parents[1] / "worker.py"
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64

STAGE = r'''#!/usr/bin/env python3
import os, pathlib, sys, time
script, args = pathlib.Path(sys.argv[1]).name, sys.argv[2:]
delay = float(os.environ.get("FAKE_DELAY", "0.1"))
if script == "runner.py":
    if b"CUT" in pathlib.Path(args[args.index("--image") + 1]).read_bytes():
        print("Traceback (most recent call last):\nOSError: something long and technical", flush=True)
        print("MAG-ERROR Das Foto ist unvollständig angekommen: unten fehlen etwa 40 % des Bildes.", flush=True)
        sys.exit(2)
    out = pathlib.Path(args[args.index("--out") + 1])
    sys.stderr.write("Sampling:   0%|          | 0/50 [00:00<?, ?it/s]")
    sys.stderr.flush()
    for i in range(1, 51):
        time.sleep(delay)
        sys.stderr.write("\rSampling: %3d%%|#| %d/50 [00:01<00:%02d,  1.00s/it]" % (i * 2, i, 50 - i))
        sys.stderr.flush()
    (out / "input.ply").write_bytes(b"ply")
elif script == "objects.py":
    import json
    out = pathlib.Path(args[1])
    out.mkdir()
    (out / "mask-0.png").write_bytes(b"\x89PNG mask " + " ".join(args[2:]).encode())
    (out / "masks.json").write_text(json.dumps({"width": 4, "height": 3, "masks": [{"file": "mask-0.png", "box": [0, 0, 2, 2], "share": 0.3}]}))
elif script == "imagegen.py":
    import json
    folder = pathlib.Path(args[0])
    asked = json.loads((folder / "prompt.json").read_text())
    if os.environ.get("FAKE_MODEL_PID"):
        pid = pathlib.Path(os.environ["FAKE_MODEL_PID"]).read_text().strip()
        assert not pathlib.Path("/proc", pid).exists(), "Qwen alive at image startup"
    for i in range(1, 5):
        time.sleep(delay)
        print("MAG-IMAGE %d/4" % i, flush=True)
    (folder / "image.png").write_bytes(b"\x89PNG " + asked["prompt"].encode())
elif script == "h3gen.py":
    folder = pathlib.Path(args[0])
    pid = pathlib.Path(os.environ["FAKE_MODEL_PID"]).read_text().strip()
    assert not pathlib.Path("/proc", pid).exists(), "Qwen alive at video startup"
    for i in range(1, 5):
        time.sleep(delay)
        print("MAG-VIDEO %d/4" % i, flush=True)
    (folder / "video.mp4").write_bytes(b"video")
else:
    folder = pathlib.Path(args[1])
    if (folder.parent.parent / "mesh-fails").exists():
        print("MAG-ERROR Das Netz ließ sich nicht bauen.", flush=True)
        sys.exit(3)
    if (folder.parent.parent / "mesh-hangs").exists():
        time.sleep(600)                       # alive, and neither writing nor working
    time.sleep(delay * 8)
    print("MAG-STEP texture", flush=True)
    time.sleep(delay * 8)
    print("MAG-STEP export", flush=True)
    time.sleep(delay * 4)
    (folder / "mesh.glb").write_bytes(b"glTF")
    (folder / "mesh.stl").write_bytes(b"solid")
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="idol-"))
    root, stage = tmp / "jobs", tmp / "stage.py"
    stage.write_text(STAGE)
    stage.chmod(0o755)
    port = free_port()
    card = tmp / "card"
    (card / "hwmon" / "hwmon0").mkdir(parents=True)
    (card / "power_dpm_force_performance_level").write_text("manual\n")
    (card / "pp_dpm_sclk").write_text("0\n")
    cap = card / "hwmon" / "hwmon0" / "power1_cap"
    cap.write_text("78000000\n")
    gpu_busy = card / "gpu_busy_percent"
    gpu_busy.write_text("0\n")
    cap_mtime = cap.stat().st_mtime_ns
    (tmp / "temp").write_text("70")
    env = dict(os.environ, MAG_IDOL_JOB_ROOT=str(root), MAG_IDOL_PORT=str(port), MAG_IDOL_PYTHON=str(stage),
               MAG_IDOL_CPUS="", FAKE_DELAY="0.1", MAG_IDOL_STALL_S="2",
               MAG_TRIPOSG_PYTHON=str(tmp / "no-shape-python"),      # the whole shape stage is not installed here
               MAG_GPU_TEMP_FILE=str(tmp / "temp"),                 # the card, as hot as the test says
               MAG_GPU_SYSFS=str(card),                             # its clock files, and not the real card
               MAG_GPU_HOLD_S="1", MAG_GPU_PLATEAU_S="2", MAG_GPU_PLATEAU_WINDOW_S="1",
               MAG_GPU_HOLD_MAX_S="8", MAG_GPU_THROTTLE_RESTORE_S="2",
               MAG_GPU_HOLD_BUSY_S="2", MAG_GPU_HOLD_REARM_S="5",
               MAG_H3D_URL="http://127.0.0.1:9")                     # not the host's own h3d
    model, h3d = None, None
    gpu, priority, pid_file = (tmp / name for name in ("gpu.lock", "gpu.lock.idol", "qwen.pid"))
    (tmp / "rocm-6.3.4/current").mkdir(parents=True)
    for path in (gpu, priority, tmp / ".complete"):
        path.touch()
    model_config = tmp / "models.json"
    def select_model(variant):
        model_config.write_text(json.dumps({"bots": {"qwen": {"gpu": "mi50", "gpu_runtime_variant": variant}}}))
    select_model("upstream")
    env.update(MAG_GPU_LOCK=str(gpu), MAG_H3_CLI=str(stage), MAG_IDOL_BASE=str(tmp),
               MAG_H3_WEIGHTS=str(tmp), MAG_MODEL_CONFIG=str(model_config))
    worker, wlog = [None], [None]

    def call(method, path, body=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=body, method=method,
                                     headers={"X-Mag-Idol-UI": "1"})
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as err:
            with err:
                return err.code, json.loads(err.read() or b"{}")

    def start():
        if wlog[0] is not None:
            wlog[0].close()
        wlog[0] = open(tmp / "worker.out", "a")
        worker[0] = subprocess.Popen([sys.executable, "-I", str(WORKER)], env=env,
                                     stdout=wlog[0], stderr=subprocess.STDOUT)
        end = time.time() + 10
        while time.time() < end:
            try:
                if call("GET", "/api/idol/health")[0] == 200:
                    return
            except OSError:
                time.sleep(0.05)
        raise AssertionError("worker did not start")

    def clocks():
        return ((card / "power_dpm_force_performance_level").read_text().strip(),
                (card / "pp_dpm_sclk").read_text().strip(),
                cap.read_text())

    def wait_clocks(test, what, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            got = clocks()
            if test(got):
                return got
            time.sleep(0.05)
        raise AssertionError("timeout: %s; clocks %s" % (what, clocks()))

    def said(job):
        if wlog[0]:
            wlog[0].flush()
        text = (tmp / "worker.out").read_text(errors="replace") if (tmp / "worker.out").exists() else ""
        return [ln for ln in text.splitlines() if job[:8] in ln]

    def stop():
        worker[0].terminate()   # what systemd does with KillMode=process: the worker only
        worker[0].wait(timeout=10)

    def status(job):
        return call("GET", "/api/idol/jobs/" + job)[1]

    def wait(job, test, what, seconds=40):
        end = time.time() + seconds
        while time.time() < end:
            s = status(job)
            if test(s):
                return s
            assert s.get("state") != "error", s
            time.sleep(0.05)
        raise AssertionError("timeout: %s; %s" % (what, status(job)))

    def alive(pid):
        try:
            return pathlib.Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def order():
        code, job = call("POST", "/api/idol/jobs?quality=fast", PNG)
        assert code == 202, job
        return job["id"]

    def wait_model(old=0):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            if pid_file.exists():
                raw = pid_file.read_text()
                if raw.isdigit() and int(raw) != old and alive(int(raw)):
                    return int(raw)
            time.sleep(0.05)
        raise AssertionError("Qwen did not start")

    try:
        helper = WORKER.parent / "gpu-clock.sh"
        def run_clock(mode):
            return subprocess.run([str(helper), mode], env=dict(os.environ, MAG_GPU_SYSFS=str(card)),
                                  capture_output=True, text=True)
        assert run_clock("low").returncode == 0 and clocks()[:2] == ("manual", "0 1 2"), clocks()
        assert run_clock("lowest").returncode == 0 and clocks()[1] == "0", clocks()
        assert run_clock("auto").returncode == 0 and clocks()[0] == "auto", clocks()
        assert run_clock("high").returncode != 0 and clocks()[0] == "auto"
        assert cap.read_text() == "78000000\n" and cap.stat().st_mtime_ns == cap_mtime
        # A worker that died while throttled: the next one puts the clocks back.
        (card / "power_dpm_force_performance_level").write_text("manual\n")
        (card / "pp_dpm_sclk").write_text("0\n")
        start()
        assert clocks()[0] == "auto" and cap.read_text() == "78000000\n" and cap.stat().st_mtime_ns == cap_mtime
        # While the device is independently busy Qwen must stay down. Once
        # it runs, the real worker's queued demand stops it before either
        # kind of GPU stage starts, and it stays stopped across the queue.
        env["FAKE_MODEL_PID"] = str(pid_file)
        stop()
        start()
        guard = WORKER.parents[1] / "models/gpu-guard.py"
        stopped = tmp / "model-stopped"
        command = """
import os, pathlib, signal, sys, time
pid = str(os.getpid())
def stop(*_):
    with open(sys.argv[2], "a") as log:
        print(pid, file=log)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
pathlib.Path(sys.argv[1]).write_text(pid)
time.sleep(60)
"""
        unload_post = threading.Event()
        route_missing = threading.Event()

        class H3d(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                assert self.path == "/sdcpp/v1/models/unload", self.path
                self.send_response(404 if route_missing.is_set() else 409)
                self.end_headers()
                unload_post.set()

            def log_message(self, *_args):
                pass

        h3d = http.server.HTTPServer(("127.0.0.1", 0), H3d)
        threading.Thread(target=h3d.serve_forever, daemon=True).start()
        with gpu.open("rb") as busy:
            fcntl.flock(busy, fcntl.LOCK_EX)
            model = subprocess.Popen([sys.executable, "-I", str(guard), str(tmp), sys.executable, "-c", command, str(pid_file), str(stopped)],
                                     env=dict(env, MAG_H3D_PORT=str(h3d.server_port)))
            time.sleep(0.5)
            assert not pid_file.exists()
        assert unload_post.wait(timeout=5), "guard did not POST the unload route"
        time.sleep(0.5)
        assert not pid_file.exists(), "guard started Qwen while h3d reported model_busy"
        route_missing.set()
        before = wait_model()
        generation = (tmp / ".gpu").read_text()
        # A picture from words is a job of the same queue, with its own result.
        code, image = call("POST", "/api/idol/images", json.dumps({"prompt": "ein Fuchs im Schnee", "width": 768, "height": 512}).encode())
        assert code == 202 and image["kind"] == "image", image
        code, video = call("POST", "/api/idol/videos?prompt=Schnee", b"")
        assert code == 202 and video["kind"] == "video", video
        s = wait(image["id"], lambda s: s["state"] == "done", "picture made")
        wait(video["id"], lambda s: s["state"] == "done", "video made")
        assert not alive(before)
        assert str(before) in stopped.read_text().splitlines()
        after = wait_model(before)
        assert (tmp / ".gpu").read_text() != generation
        model.terminate()
        assert model.wait(timeout=10) == 0 and not alive(after)
        assert str(after) in stopped.read_text().splitlines()
        # A previously started guard cannot be hot-patched. The worker must
        # queue without declaring priority while Maya is selected, even after
        # a worker restart, so an existing model is never evicted on deploy.
        select_model("maya-glm53")
        model = subprocess.Popen([sys.executable, "-I", str(guard), str(tmp), sys.executable, "-c", command, str(pid_file), str(stopped)],
                                 env=dict(env, MAG_H3D_PORT=str(h3d.server_port)))
        resident_pid = wait_model(after)
        resident_generation = (tmp / ".gpu").read_text()
        code, queued = call("POST", "/api/idol/images", json.dumps({"prompt": "resident", "width": 768, "height": 512}).encode())
        assert code == 202, queued
        log = root / queued["id"] / "image.log"
        wait(queued["id"], lambda _: log.exists() and "MAG-WAIT" in log.read_text(), "GPU stage waiting behind Maya")
        # Do not probe the priority lock ourselves: an old guard treats even
        # a brief exclusive probe as a request to unload the model.
        time.sleep(1.0)
        assert alive(resident_pid) and (tmp / ".gpu").read_text() == resident_generation
        stop()
        start()
        time.sleep(1.0)
        assert alive(resident_pid) and (tmp / ".gpu").read_text() == resident_generation
        assert str(resident_pid) not in stopped.read_text().splitlines()
        assert status(queued["id"])["state"] not in ("done", "error")
        # A deliberate model stop releases the real device lock.
        model.terminate()
        assert model.wait(timeout=10) == 0 and not alive(resident_pid)
        wait(queued["id"], lambda s: s["state"] == "done", "queued image runs after explicit stop")
        # Remove the resident-model fixture before testing selection for leaked jobs.
        assert call("DELETE", "/api/idol/jobs/" + queued["id"])[0] == 200
        # New guards are independently non-preemptible, even if an old or
        # external producer holds the demand lock. They still honor the
        # exclusive device lock and explicit termination.
        with priority.open("rb") as demand:
            fcntl.flock(demand, fcntl.LOCK_SH)
            model = subprocess.Popen([sys.executable, "-I", str(guard), str(tmp), "--resident", sys.executable, "-c", command, str(pid_file), str(stopped)],
                                     env=dict(env, MAG_H3D_PORT=str(h3d.server_port)))
            protected_pid = wait_model(resident_pid)
            protected_generation = (tmp / ".gpu").read_text()
            time.sleep(.8)
            assert alive(protected_pid) and (tmp / ".gpu").read_text() == protected_generation
            fcntl.flock(demand, fcntl.LOCK_EX)
            deadline = time.monotonic() + 10
            while alive(protected_pid) and time.monotonic() < deadline:
                time.sleep(.1)
            assert not alive(protected_pid), "resident model did not yield to training"
            with gpu.open("rb") as trainer:
                fcntl.flock(trainer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                assert (tmp / ".gpu").read_text().strip() == "waiting"
            fcntl.flock(demand, fcntl.LOCK_UN)
            resumed_pid = wait_model(protected_pid)
            model.terminate()
            assert model.wait(timeout=10) == 0 and not alive(resumed_pid)
        select_model("upstream")
        if "--gpu-priority" in sys.argv:
            print("ok")
            return
        assert call("DELETE", "/api/idol/jobs/" + video["id"])[0] == 200
        assert (s["files"], s["phases"]) == (["image.png"], 2), s
        with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/api/idol/jobs/%s/image.png" % (port, image["id"]), headers={"X-Mag-Idol-UI": "1"}), timeout=5) as res:
            assert res.headers["Content-Type"] == "image/png" and res.read() == b"\x89PNG " + "ein Fuchs im Schnee".encode()
        assert call("GET", "/api/idol/jobs/%s/mesh.glb" % image["id"])[0] == 404
        assert call("POST", "/api/idol/images", b'{"prompt": ""}')[0] == 400
        # The objects of a photo: the one at a place, or all; nothing of it stays behind.
        code, found = call("POST", "/api/idol/select?x=0.25&y=0.5", PNG)
        assert code == 200 and found["width"] == 4 and len(found["masks"]) == 1, found
        import base64
        assert base64.b64decode(found["masks"][0]["png"]) == b"\x89PNG mask --point 0.25 0.5" and "file" not in found["masks"][0], found
        assert base64.b64decode(call("POST", "/api/idol/select", PNG)[1]["masks"][0]["png"]).endswith(b"--all")
        assert base64.b64decode(call("POST", "/api/idol/select?scene=1", PNG)[1]["masks"][0]["png"]).endswith(b"--scene")
        assert base64.b64decode(call("POST", "/api/idol/select?pieces=1", PNG)[1]["masks"][0]["png"]).endswith(b"--pieces")
        assert call("POST", "/api/idol/select?x=2&y=0", PNG)[0] == 400 and call("POST", "/api/idol/select", b"not a picture")[0] == 415
        assert [p for p in root.iterdir() if p.name != image["id"]] == [], list(root.iterdir())
        assert call("GET", "/api/idol/health")[1]["resumable"] is True
        # Clocks first. Immediate throttle up, but no downward transition
        # near 88 C: a hysteresis latch prevents 1 Hz low/lowest oscillation.
        # Restoration requires a separate cool dwell at each lower level.
        # The fixed 78 W cap must never be written.
        (tmp / "temp").write_text("83")
        assert wait_clocks(lambda c: c[:2] == ("manual", "0 1 2"), "low sclk levels")[2] == "78000000\n"
        warm = order()
        s = wait(warm, lambda s: s["state"] == "done", "done while the clocks are low")
        assert s.get("cooling") is not True and clocks()[:2] == ("manual", "0 1 2"), (s, clocks())
        (tmp / "temp").write_text("89")
        assert wait_clocks(lambda c: c[:2] == ("manual", "0"), "lowest sclk level")[2] == "78000000\n"
        # Back and forth 80/89 should NEVER flip the mask on each sample.
        for degree in ("84", "89", "80", "88", "84"):
            (tmp / "temp").write_text(degree)
            time.sleep(1.1)
            assert clocks()[:2] == ("manual", "0"), (degree, clocks())
        (tmp / "temp").write_text("76")
        assert wait_clocks(lambda c: c[:2] == ("manual", "0 1 2"), "low after sustained cooldown")[2] == "78000000\n"
        (tmp / "temp").write_text("74")
        time.sleep(0.4)
        assert clocks()[0] == "manual", clocks()
        assert wait_clocks(lambda c: c[0] == "auto", "auto after second stable cooldown")[2] == "78000000\n"
        # A fully busy, already-submitted GPU kernel must not be "cooled"
        # by SIGSTOP: it continues on the MI50. Run it at lowest clocks.
        gpu_busy.write_text("100\n")
        (tmp / "temp").write_text("90")
        busy_job = order()
        s = wait(busy_job, lambda s: s["state"] == "running" and s.get("pid"), "busy GPU stage running")
        assert s.get("cooling") is not True, s
        assert wait_clocks(lambda c: c[:2] == ("manual", "0"), "lowest under busy load")[2] == "78000000\n"
        time.sleep(1.2)
        assert status(busy_job).get("cooling") is not True, status(busy_job)
        assert wait(busy_job, lambda s: s["state"] == "done", "busy GPU job completes without SIGSTOP")["state"] == "done"
        gpu_busy.write_text("0\n")
        (tmp / "temp").write_text("74")
        wait_clocks(lambda c: c[0] == "auto", "restored after high utilization")
        (tmp / "temp").write_text("89")
        wait_clocks(lambda c: c[1] == "0", "lowest again, to prove a stop restores auto")
        stop()
        assert clocks()[0] == "auto" and cap.stat().st_mtime_ns == cap_mtime, clocks()
        (tmp / "temp").write_text("70")
        start()
        assert clocks()[0] == "auto", clocks()
        # 0. The card gets too hot while a job samples: its stage is held (no
        #    standstill, no error, nothing parked) and goes on once it is cool.
        (tmp / "temp").write_text("95")
        h = order()
        s = wait(h, lambda s: s.get("cooling") is True, "held for the heat")
        assert s["state"] == "running" and s["stage"] == "Grafikkarte kühlt ab", s
        assert clocks()[:2] == ("manual", "0"), clocks()    # 95 °C is also the lowest sclk level
        time.sleep(4)                                  # longer than the standstill limit of 2 s
        s = status(h)
        assert s["state"] == "running" and s["cooling"] is True and s.get("resumed", 0) == 0, s
        (tmp / "temp").write_text("70")
        s = wait(h, lambda s: s["state"] == "done", "done after cooling down")
        assert s["cooling"] is False and (root / h / "idol.log").read_bytes().count(b" 1/50 ") == 1, s
        assert wait_clocks(lambda c: c[0] == "auto", "auto after the hold")[2] == "78000000\n"
        # 0b. The card stops falling while still warm: the hold is not what is
        #     cooling it, so the stage goes on. 81 °C is under the danger line.
        (tmp / "temp").write_text("95")
        p = order()
        wait(p, lambda s: s.get("cooling") is True, "held before the plateau")
        (tmp / "temp").write_text("81")
        s = wait(p, lambda s: s["state"] == "done", "done after a flat plateau")
        assert s.get("cooling") is False and (root / p / "idol.log").read_bytes().count(b" 1/50 ") == 1, s
        assert any("hold ineffective" in ln for ln in said(p)), said(p)
        # An emergency hold at 95 C may be ineffective because an active
        # GPU kernel ignores SIGSTOP. Below emergency, let it finish rather
        # than retaining the cooling overlay forever.
        gpu_busy.write_text("100\n")
        (tmp / "temp").write_text("95")
        e_busy = order()
        wait(e_busy, lambda s: s.get("cooling") is True, "emergency held while GPU busy")
        (tmp / "temp").write_text("91")
        s = wait(e_busy, lambda s: s.get("cooling") is False, "busy emergency hold released", 20)
        assert s["state"] == "running" and "error" not in s, s
        assert any("SIGSTOP cannot preempt a GPU kernel" in ln for ln in said(e_busy)), said(e_busy)
        assert wait(e_busy, lambda s: s["state"] == "done", "busy stage eventually completes")["state"] == "done"
        gpu_busy.write_text("0\n")
        (tmp / "temp").write_text("70")
        # 0c. At 86 °C the plateau must not let go. That is still the danger zone.
        (tmp / "temp").write_text("95")
        z = order()
        wait(z, lambda s: s.get("cooling") is True, "held at 86 must not be a plateau")
        (tmp / "temp").write_text("86")
        time.sleep(4)                                  # long enough for the plateau, short of the hold limit
        s = status(z)
        assert s["state"] == "running" and s["cooling"] is True, s
        assert not any("goes on" in ln for ln in said(z)), said(z)
        (tmp / "temp").write_text("70")
        s = wait(z, lambda s: s["state"] == "done", "done after it really cooled")
        assert s.get("cooling") is False, s
        # 0d. A hold has a limit. Under 90 °C it goes on after MAG_GPU_HOLD_MAX_S,
        #     and the stall watchdog applies again: the stage then finishes.
        (tmp / "temp").write_text("95")
        m = order()
        wait(m, lambda s: s.get("cooling") is True, "held for the limit")
        (tmp / "temp").write_text("86")
        s = wait(m, lambda s: s.get("cooling") is False, "released by the hold limit", 30)
        assert any("hold timed out" in ln for ln in said(m)), said(m)
        assert not any("hold ineffective" in ln for ln in said(m)), said(m)
        s = wait(m, lambda s: s["state"] == "done", "done after the hold timed out")
        assert s.get("cooling") is False and (root / m / "idol.log").read_bytes().count(b" 1/50 ") == 1, s
        # 0e. A restart while a stage is held continues it and restores its stage.
        (tmp / "temp").write_text("95")
        r = order()
        s = wait(r, lambda s: s.get("cooling") is True and s.get("stage_before"), "held across a restart")
        before, pid = s["stage_before"], s["pid"]
        assert s["stage"] == "Grafikkarte kühlt ab" and before, s
        stop()
        assert alive(pid) and clocks()[0] == "auto", clocks()
        (tmp / "temp").write_text("70")
        start()
        s = status(r)
        assert s["state"] == "running" and s["pid"] == pid and not s.get("cooling"), s
        assert "stage_before" not in s and s["stage"] != "Grafikkarte kühlt ab", s
        disk = json.loads((root / r / "status.json").read_text())
        assert "cooling" not in disk and "stage_before" not in disk, disk
        assert disk["stage"] != "Grafikkarte kühlt ab", disk
        s = wait(r, lambda s: s["state"] == "done", "done after a restart cleared the hold")
        assert (root / r / "idol.log").read_bytes().count(b" 1/50 ") == 1, s
        # 1. The worker restarts while a job samples: the stage keeps running,
        #    the new worker follows it, nothing starts twice.
        a = order()
        s = wait(a, lambda s: s["state"] == "running" and s.get("phase") == 2 and s["step"] >= 5, "sampling")
        assert (s["phases"], s["stage"]) == (5, "3D-Form berechnen"), s
        pid = s["pid"]
        stop()
        assert alive(pid), "the stage must outlive the worker"
        start()
        s = status(a)
        assert (s["state"], s["pid"], s["resumed"]) == ("running", pid, 1), s
        s = wait(a, lambda s: s["state"] == "done", "done after a worker restart")
        assert s["resumed"] == 1 and (root / a / "mesh.glb").read_bytes() == b"glTF"
        assert (root / a / "idol.log").read_bytes().count(b" 1/50 ") == 1   # sampled once
        # 2. Worker and stage both die mid-sampling (a reboot): the lost stage
        #    starts again by itself.
        b = order()
        s = wait(b, lambda s: s["state"] == "running" and s.get("phase") == 2 and s["step"] >= 5, "sampling")
        stop()
        os.killpg(s["pid"], signal.SIGKILL)
        time.sleep(0.3)
        start()
        s = status(b)
        assert s["state"] in ("queued", "running") and s["resumed"] >= 1 and "error" not in s, s
        s = wait(b, lambda s: s["state"] == "done", "done after a lost stage")
        assert (root / b / "idol.log").read_bytes().count(b" 1/50 ") == 2   # sampling had to start again
        # 3. The same during meshing: the finished sampling is not repeated.
        c = order()
        # (the job is in phase 3 a moment before the mesh stage has its process: wait for that)
        s = wait(c, lambda s: s["state"] == "running" and s.get("phase", 0) >= 3 and s.get("stage_key") == "mesh", "meshing")
        stop()
        os.killpg(s["pid"], signal.SIGKILL)
        time.sleep(0.3)
        start()
        s = wait(c, lambda s: s["state"] == "done", "done after a lost mesh stage")
        assert (root / c / "idol.log").read_bytes().count(b" 1/50 ") == 1, "sampling must not run again"
        assert s["phase"] == 5 and s["resumed"] >= 1, s
        # 3b. A job whose mesh stage failed is taken up again when it is asked for:
        #     what sampling left is still there, and only meshing is done again.
        (tmp / "mesh-fails").write_text("")
        f = order()
        s = wait(f, lambda s: s["state"] == "error", "a failed mesh stage")
        assert s["error"] == "Das Netz ließ sich nicht bauen." and (root / f / "splat.ply").is_file(), s
        assert call("POST", "/api/idol/jobs/%s/retry" % f) == (200, {"queued": True})     # (it fails the same way while the cause is there)
        s = wait(f, lambda s: s["state"] == "error" and s["resumed"] == 1, "failed again")
        (tmp / "mesh-fails").unlink()
        assert call("POST", "/api/idol/jobs/%s/retry" % f) == (200, {"queued": True})
        s = wait(f, lambda s: s["state"] == "done", "done after it was taken up again")
        assert "error" not in s and s["resumed"] == 2 and (root / f / "mesh.glb").read_bytes() == b"glTF", s
        assert (root / f / "idol.log").read_bytes().count(b" 1/50 ") == 1, "sampling must not run again"
        assert call("POST", "/api/idol/jobs/%s/retry" % f) == (200, {"queued": True}) and status(f)["state"] == "done"   # nothing to take up
        # A finished model is made anew from its splat when that is asked for: the mesh stage alone.
        splat = (root / f / "splat.ply").stat().st_mtime_ns
        (root / f / "mesh.glb").write_bytes(b"old")
        assert call("POST", "/api/idol/jobs/%s/retry?remesh=1" % f) == (200, {"queued": True})
        s = wait(f, lambda s: s["state"] == "done" and s.get("finished"), "made anew")
        assert (root / f / "mesh.glb").read_bytes() == b"glTF" and (root / f / "splat.ply").stat().st_mtime_ns == splat, "sampled once"
        assert call("POST", "/api/idol/jobs/%s/retry" % ("0" * 32))[0] == 404
        # A job that was cancelled while it sampled starts again, from the beginning.
        g = order()
        wait(g, lambda s: s["state"] == "running" and s.get("phase") == 2 and s["step"] >= 3, "sampling")
        assert call("POST", "/api/idol/jobs/%s/cancel" % g) == (200, {"cancelled": True})
        wait(g, lambda s: s["state"] == "cancelled", "cancelled")
        assert call("POST", "/api/idol/jobs/%s/retry" % g) == (200, {"queued": True})
        s = wait(g, lambda s: s["state"] == "done", "done after a cancelled job was taken up again")
        assert "error" not in s and (root / g / "idol.log").read_bytes().count(b" 1/50 ") == 2
        # 4. A job an earlier worker wrote off as interrupted is taken up again.
        stop()
        d = "d" * 32
        (root / d).mkdir()
        (root / d / "input.png").write_bytes(PNG)
        (root / d / "status.json").write_text(json.dumps({
            "id": d, "state": "error", "stage": "Unterbrochen", "error": "Dienst neu gestartet; bitte erneut senden",
            "quality": "fast", "created": int(time.time()), "started": int(time.time()), "step": 21, "total_steps": 50}))
        # ... and so is one that an earlier worker ended at the time limit a stage had then.
        t = "e" * 32
        (root / t).mkdir()
        (root / t / "input.png").write_bytes(PNG)
        (root / t / "splat.ply").write_bytes(b"ply")
        (root / t / "status.json").write_text(json.dumps({
            "id": t, "state": "error", "stage": "Timeout", "error": "Zeitlimit 15 Minuten überschritten", "stage_key": "mesh", "pid": 1,
            "quality": "fast", "created": int(time.time()), "started": int(time.time()), "step": 50, "total_steps": 50}))
        start()
        s = wait(d, lambda s: s["state"] == "done", "written-off job done")
        assert s["resumed"] == 1 and "error" not in s, s
        s = wait(t, lambda s: s["state"] == "done", "the job from the time limit done")
        assert s["resumed"] == 1 and "error" not in s and not (root / t / "idol.log").exists(), s    # from its mesh stage: it did not sample again
        # 4b. No stage has a time limit (every job here takes longer than the two
        #     seconds a standstill is in this test). A stage that stands still is
        #     ended and started again; one that never gets on fails, in words.
        (tmp / "mesh-hangs").write_text("")
        h = order()
        s = wait(h, lambda s: s["state"] == "running" and s.get("stage_key") == "mesh" and s.get("resumed", 0) >= 1, "a stage that stood still started again", 60)
        (tmp / "mesh-hangs").unlink()
        s = wait(h, lambda s: s["state"] == "done", "done after a standstill")
        assert s["resumed"] >= 1 and (root / h / "idol.log").read_bytes().count(b" 1/50 ") == 1, s
        (tmp / "mesh-hangs").write_text("")
        i = order()
        s = wait(i, lambda s: s["state"] == "error", "a stage that never gets on", 90)
        assert s["stage"] == "Stillstand" and s["error"].startswith("Kein Fortschritt mehr") and s["resumed"] == 3, s
        (tmp / "mesh-hangs").unlink()
        # 5. Two jobs queue up; a restart keeps both and their order. Cancel
        #    ends a stage for real, delete removes the folder.
        e, f = order(), order()
        wait(e, lambda s: s["state"] == "running" and s.get("pid"), "first of two running")
        assert status(f)["state"] == "queued"
        stop()
        start()
        assert (status(e)["state"], status(f)["state"]) == ("running", "queued")
        pid = status(e)["pid"]
        assert call("POST", "/api/idol/jobs/%s/cancel" % e)[1] == {"cancelled": True}
        end = time.time() + 10
        while alive(pid) and time.time() < end:
            time.sleep(0.05)
        assert not alive(pid) and status(e)["state"] == "cancelled"
        wait(f, lambda s: s["state"] == "running", "second job starts after the cancel")
        assert call("DELETE", "/api/idol/jobs/" + f)[1] == {"deleted": True}
        assert not (root / f).exists() and call("GET", "/api/idol/jobs/" + f)[0] == 404
        # 6. A stage that fails says why in words; that, not "Exit 2", is what the chat shows.
        code, job = call("POST", "/api/idol/jobs?quality=fast", PNG + b"CUT")
        assert code == 202, job
        end = time.time() + 20
        while status(job["id"])["state"] not in ("error", "done") and time.time() < end:
            time.sleep(0.05)
        s = status(job["id"])
        assert (s["state"], s["error"]) == ("error", "Das Foto ist unvollständig angekommen: unten fehlen etwa 40 % des Bildes."), s
        assert cap.read_text() == "78000000\n" and cap.stat().st_mtime_ns == cap_mtime
        print("ok")
    except Exception:
        if (tmp / "worker.out").exists():
            sys.stderr.write((tmp / "worker.out").read_text(errors="replace")[-6000:])
        raise
    finally:
        if h3d is not None:
            h3d.shutdown()
            h3d.server_close()
        if model is not None and model.poll() is None:
            model.terminate()
            model.wait(timeout=10)
        if worker[0] and worker[0].poll() is None:
            worker[0].kill()
        subprocess.run(["pkill", "-f", str(stage)], check=False)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
