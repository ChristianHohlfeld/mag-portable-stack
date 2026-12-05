#!/usr/bin/env python3
"""Qualify existing GLM-5.3 Full XS with MAG's pinned llama.cpp HIP runtime.

No Maya inference, downloads, config replacement, or automatic promotion.
Run as the MAG owner. Explicit --stop-qwen leaves that bot stopped.
"""
import argparse
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LIB = Path("/usr/local/lib/mag-models")
MODELD = LIB / "mag-modeld"
UNIT = "mag-model@qwen.service"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def call(port, endpoint, payload=None, timeout=10):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{endpoint}", data=data,
                                 headers={"Content-Type": "application/json"})
    with OPENER.open(req, timeout=timeout) as response:
        return json.load(response)


def status():
    return json.loads(subprocess.check_output([MODELD, "status"], text=True))["bots"]["qwen"]


def stop_state():
    # Match the production recovery contract: a durable supervisor stop flag
    # and a quiescent systemd unit. A killed/timed-out unit may be "failed".
    # The GUI status may report artifact errors before evaluating the flag.
    config = json.loads((LIB / "models.json").read_text())
    flag = Path(config["state_dir"]) / "qwen.stopped"
    raw = subprocess.check_output(
        ["systemctl", "show", UNIT, "-p", "ActiveState", "-p", "SubState",
         "-p", "MainPID", "-p", "ControlPID", "-p", "Result"], text=True)
    unit = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    return {**unit, "stop_flag": flag.is_file(), "supervisor": status()}


def stopped():
    state = stop_state()
    return (state["stop_flag"] and state.get("ActiveState") in ("inactive", "failed")
            and state.get("MainPID") == "0" and state.get("ControlPID") == "0")


def wait_until(predicate, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(2)
    raise RuntimeError(message)


def verify_weights(model):
    # Reuse the already pinned and verified MAG inventory, not the Maya engine.
    spec = importlib.util.spec_from_file_location("weight_inventory", ROOT / "ops/models/maya-glm53.py")
    inventory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inventory)
    config = json.loads((LIB / "models.json").read_text())
    qwen = config["bots"]["qwen"]
    manifest = model / "mag-maya-manifest.json"
    cfg = qwen.get("maya", {})
    if cfg.get("manifest") == str(manifest):
        digest = cfg["manifest_sha256"]
    else:
        digest = inventory.sha(manifest)
    inventory.validate_manifest({"manifest": str(manifest), "manifest_sha256": digest, "quant": "xs"})
    names, *_ = inventory.quant_info("xs")
    return model / names[0]


def prompt_tokens(port, source, count):
    # Real tracked MAG source; never invent benchmark padding or read untracked files.
    if source:
        text = source.read_text(encoding="utf-8")
    else:
        revision = subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()
        paths = subprocess.check_output(["git", "-C", ROOT, "ls-tree", "-r", "--name-only", "-z", revision]).decode().split("\0")
        chunks = ["Review the following MAG source for a concrete concurrency bug. Cite the functions and propose a regression test.\n"]
        for path in sorted(paths):
            if path.startswith(("mag-room/native/", "ops/models/")) and Path(path).suffix in (".hpp", ".cpp", ".py", ".sh"):
                code = subprocess.check_output(["git", "-C", ROOT, "show", f"{revision}:{path}"]).decode("utf-8")
                chunks.append(f"\n--- {path} ---\n{code}")
                if sum(len(chunk) for chunk in chunks) >= count * 8:
                    break
        text = "".join(chunks)
    tokens = call(port, "/tokenize", {"content": text, "add_special": True}, 120)["tokens"]
    require(len(tokens) >= count, "Insufficient actual prompt tokens")
    return tokens[:count]


def trace_clock():
    hsa = ctypes.CDLL("libhsa-runtime64.so.1")
    hsa.hsa_init.argtypes = []
    hsa.hsa_init.restype = ctypes.c_int
    require(hsa.hsa_init() == 0, "HSA clock initialization failed")
    lib = ctypes.CDLL("libroctracer64.so.4")
    get = lib.roctracer_get_timestamp
    get.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    get.restype = ctypes.c_int
    def read():
        timestamp = ctypes.c_uint64()
        require(get(ctypes.byref(timestamp)) == 0 and timestamp.value > 0, "ROCTracer timestamp failed")
        return timestamp.value
    read()
    return read


