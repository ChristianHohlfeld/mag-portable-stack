"""One-shot A/B on an idle MAG. Never stop services or change production config."""
import ctypes
import fcntl
import http.client
import json
import math
import os
from pathlib import Path
import signal
import socket
import statistics
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
REV = "19378433bbd8a90c014d691383203f304a3377f8"
LEASE = Path("/run/mag-lehrer-exclusive.json")
LOCK = Path("/var/lib/mag-idol/gpu.lock")
CONF = Path("/usr/local/lib/mag-models/models.json")


def defer(reason):
    print(reason, "– Test zurückgestellt.", flush=True)
    raise SystemExit(75)


def check(priority):
    if LEASE.exists():
        defer("Trainingslauf aktiv")
    try:
        fcntl.flock(priority, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        defer("Kern oder Idol fordert die GPU an")
    fcntl.flock(priority, fcntl.LOCK_UN)


def guarded(command, gpu, priority):
    check(priority)
    child = subprocess.Popen(command, start_new_session=True, pass_fds=(gpu.fileno(),))
    try:
        while child.poll() is None:
            check(priority)
            time.sleep(.2)
        if child.returncode:
            raise SystemExit(child.returncode)
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            time.sleep(1)
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()


def request(port, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=600)
    try:
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status == 503 and body is None:
            return None
        if response.status != 200:
            raise RuntimeError(f"{path} HTTP {response.status}")
        return json.loads(response.read())
    finally:
        conn.close()


def measure(port, count):
    cold, warm, decode = [], [], []
    for trial in range(3):
        tokens = [1000 + trial] + [300 + i % 700 for i in range(count - 1)]
        for reuse in (False, True):
            start = time.monotonic()
            result = request(port, "/completion", dict(
                prompt=tokens + ([501, 502] if reuse else []), n_predict=32,
                cache_prompt=reuse, id_slot=0, temperature=0, seed=42, ignore_eos=True))
            elapsed = time.monotonic() - start
            t = result["timings"]
            if result.get("truncated") or t["predicted_n"] != 32:
                raise RuntimeError("Unvollständige Messung")
            if reuse:
                warm.append((elapsed, t["prompt_n"]))
            else:
                rates = t["prompt_per_second"], t["predicted_per_second"]
                if abs(t["prompt_n"] - count) > 1 or not all(math.isfinite(x) and x > 0 for x in rates):
                    raise RuntimeError("Ungültige Tokenzahl oder Messrate")
                cold.append(rates[0])
                decode.append(rates[1])
    median = statistics.median
    print(f'{count} Tokens | kalt {median(cold):.1f} tok/s | Ausgabe {median(decode):.1f} tok/s'
          f' | Folgeanfrage inkl. 32 Ausgabetokens {median(x for x, _ in warm):.2f} s'
          f' | erneut gelesen {median(n for _, n in warm)} Tokens', flush=True)
    return median(cold)


def compare(binaries, model, fd):
    results = []
    for name, binary in zip(("MAG", "gfx906 dev_v2"), binaries):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        print(name, flush=True)
        args = [binary, "-m", model, "--host", "127.0.0.1", "--port", str(port),
                "--device", "ROCm0", "-ngl", "all", "--fit", "off", "-c", "16384",
                "-np", "1", "-t", "8", "-tb", "8", "-b", "512", "-ub", "512",
                "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "--cache-ram", "0",
                "--ctx-checkpoints", "0", "--swa-full", "--no-ui", "--log-disable"]
        proc = subprocess.Popen(args, pass_fds=(fd,), env=dict(os.environ, HIP_VISIBLE_DEVICES="0"))
        try:
            for _ in range(600):
                if proc.poll() is not None:
                    raise RuntimeError(f"{name} Start fehlgeschlagen")
                try:
                    if request(port, "/health"):
                        break
                except ConnectionRefusedError:
                    pass
                time.sleep(.5)
            else:
                raise TimeoutError(name)
            measure(port, 512)
            results.append([measure(port, n) for n in (4096, 12288)])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    for n, old, new in zip((4096, 12288), *results):
        print(f"Prefill {n}: {100*(new/old-1):+.1f} %")


def check_capacity(device, size):
    total = int((device / "mem_info_vram_total").read_text())
    used = int((device / "mem_info_vram_used").read_text())
    # Estimate for 16K Q8 KV and compute buffers, without vision or draft.
    if total - used < size + 4 * 1024**3:
        defer(f"{device.name}: nur {(total-used)/1024**3:.1f} GiB VRAM frei")


def selected_device(candidate):
    rocm = Path(candidate.with_name("rocm-path").read_text().strip())
    hip = ctypes.CDLL(str(rocm / "lib/libamdhip64.so"))
    bus = ctypes.create_string_buffer(32)
    if hip.hipInit(0) or hip.hipDeviceGetPCIBusId(bus, len(bus), 0):
        defer("HIP-Gerät unbekannt")
    return Path("/sys/bus/pci/devices") / bus.value.decode().lower()


def main():
    if LEASE.exists():
        defer("Trainingslauf aktiv")
    cfg = json.loads(CONF.read_text())
    root = Path(cfg["runtime"]["dir"])
    base = root / cfg["runtime"]["rev"] / "hip-gfx906/bin/llama-server"
    candidate = root / REV / "hip-gfx906-dev-v2/bin/llama-server"
    if not base.is_file() or cfg["bots"]["qwen"].get("gpu_runtime_variant", "upstream") != "upstream":
        raise SystemExit("Standardlaufzeit für Qwen fehlt oder weicht ab")
    model = Path(subprocess.check_output([CONF.with_name("mag-modeld"), "--config", CONF,
                                        "model-path", "qwen"], text=True).strip())
    stamp = (Path(cfg["state_dir"]) / "qwen.model.ok").read_text().strip().split(maxsplit=3)
    if (model.is_symlink() or stamp[3] != str(model) or int(stamp[0]) != model.stat().st_size
            or int(stamp[1]) != int(model.stat().st_mtime)):
        raise SystemExit("Qwen-Modell nicht verifiziert")
    if os.getenv("ROCR_VISIBLE_DEVICES") or os.getenv("GPU_DEVICE_ORDINAL"):
        raise SystemExit("GPU-Reihenfolge überschrieben")
    os.sched_setaffinity(0, range(28, 42))
    with LOCK.open("rb") as gpu, Path(str(LOCK)+".idol").open("rb") as priority:
        check(priority)
        try:
            fcntl.flock(gpu, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            defer("GPU belegt")
        if not candidate.exists():
            guarded(["bash", HERE / "build-gfx906-dev-v2.sh"], gpu, priority)
        if candidate.with_name("source-commit").read_text().strip() != REV:
            raise SystemExit("Falscher Build")
        guarded([sys.executable, "-I", __file__, "--worker", str(gpu.fileno()), base, candidate, model],
                gpu, priority)


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--worker":
        os.environ["HIP_VISIBLE_DEVICES"] = "0"
        device = selected_device(Path(sys.argv[4]))
        print(f"ROCm0 = {device.name}", flush=True)
        check_capacity(device, Path(sys.argv[5]).stat().st_size)
        compare(sys.argv[3:5], sys.argv[5], int(sys.argv[2]))
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(75))
        main()
