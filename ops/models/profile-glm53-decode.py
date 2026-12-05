#!/usr/bin/env python3
"""Profile a short, real GLM-5.3 decode on MAG's single MI50.

Uses AMD's matching 6.3.4 legacy ROCProfiler and ROCTracer from the official
repository. Extracts only profiler packages into a private directory; does
not install system packages, change the runtime, or download model weights.
"""
import argparse
import collections
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request

BASE = "https://repo.radeon.com/rocm/apt/6.3.4/"
PACKAGES = ("rocprofiler", "rocprofiler-plugins", "roctracer")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def download(url):
    with urllib.request.urlopen(url, timeout=90) as response:
        return response.read()


def prepare():
    base = Path.home() / ".local/share/mag-rocm-profiler-6.3.4"
    base.mkdir(parents=True, exist_ok=True)
    root = base / "root"
    index = gzip.decompress(download(BASE + "dists/noble/main/binary-amd64/Packages.gz")).decode()
    records = []
    for stanza in index.split("\n\n"):
        records.append(dict(line.split(": ", 1) for line in stanza.splitlines()
                            if ": " in line and not line.startswith(" ")))
    for package in PACKAGES:
        matches = [r for r in records if r.get("Package") == package
                   and r.get("Architecture") == "amd64" and "60304" in r.get("Version", "")]
        require(len(matches) == 1, f"Ambiguous/missing official ROCm package: {package}")
        r = matches[0]
        filename = Path(r["Filename"]).name
        deb = base / filename
        if not deb.is_file() or hashlib.sha256(deb.read_bytes()).hexdigest() != r["SHA256"]:
            print("Fetching", filename, flush=True)
            data = download(BASE + r["Filename"].lstrip("./"))
            require(hashlib.sha256(data).hexdigest() == r["SHA256"], f"Checksum mismatch: {filename}")
            deb.write_bytes(data)
        subprocess.run(["dpkg-deb", "-x", str(deb), str(root)], check=True)
    profilers = [p for p in root.glob("opt/rocm*/bin/rocprof") if p.is_file()]
    # Ignore duplicate symlinks to the same executable.
    profilers = sorted(set(p.resolve() for p in profilers))
    require(len(profilers) == 1, f"Expected one extracted rocprof: {profilers}")
    profiler = profilers[0]
    prefix = profiler.parent.parent
    runtime = (Path.home() / "idol-mi50/rocm-6.3.4/current").resolve()
    require((runtime / "lib/libamdhip64.so.6").is_file(), f"Existing HIP 6.3.4 missing: {runtime}")
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join((str(prefix / "bin"), str(runtime / "bin"), env.get("PATH", "")))
    env["LD_LIBRARY_PATH"] = os.pathsep.join((str(prefix / "lib"), str(runtime / "lib"),
                                             env.get("LD_LIBRARY_PATH", "")))
    env["ROCM_PATH"] = str(prefix)
    env["HIP_PATH"] = str(runtime)
    # ROCProfiler v1's launcher checks for the enumerator in its own bin
    # directory BEFORE parsing any arguments (even -h). PATH alone is not
    # enough. MAG's existing ROCm extraction already includes rocminfo.
    for name in ("rocm_agent_enumerator", "rocminfo"):
        src = runtime / "bin" / name
        dst = prefix / "bin" / name
        require(src.is_file() and os.access(src, os.X_OK), f"Missing ROCm helper: {src}")
        if not dst.exists():
            dst.symlink_to(src)
    env["HIP_VISIBLE_DEVICES"] = "0"
    env["HSA_XNACK"] = "0"
    help_run = subprocess.run([str(profiler), "-h"], env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    (base / "rocprof-help.log").write_text(help_run.stdout)
    require("--sys-trace" in help_run.stdout,
            "ROCProfiler preflight failed:\n" + help_run.stdout)
    print("ROCProfiler command preflight OK", flush=True)
    return profiler, env


def union(intervals):
    merged = []
    for a, b in sorted(intervals):
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def duration(intervals):
    return sum(b - a for a, b in union(intervals))


def classify_trace(report):
    stream = json.loads((report / "stream-1.json").read_text())
    received = [(row["event"]["tokens_predicted"], row["clock"])
                for row in stream if not row["event"].get("stop")
                and isinstance(row["event"].get("tokens_predicted"), int)]
    require(received, "No token-counted streaming events")
    maximum = max(n for n, _ in received)
    first = next((item for item in received if item[0] >= 8), None)
    last = next((item for item in received if item[0] >= maximum - 8), None)
    require(first and last and last[0] - first[0] >= 16, "Insufficient steady-state decode events")
    n = last[0] - first[0]
    ca, cb = first[1], last[1]
    lo, hi = ca["trace_ns"] / 1000, cb["trace_ns"] / 1000
    require(hi > lo, "Invalid tracer clock window")
    mono_delta = cb["monotonic_ns"] - ca["monotonic_ns"]
    require(abs((hi-lo)*1000 - mono_delta) < max(10_000_000, mono_delta*0.001),
            "ROCTracer and monotonic clocks diverge")
    trace = json.loads((report / "profile.json").read_text())
    events = trace["traceEvents"] if isinstance(trace, dict) else trace
    process_names = {str(e["pid"]): str(e.get("args", {}).get("name", ""))
                     for e in events if e.get("ph") == "M" and e.get("name") == "process_name"}
    thread_names = {(str(e["pid"]), str(e["tid"])): str(e.get("args", {}).get("name", ""))
                    for e in events if e.get("ph") == "M" and e.get("name") == "thread_name"}
    intervals = {"GPU kernel": [], "GPU copy": [], "CPU graph": []}
    groups = collections.defaultdict(list)
    by_name = collections.defaultdict(list)

    def clip(a, b):
        return max(lo, a), min(hi, b)

    for e in events:
        if e.get("ph") != "X" or "dur" not in e or "ts" not in e:
            continue
        start = float(e["ts"])
        a, b = clip(start, start + float(e["dur"]))
        if b <= a:
            continue
        pid = str(e.get("pid"))
        name = str(e.get("name", ""))
        group = process_names.get(pid, "pid=" + pid)
        thread = thread_names.get((pid, str(e.get("tid"))), "")
        groups[group].append((a, b))
        by_name[(group, name)].append((a, b))
        # Do not mistake host hipMemcpy/hipLaunchKernel API time for GPU activity.
        if (re.match(r"^Copy(?:Host|Device|HtoD|DtoH|DtoD)", name, re.I)
                or re.search(r"\bcopy\b", group, re.I) and not re.match(r"^(hip|hsa)_?", name, re.I)):
            intervals["GPU copy"].append((a, b))
        elif re.search(r"\bGPU[\s_-]*\d+\b", group + " " + thread, re.I):
            intervals["GPU kernel"].append((a, b))
    # CPU uprobe times use Linux CLOCK_MONOTONIC. Convert using the clocks
    # sampled on both sides of the actual decode window, not a guessed offset.
    def convert(ns):
        return lo + (ns - ca["monotonic_ns"]) * (hi-lo) / mono_delta
    for line in (report / "cpu-graph.log").read_text().splitlines():
        m = re.fullmatch(r"CPU (\d+) (\d+)", line)
        if m:
            a, b = clip(convert(int(m[1])), convert(int(m[2])))
            if b > a:
                intervals["CPU graph"].append((a, b))
    track_summary = {name: round(duration(spans) / n / 1000, 3)
                     for name, spans in sorted(groups.items())}
    print("Trace tracks (ms/token, may overlap):", json.dumps(track_summary), flush=True)
    require(intervals["GPU kernel"], "No recognized GPU kernel track in token window; inspect raw trace")
    require(intervals["CPU graph"], "No CPU graph intervals in token window; inspect raw trace")
    # Disjoint wall-clock partition. Concurrent operations are assigned to a
    # combined category, never counted multiple times as sequential latency.
    edges = collections.defaultdict(list)
    for name, spans in intervals.items():
        for a, b in union(spans):
            edges[a].append((name, True))
            edges[b].append((name, False))
    edges[lo]
    edges[hi]
    active = set()
    parts = collections.defaultdict(float)
    previous = lo
    for t in sorted(edges):
        label = " + ".join(sorted(active)) if active else "unattributed (no traced GPU/CPU graph)"
        parts[label] += t - previous
        for name, start in edges[t]:
            if start:
                active.add(name)
            else:
                active.discard(name)
        previous = t
    summary = {
        "tokens_in_window": n,
        "wall_ms_per_token": round((hi-lo)/n/1000, 3),
        "exclusive_ms_per_token": {k: round(v/n/1000, 3)
                                    for k, v in sorted(parts.items(), key=lambda p: -p[1])},
        "top_operations_ms_per_token_inclusive": [
            {"track": k[0], "operation": k[1], "ms": round(duration(v)/n/1000, 3), "count": len(v)}
            for k, v in sorted(by_name.items(), key=lambda p: -duration(p[1]))[:20]],
        "trace_tracks_ms_per_token_inclusive": track_summary,
        "note": "CPU graph includes memory stalls; host waits may overlap GPU work. Unattributed time is not automatically CPU compute."
    }
    (report / "decode-budget.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens-file", type=Path, required=True)
    parser.add_argument("--prompt-tokens", type=int, default=128)
    parser.add_argument("--output-tokens", type=int, default=64)
    parser.add_argument("--host-experts", action="store_true")
    args = parser.parse_args()
    require(args.prompt_tokens > 0 and args.output_tokens >= 32, "Invalid profile length")
    tokens = json.loads(args.tokens_file.read_text())
    require(isinstance(tokens, list) and len(tokens) >= args.prompt_tokens
            and all(type(t) is int and t >= 0 for t in tokens), "Invalid token file")
    subprocess.run(["sudo", "-n", "true"], check=True)
    profiler, env = prepare()
    benchmark = Path(__file__).with_name("qualify-glm53-llamacpp.py")
    with tempfile.TemporaryDirectory(prefix="mag-glm-profile-") as tmp:
        token_path = Path(tmp) / "tokens.json"
        token_path.write_text(json.dumps(tokens[:args.prompt_tokens]))
        command = [sys.executable, str(benchmark), "--gpus", "0", "--rocprof", str(profiler),
                   "--profile-cpu", "--tokens-file", str(token_path), "--prompt-tokens", str(args.prompt_tokens),
                   "--output-tokens", str(args.output_tokens), "--repeat", "1", "--stop-qwen"]
        if args.host_experts:
            command.append("--host-experts")
        report = None
        with subprocess.Popen(command, env=env, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, bufsize=1) as proc:
            for line in proc.stdout:
                print(line, end="", flush=True)
                if line.startswith("Evidence: "):
                    report = Path(line.split(": ", 1)[1].strip())
            require(proc.wait() == 0, f"Profile failed; see {report}")
        require(report is not None, "Missing profile evidence directory")
        classify_trace(report)


if __name__ == "__main__":
    main()