def clock_snapshot(read_trace_clock):
    before = time.monotonic_ns()
    trace_ns = read_trace_clock() if read_trace_clock else None
    after = time.monotonic_ns()
    return {"monotonic_ns": (before + after) // 2,
            "trace_ns": trace_ns, "clock_uncertainty_ns": (after - before) // 2,
            "monotonic_raw_ns": time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW),
            "realtime_ns": time.time_ns()}


def imc_events():
    events = []
    for pmu in sorted(Path("/sys/bus/event_source/devices").glob("uncore_imc_*")):
        for name in ("cas_count_read", "cas_count_write"):
            if (pmu / "events" / name).is_file():
                events.append(f"{pmu.name}/{name}/")
    return events


def stop_perf(p):
    if p.poll() is None:
        subprocess.run(["sudo", "-n", "kill", "-INT", str(p.pid)], check=False)
    try:
        p.wait(timeout=20)
    except subprocess.TimeoutExpired:
        subprocess.run(["sudo", "-n", "kill", "-TERM", str(p.pid)], check=False)
        p.wait(timeout=10)


class DecodePerf:
    def __init__(self, pid, report):
        self.pid = pid
        self.report = report
        self.events = imc_events()
        self.processes = []
        self.start = None
        self.end = None
        self.first = None
        self.last = None
        self.finished = False

    def begin(self, count):
        self.first = count
        self.start = time.monotonic_ns()
        commands = [
            ("cpu-samples", ["perf", "record", "-e", "cycles", "-F", "99",
                              "-p", str(self.pid), "-o", str(self.report / "decode.perf.data")]),
            ("cpu-counters", ["perf", "stat", "-x", ",", "--no-big-num",
                              "-e", "task-clock,cycles,instructions,cache-misses,context-switches,cpu-migrations",
                              "-p", str(self.pid), "-o", str(self.report / "decode.cpu.csv")]),
        ]
        if self.events:
            commands.append(("imc", ["perf", "stat", "-a", "--per-socket", "-x", ",",
                             "--no-big-num", "-e", ",".join(self.events),
                             "-o", str(self.report / "decode.imc.csv")]))
        for name, command in commands:
            with (self.report / (name + ".log")).open("w") as log:
                # perf prints decimal commas under a German locale, which breaks its CSV.
                p = subprocess.Popen(["sudo", "-n", "env", "LC_ALL=C", *command], stdout=log, stderr=subprocess.STDOUT)
            self.processes.append(p)

    def stop(self, count=None):
        if self.finished or self.start is None:
            return
        self.end = time.monotonic_ns()
        self.last = count
        for p in self.processes:
            stop_perf(p)
        self.finished = True
        (self.report / "decode-perf-window.json").write_text(json.dumps({
            "start_ns": self.start, "end_ns": self.end, "first_token": self.first,
            "last_token": self.last, "imc_events": self.events,
            "note": "IMC is system-wide, not attributable solely to llama-server; process CPU counters are PID-scoped. Attach/detach adds small boundary uncertainty."
        }, indent=2))
        if (self.report / "decode.perf.data").is_file():
            with (self.report / "decode.cpu-report.txt").open("w") as out:
                subprocess.run(["sudo", "-n", "perf", "report", "--stdio", "--no-children",
                                "--percent-limit", "1", "-i", str(self.report / "decode.perf.data")],
                               stdout=out, stderr=subprocess.STDOUT, check=False)

    def show(self):
        print("DECODE PERF:", self.report, flush=True)
        for name in ("decode-perf-window.json", "decode.cpu.csv", "idle.imc.csv", "decode.imc.csv",
                     "decode.cpu-report.txt", "cpu-samples.log", "cpu-counters.log", "imc.log"):
            p = self.report / name
            if p.is_file():
                print(f"--- {name} ---", flush=True)
                print("\n".join(p.read_text(errors="replace").splitlines()[:55]), flush=True)
        if not self.events:
            print("No exported IMC CAS counter aliases; DDR bandwidth not measured.", flush=True)
        for file in ("idle.imc.csv", "decode.imc.csv"):
            p = self.report / file
            if not p.is_file():
                continue
            seconds = 2 if file.startswith("idle") else (self.end - self.start) / 1e9
            totals = {}
            for line in p.read_text(errors="replace").splitlines():
                fields = line.split(",")
                for i, field in enumerate(fields):
                    if not re.fullmatch(r"uncore_imc_\d+/cas_count_(read|write)/", field):
                        continue
                    # perf CSV: socket, num_cpus, value, unit, event, runtime, running%.
                    try:
                        count = float(fields[i-2])
                        # perf applies the event scale (64 bytes per CAS) and reports MiB.
                        count = count * 2**20 if fields[i-1] == "MiB" else count * 64
                        running = float(fields[i+2])
                    except (ValueError, IndexError):
                        print("Unavailable IMC event:", line, flush=True)
                        continue
                    if running < 95:
                        print("IMC counter multiplexing warning:", line, flush=True)
                    key = (fields[0], "read" if "read" in field else "write")
                    totals[key] = totals.get(key, 0) + count
            for (socket, direction), count in sorted(totals.items()):
                print(f"{file} {socket} DDR {direction}: {count/seconds/1e9:.2f} GB/s (system-wide, approximate window)", flush=True)


def profiled_completion(port, request, report, run, read_trace_clock, decode_perf=None):
    # Streaming supplies an independently measured steady-state decode window:
    # between received token events, not between prompt submission and response.
    payload = dict(request, stream=True)
    req = urllib.request.Request(f"http://127.0.0.1:{port}/completion",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    events = []
    final = None
    with OPENER.open(req, timeout=3600) as response:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            event = json.loads(data)
            events.append({"clock": clock_snapshot(read_trace_clock), "event": event})
            count = event.get("tokens_predicted")
            if decode_perf and isinstance(count, int) and not event.get("stop"):
                if count >= 8 and decode_perf.start is None:
                    decode_perf.begin(count)
                if count >= request["n_predict"] - 8:
                    decode_perf.stop(count)
            if event.get("timings"):
                final = event
    (report / f"stream-{run}.json").write_text(json.dumps(events, indent=2))
    require(final is not None, "Streaming response did not contain final timings")
    return final


def descendants(pid):
    # The GPU guard starts the profiler in a separate process group; walk
    # children rather than signaling the wrapper (which must flush its trace).
    todo = [pid]
    seen = set()
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        try:
            for task in Path(f"/proc/{p}/task").iterdir():
                todo.extend(int(x) for x in (task / "children").read_text().split())
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            pass
    return seen - {pid}


def server_pid(process, binary):
    servers = []
    for pid in descendants(process.pid):
        try:
            if Path(f"/proc/{pid}/exe").resolve(strict=True) == binary.resolve():
                servers.append(pid)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            pass
    require(len(servers) == 1, f"Expected exactly one profiled server, got {servers}")
    return servers[0]


def start_cpu_trace(pid, binary, report):
    symbols = subprocess.check_output(["nm", "--defined-only", str(binary)], text=True)
    names = [line.split()[-1] for line in symbols.splitlines()
             if len(line.split()) >= 3 and line.split()[-2] in ("t", "T")
             and "ggml_backend_cpu_graph_compute" in line.split()[-1]
             and "." not in line.split()[-1]]
    require(len(names) == 1, f"CPU graph symbol not unique: {names}")
    symbol = names[0]
    probe = (f'BEGIN {{ printf("READY\\n"); }} '
             f'uprobe:{binary}:{symbol} /pid == {pid}/ {{ @begin[tid] = nsecs; }} '
             f'uretprobe:{binary}:{symbol} /pid == {pid} && @begin[tid]/ '
             '{ printf("CPU %llu %llu\\n", @begin[tid], nsecs); delete(@begin[tid]); } '
             'END { clear(@begin); }')
    out = report / "cpu-graph.log"
    with out.open("w") as log:
        tracer = subprocess.Popen(["sudo", "-n", "bpftrace", "-q", "-B", "line",
                                   "-p", str(pid), "-e", probe],
                                  stdout=log, stderr=subprocess.STDOUT)
    try:
        def ready():
            require(tracer.poll() is None, "CPU trace exited: " + out.read_text(errors="replace"))
            return "READY" in out.read_text(errors="replace")
        wait_until(ready, 30, "CPU trace attachment timed out")
        return tracer
    except BaseException:
        if tracer.poll() is None:
            subprocess.run(["sudo", "-n", "kill", "-INT", str(tracer.pid)], check=False)
        raise


def finish_profile(process, binary, report):
    os.kill(server_pid(process, binary), signal.SIGTERM)
    # The wrapper deliberately exits with 77 after a successful profiler
    # exit, preventing the resident guard from relaunching the server.
    require(process.wait(timeout=300) == 77, "Profiler/guard did not finish cleanly")
    trace = report / "profile.json"
    require(trace.is_file() and trace.stat().st_size > 0, "Profiler produced no GPU trace")
    print("PROFILE:", trace, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gpus", default="0", help="Explicit physical HIP ordinals, e.g. 0 or 0,1,2")
    parser.add_argument("--model-dir", type=Path, default=Path.home() / "models/glm53-full-xs")
    parser.add_argument("--port", type=int, default=18193)
    parser.add_argument("--ctx", type=int, default=32768)
    parser.add_argument("--prompt-tokens", type=int, default=9323)
    parser.add_argument("--output-tokens", type=int, default=128)
    parser.add_argument("--prompt", type=Path)
    parser.add_argument("--tokens-file", type=Path, help="Reuse exact token IDs from a previous qualification")
    parser.add_argument("--decode-perf", action="store_true", help="Measure real decode via perf and system-wide IMC counters")
    parser.add_argument("--profile-cpu", action="store_true", help="Trace synchronous CPU graphs using bpftrace (requires sudo -n)")
    parser.add_argument("--rocprof", type=Path, help="Explicit path to ROCm 6.3.4 rocprof (isolated trace run)")
    parser.add_argument("--host-experts", action="store_true", help="Disable opportunistic GPU offload of host-weight operations")
    parser.add_argument("--threads", type=int, default=14)
    parser.add_argument("--batch-threads", type=int,
                        help="Default: --threads with MTP, else 28. With MTP the verify batch and the draft alternate;"
                             " different OpenMP team sizes rebuild the team per graph (1.4 instead of 3.9 t/s)")
    parser.add_argument("--mtp", type=int, default=1, metavar="N",
                        help="Draft N tokens per step with GLM-5.3's own MTP layer (0 = off)")
    parser.add_argument("--batch", type=int, default=512)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--stop-qwen", action="store_true")
    args = parser.parse_args()
    if args.batch_threads is None:
        args.batch_threads = args.threads if args.mtp > 0 else 28
    require(os.geteuid() != 0, "Run as MAG owner, not root")
    require(not args.profile_cpu or args.rocprof or args.decode_perf, "CPU graph trace requires streaming profile")
    if args.decode_perf:
        require(args.repeat == 1 and args.output_tokens >= 32, "Profile one run with >=32 output tokens")
        subprocess.run(["sudo", "-n", "perf", "--version"], check=True)
    read_trace_clock = None
    if args.rocprof:
        require(args.rocprof.is_absolute() and os.access(args.rocprof, os.X_OK), "Executable absolute rocprof path required")
        require(args.repeat == 1 and args.output_tokens >= 32, "Profile exactly one run with at least 32 generated tokens")
        read_trace_clock = trace_clock()
    require(not (args.prompt and args.tokens_file), "Choose prompt or exact token file, not both")
    fixed_tokens = None
    if args.tokens_file:
        fixed_tokens = json.loads(args.tokens_file.read_text())
        require(isinstance(fixed_tokens, list) and len(fixed_tokens) == args.prompt_tokens
                and all(type(t) is int and t >= 0 for t in fixed_tokens), "Invalid exact token file")
    require(re.fullmatch(r"\d+(,\d+){0,3}", args.gpus), "Invalid GPU list")
    devices = args.gpus.split(",")
    require(len(set(map(int, devices))) == len(devices), "Duplicate GPU ordinals")
    require(1024 <= args.port <= 65535 and args.port != 8193, "Use a separate test port")
    require(1 <= args.prompt_tokens < args.ctx and 1 <= args.output_tokens
            and args.prompt_tokens + args.output_tokens + 1 <= args.ctx, "Invalid context")
    require(1 <= args.repeat <= 5 and 1 <= args.batch <= 8192
            and args.threads > 0 and args.batch_threads > 0 and 0 <= args.mtp <= 4, "Invalid benchmark parameters")

    config = json.loads((LIB / "models.json").read_text())
    runtime = config["runtime"]
    rev = runtime["rev"]
    require(re.fullmatch("[a-f0-9]{40}", rev), "Invalid installed runtime revision")
    binary = Path(runtime["dir"]) / rev / "hip-gfx906/bin/llama-server"
    require(os.access(binary, os.X_OK) and (binary.parent / "source-commit").read_text().strip() == rev,
            "Pinned HIP runtime missing; build using ops/models/build-runtime.sh hip before stopping Qwen")
    model = verify_weights(args.model_dir.resolve())
    cpus = config["bots"]["qwen"]["cpus"]
    require(re.fullmatch(r"\d+(-\d+)?(,\d+(-\d+)?)*", cpus), "Invalid MAG CPU mask")
    report = Path.home() / ".local/state/mag-glm53-llamacpp" / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid()}")
    report.mkdir(parents=True, mode=0o700)
    slots = report / "guard"
    slots.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLAMA_ARG_", "GGML_", "HIP_", "HSA_", "ROCR_", "CUDA_")) and k != "GPU_DEVICE_ORDINAL"}
    env.update(HIP_VISIBLE_DEVICES=args.gpus, HSA_XNACK="0")
    device_names = ",".join(f"ROCm{i}" for i in range(len(devices)))
    # Reject invisible GPUs before stopping production or loading weights.
    listing = subprocess.run([str(binary), "--list-devices"], env=env, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True, timeout=30).stdout
    (report / "devices.log").write_text(listing)
    require(all(re.search(r"(?m)^\s*" + re.escape(d) + r":", listing) for d in device_names.split(",")),
            "Requested GPUs not visible to runtime:\n" + listing)
    command = [str(binary), "--model", str(model), "--alias", "glm53", "--host", "127.0.0.1",
               "--port", str(args.port), "--ctx-size", str(args.ctx), "--parallel", "1",
               "--threads", str(args.threads), "--threads-batch", str(args.batch_threads),
               "--device", device_names, "--split-mode", "layer", "--fit", "on",
               "--fit-target", "2048", "--fit-ctx", str(args.ctx), "--load-mode", "mmap",
               "--lazy-mode", "off", "--batch-size", str(args.batch), "--ubatch-size", str(args.batch),
               "--jinja", "--reasoning-format", "auto", "--no-ui", "--cache-ram", "0",
               "--log-verbosity", "4"]
    if args.host_experts:
        command.append("--no-op-offload")
    if args.mtp:
        # The nextn layer (blk.78) drafts; the full model verifies every token, so output is unchanged.
        command += ["--spec-type", "draft-mtp", "--spec-draft-n-max", str(args.mtp)]
    if args.rocprof:
        # Legacy AMD ROCProfiler v1 records real kernel and copy activity,
        # not just the host duration of HIP calls. Preserve runtime selection.
        help_text = subprocess.run([str(args.rocprof), "-h"], env=env, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30).stdout
        require("--sys-trace" in help_text, "rocprof lacks required system trace support")
        command = ["bash", "-c", '"$@"; rc=$?; if [ "$rc" -eq 0 ]; then exit 77; fi; exit "$rc"',
                   "mag-profile", str(args.rocprof), "--sys-trace", "--stats",
                   "-o", str(report / "profile.csv"), *command]
    # Use the reviewed guard from this checkout: installed releases may predate
    # --resident and misinterpret it as an executable. Both share the same MAG
    # GPU lock and Idol priority lock; do not replace the installed guard.
    guard_path = ROOT / "ops/models/gpu-guard.py"
    require(guard_path.is_file(), "Checkout GPU guard missing")
    guard = ["numactl", "--physcpubind=" + cpus, "--interleave=all", "python3", "-I",
             str(guard_path), str(slots), "--resident", *command]
    with socket.socket() as sock:
        # Like llama-server itself: TIME_WAIT sockets of a previous run do not block the port.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", args.port))
    (report / "launch.json").write_text(json.dumps({"runtime": rev, "command": command, "gpus": devices,
                                                  "source": subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()}, indent=2))
    print("Evidence:", report, flush=True)
    if not stopped():
        require(args.stop_qwen, "Stop Qwen via MAG or explicitly pass --stop-qwen")
        require(not status().get("mode_transaction"), "Backend transaction in progress")
        subprocess.run(["sudo", "-n", str(MODELD), "ctl", "qwen", "stop"], check=True)
        try:
            wait_until(stopped, 360, "Qwen did not stop; refusing to launch")
        except RuntimeError:
            print(json.dumps(stop_state(), indent=2), flush=True)
            raise
    require(stopped(), "Qwen not stopped")
    process = None
    cpu_trace = None
    decode_perf = None
    with (report / "server.log").open("w") as log:
        try:
            start = time.monotonic()
            print(f"Launching guarded HIP server; log: {report / 'server.log'}", flush=True)
            process = subprocess.Popen(guard, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            def ready():
                if process.poll() is not None:
                    print((report / "server.log").read_text(errors="replace")[-8000:], flush=True)
                    raise RuntimeError(f"GPU guard/server exited ({process.returncode}); see server.log")
                try:
                    return call(args.port, "/health", timeout=2).get("status") == "ok"
                except (OSError, ValueError):
                    return False
            wait_until(ready, 1800, "Runtime did not become ready")
            load_s = time.monotonic() - start
            print(f"READY after {load_s:.1f} s (includes guard acquisition and load)", flush=True)
            if args.profile_cpu:
                cpu_trace = start_cpu_trace(server_pid(process, binary), binary, report)
            if args.decode_perf:
                decode_perf = DecodePerf(server_pid(process, binary), report)
                if decode_perf.events:
                    # Observe other workloads before the request, without modifying them.
                    subprocess.run(["sudo", "-n", "env", "LC_ALL=C", "perf", "stat", "-a", "--per-socket", "-x", ",",
                                    "--no-big-num", "-e", ",".join(decode_perf.events), "-o",
                                    str(report / "idle.imc.csv"), "--", "sleep", "2"], check=False)
            tokens = fixed_tokens if fixed_tokens is not None else prompt_tokens(args.port, args.prompt, args.prompt_tokens)
            (report / "prompt-tokens.json").write_text(json.dumps(tokens))
            for i in range(args.repeat):
                require(stopped(), "Production Qwen restarted; aborting")
                request = {"prompt": tokens, "n_predict": args.output_tokens, "temperature": 0,
                           "seed": 42, "cache_prompt": False, "ignore_eos": True, "stream": False}
                began = time.monotonic()
                response = (profiled_completion(args.port, request, report, i+1, read_trace_clock, decode_perf) if (args.rocprof or args.decode_perf)
                            else call(args.port, "/completion", request, 3600))
                elapsed = time.monotonic() - began
                (report / f"response-{i+1}.json").write_text(json.dumps(response, indent=2))
                t = response["timings"]
                require(t["prompt_n"] >= args.prompt_tokens - 1 and t["predicted_n"] == args.output_tokens,
                        "Insufficient cold prompt or output tokens; inspect response")
                row = {"run": i+1, "gpus": args.gpus, "host_experts": args.host_experts, "threads": args.threads,
                       "cpu_mask": cpus, "load_s": load_s, "wall_s": elapsed,
                       "prompt_n": t["prompt_n"], "prefill_tps": t["prompt_per_second"],
                       "output_n": t["predicted_n"], "decode_tps": t["predicted_per_second"],
                       "mtp": args.mtp, "batch_threads": args.batch_threads,
                       "draft_n": t.get("draft_n", 0), "draft_accepted": t.get("draft_n_accepted", 0),
                       "target_25_tps": t["predicted_per_second"] >= 25}
                with (report / "measurements.jsonl").open("a") as out:
                    out.write(json.dumps(row) + "\n")
                print(json.dumps(row), flush=True)
            if decode_perf:
                decode_perf.show()
                if not args.rocprof:
                    return
            if args.rocprof:
                finish_profile(process, binary, report)
                if cpu_trace is not None:
                    cpu_trace.wait(timeout=30)
                    require("CPU " in (report / "cpu-graph.log").read_text(), "CPU graph trace is empty")
                print("Profile complete; inspect GPU activities and stream timestamps, no promotion.", flush=True)
                return
            # Exercise the actual OpenAI-compatible chat path separately, without forcing a long answer.
            chat = call(args.port, "/v1/chat/completions",
                        {"model": "glm53", "messages": [{"role": "user", "content": "Reply with the result of 17 + 25."}],
                         "max_tokens": 128, "temperature": 0, "stream": False}, 600)
            (report / "chat-smoke.json").write_text(json.dumps(chat, indent=2))
            require(bool(chat.get("choices")), "Chat endpoint returned no choices")
            print("Benchmark complete. Review evidence; no automatic production promotion.", flush=True)
        finally:
            if decode_perf is not None:
                decode_perf.stop()
            if process is not None and process.poll() is None:
                # The MAG guard owns and reaps its child process and releases the GPU lock.
                os.killpg(process.pid, signal.SIGTERM)
                process.wait()
            if cpu_trace is not None and cpu_trace.poll() is None:
                subprocess.run(["sudo", "-n", "kill", "-INT", str(cpu_trace.pid)], check=False)
                cpu_trace.wait(timeout=30)
            print("Qwen remains stopped; use the existing MAG controls to select/start a backend.", flush=True)


if __name__ == "__main__":
    main()
