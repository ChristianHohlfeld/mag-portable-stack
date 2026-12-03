#!/usr/bin/env python3
"""Explicit GLM-5.3 Full candidate preparation and guarded launch; no downloads."""
import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import itertools
import json
import os
from pathlib import Path
import re
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import time

REV = "38f1b77fdf4230abe6cffd8d6ea2a4b59ec01dda"
MODEL_REV = "346b3591c7f28d1a23716f97a065ecf12ec14771"
MODEL_REPO = "unsloth/GLM-5.3-GGUF"
SIZES = [9428677, 49223976800, 49143176640, 49143176640, 49143176640, 41914650304]
HASHES = [
    "88ec1b9e924bbfe2f5e210bcedb5146aefca41567cdc021c344b253cb733b21d",
    "fc036c1c96f30d0b8fa334339cd1f9c68b1a3ab7fbc9440ee92df2a65b2a5e11",
    "684b069f8e7a6b28ba04dc2a4d63757db4270bdad95ac931cd013394c638b4da",
    "10c735d4af5d923adff14edb9bfbef63e5dce6187720c5db08a45f630638eccb",
    "69ee92423d65605f3b7b07744492d42fd85c0fd898127cb23a44f213823f4cff",
    "b8f96f7183eba431e047c52adab9091b3e465819c83c8c42ed94697b63507708",
]
NAMES = [f"GLM-5.3-UD-IQ2_M-{i:05d}-of-00006.gguf" for i in range(1, 7)]
XS_REV = "2fb34fe0d9398f33782b6ece7dca1bb798f8b168"
XS_NAMES = [f"GLM-5.3-Maya-XS-{i:05d}-of-00004.gguf" for i in range(1, 5)]
XS_SIZES = [47680896576, 47406972992, 47620593024, 27281804864]
XS_HASHES = [
    "3c9b12e7d36c675e961185cd947841f650745abcb746b4c5042c2e97212cf75c",
    "3be4fd84c71938ab39a6834c8e70aba411e766b80fb68cd48c5f95d8b6bb16d8",
    "26ac27adf0d5d441aa10daf3cfb7eb7745447be26a8bce4cbdc7794f4c093fad",
    "ef968744e05d5f062e203dc22146700db00e35c80655cc4880cfeee047500c26",
]
GIB = 1 << 30
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", re.ASCII)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def quant_info(quant):
    # Both immutable model manifests come from G53_MODELS in pinned Maya maya.py.
    if quant == "iq2":
        return NAMES, SIZES, HASHES, MODEL_REPO, MODEL_REV, "UD-IQ2_M", "UD-IQ2_M"
    if quant == "xs":
        return XS_NAMES, XS_SIZES, XS_HASHES, "peasantsmith/GLM-5.3-Maya-GGUF", XS_REV, "Maya-XS", "Maya-XS"
    raise ValueError("Unknown Full GLM quantization")


def sha(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def identity(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode), f"Not a regular file: {path}")
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def verified_file(path, expected=None, size=None):
    before = identity(path)
    if size is not None:
        require(before[2] == size, f"Wrong size: {path}")
    digest = sha(path)
    require(before == identity(path), f"File changed during verification: {path}")
    require(expected is None or expected == digest, f"SHA256 mismatch: {path}")
    return {"identity": before, "sha256": digest}


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".mag-maya-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path):
    return json.loads(path.read_text())


def clean_env():
    # Ignore inherited visibility, tuning, and quality-altering Turbo settings.
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("MAYA_", "STRATA_"))
            and k not in ("HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES",
                          "CUDA_VISIBLE_DEVICES", "GPU_DEVICE_ORDINAL", "HSA_OVERRIDE_GFX_VERSION",
                          "PYTHONPATH", "PYTHONHOME", "LD_PRELOAD", "LD_LIBRARY_PATH")}


def load_topology():
    spec = importlib.util.spec_from_file_location(
        "mi50_topology", Path(__file__).with_name("mi50-topology.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_bdfs(bdfs):
    require(1 <= len(bdfs) <= 4 and len(bdfs) == len(set(bdfs))
            and all(isinstance(b, str) and BDF.fullmatch(b) for b in bdfs),
            "Select one to four distinct full PCI BDFs")


def check_devices(bdfs, transfer="native"):
    validate_bdfs(bdfs)
    require(transfer in ("native", "staged"), "Unknown transfer policy")
    topo = load_topology()
    nodes = []
    for b in bdfs:
        node, issues = topo.inspect_device(Path("/sys/bus/pci/devices"), b, require_peer=transfer == "native" and len(bdfs) > 1)
        require(not issues, f"{b}: " + "; ".join(issues))
        nodes.append(node)
    require(all(node >= 0 for node in nodes), "Every MI50 needs a known NUMA node")
    return tuple(nodes)


def runtime_check(runtime):
    require((runtime / "ready").read_text().strip() == REV, "Pinned Maya build not ready")
    for p in (runtime / "build/maya", runtime / "hip-inventory", runtime / "peer-test"):
        require(p.is_file() and os.access(p, os.X_OK), f"Missing executable: {p}")
    require(subprocess.check_output(["git", "-C", str(runtime / "src"), "rev-parse", "HEAD"],
                                    text=True).strip() == REV, "Wrong Maya source revision")
    subprocess.run(["git", "-C", str(runtime / "src"), "diff", "--quiet", "HEAD"], check=True)


# Conservative capacity floor for the pinned Full IQ2_M model, not a fit
# guarantee. Retain OS/other MAG services' RAM and reserve device workspace.
HOST_HEADROOM = 32 * GIB
GPU_WORKSPACE = 6 * GIB
KV_BYTES_PER_TOKEN = 64352  # pinned upstream docs/GLM53.md, INT8 resident KV


def required_host_ram(vram, ctx, quant="iq2"):
    require(vram and all(v >= 0 for v in vram), "Invalid VRAM inventory")
    require(8192 <= ctx <= 524288, "Invalid context capacity")
    usable = max(0, sum(max(0, v - GPU_WORKSPACE) for v in vram)
                 - ctx * KV_BYTES_PER_TOKEN)
    return max(0, sum(quant_info(quant)[1]) + 8 * GIB - usable) + HOST_HEADROOM


def parse_mem_available(text):
    match = re.search(r"^MemAvailable:\s+(\d+) kB$", text, re.M)
    require(match, "Cannot establish host RAM availability")
    return int(match.group(1)) * 1024


def mem_available():
    return parse_mem_available(Path("/proc/meminfo").read_text())


def capacity_check(devices, ctx, idle=False, quant="iq2"):
    vram = []
    for b in devices:
        p = Path("/sys/bus/pci/devices") / b
        total = int((p / "mem_info_vram_total").read_text())
        used = int((p / "mem_info_vram_used").read_text()) if idle else 0
        require(0 <= used <= total, "Invalid VRAM usage")
        vram.append(total - used)
    need = required_host_ram(vram, ctx, quant)
    available = mem_available()
    print(f"RAM capacity floor: {need/GIB:.1f} GiB available required; {available/GIB:.1f} GiB available",
          flush=True)
    require(available >= need, "Insufficient available RAM for Full model without SSD offload; use hardware-only")
    return need


def choose_devices(available, count, inspect=check_devices):
    """Fixed cardinality; prefer the fewest NUMA islands, never reduce count."""
    require(1 <= count <= 4 and len(available) >= count, "Requested GPU count not available")
    require(len(available) == len(set(available)) and all(BDF.fullmatch(b) for b in available),
            "Invalid physical GPU inventory")
    choices = []
    for cards in itertools.combinations(sorted(available), count):
        try:
            with contextlib.redirect_stdout(sys.stderr):
                nodes = inspect(cards)
            choices.append((len(set(nodes)), cards, nodes))
        except (OSError, ValueError, IndexError):
            continue
    require(choices, "No hardware-safe layout for requested count")
    _, cards, nodes = min(choices)
    return list(cards), list(nodes)


def inventory_mapping(runtime, env):
    rows = subprocess.check_output([str(runtime / "hip-inventory")], env=env, text=True, timeout=30)
    mapping = {}
    for line in rows.splitlines():
        ordinal, bdf, arch = line.split()
        if arch.split(":")[0] == "gfx906":
            bdf = bdf.lower()
            require(BDF.fullmatch(bdf) and bdf not in mapping, "Invalid or duplicate HIP PCI identity")
            mapping[bdf] = int(ordinal)
    require(len(set(mapping.values())) == len(mapping), "Duplicate HIP ordinal")
    return mapping


def discover(a):
    runtime_check(a.runtime)
    env = clean_env()
    env["LD_LIBRARY_PATH"] = str(Path((a.runtime / "rocm-path").read_text().strip()) / "lib")
    mapping = inventory_mapping(a.runtime, env)
    count = len(mapping) if a.gpus == "auto" else int(a.gpus)
    cards, nodes = choose_devices(list(mapping), count, lambda cards: check_devices(cards, a.transfer))
    print(json.dumps({"devices": cards, "numa_nodes": nodes, "gpu_count": count,
                      "available_ram_bytes": mem_available(), "transfer": a.transfer}))


def capacity(a):
    check_devices(a.bdfs, a.transfer)
    capacity_check(a.bdfs, a.ctx, quant=a.quant)


def profiles(bdfs, nodes=None):
    # A finite, root-configured whitelist. No request can inject shell/env flags.
    validate_bdfs(bdfs)
    nodes = tuple(nodes) if nodes is not None else (0,) * len(bdfs)
    require(len(nodes) == len(bdfs) and all(type(n) is int and n >= 0 for n in nodes), "Invalid NUMA inventory")
    result = {}
    for mask in range(1, 1 << len(bdfs)):
        devices = [b for i, b in enumerate(bdfs) if mask & (1 << i)]
        selected_nodes = sorted({nodes[i] for i in range(len(bdfs)) if mask & (1 << i)})
        for policy in (("interleave", "local") if len(selected_nodes) == 1 else ("interleave",)):
            for ctx in (8192, 32768, 131072, 262144, 524288):
                if ctx == 524288 and len(devices) < 3:
                    continue
                # Single-card long contexts leave too little room for weights and prefill.
                if len(devices) == 1 and ctx > 32768:
                    continue
                for mtp in (False, True):
                    base = f"g{mask}-{policy[0]}-{ctx//1024}-{'m' if mtp else 'n'}"
                    for lane in (("auto", 0, 8, 14) if policy == "local" else ("auto", 0, 8, 14, 28)):
                        key = base if lane == "auto" else f"{base}-c{lane}"
                        result[key] = {"devices": devices, "host_policy": policy, "ctx": ctx,
                                       "numa_nodes": selected_nodes,
                                       "room_ctx": ctx - min(8192, ctx // 4), "mtp": mtp, "cpu_lane": lane,
                                       "label": f"{len(devices)}× MI50 · {','.join(str(i+1) for i in range(len(bdfs)) if mask & (1<<i))} · {policy} · {ctx//1024}K · CPU {lane} · MTP {'on' if mtp else 'off'}"}
                    # Native llama.cpp (pinned HIP runtime) on the same shards: dense weights
                    # and as many layers as fit on the cards (layer split, --fit), the routed
                    # experts they cannot hold on the CPU with RAM interleaved over all nodes.
                    # One card qualified 2026-12-02; more cards move host experts onto the GPUs.
                    # Several cards leave fewer host experts per token; all 28 CPUs of the
                    # mask then decode faster than 14 (4.0-4.1 vs 3.0 t/s, 2 cards, 2026-12-03).
                    if policy == "interleave" and ctx == 32768:
                        threads = 14 if len(devices) == 1 else 28
                        result[f"{base}-ll"] = {
                            "devices": devices, "host_policy": policy, "ctx": ctx, "numa_nodes": selected_nodes,
                            "room_ctx": ctx - min(8192, ctx // 4), "mtp": mtp, "cpu_lane": "auto",
                            "engine": "llamacpp", "threads": threads,
                            "label": f"{len(devices)}× MI50 · llama.cpp nativ · {ctx//1024}K · {threads} Threads · MTP {'on' if mtp else 'off'}"}
    return result


def pack_paths(pack):
    files = []
    require(pack.is_dir() and not pack.is_symlink(), "Invalid pack directory")
    for p in sorted(pack.rglob("*")):
        require(not p.is_symlink(), f"Symlink in derived pack: {p}")
        if p.is_file():
            files.append(p)
        else:
            require(p.is_dir(), f"Unexpected pack entry: {p}")
    for name in ("index.txt", "native_experts.txt", "dense.bin",
                 "tokenizer/vocab.json", "tokenizer/chat_template.jinja"):
        require(pack / name in files, f"Missing pack component: {name}")
    with (pack / "index.txt").open() as f:
        header = "".join(itertools.takewhile(lambda line: line.startswith("#"), f))
    require("# glm-dsa:" in header, "Not a GLM-5.3 Full pack")
    return files


def download(a):
    names, sizes, hashes, repo, revision, folder, _ = quant_info(a.quant)
    model = a.model_dir.absolute()
    model.mkdir(parents=True, exist_ok=True)
    require(not model.is_symlink(), "Refuse symlinked model directory")
    # Explicit command, exactly one writer; never overwrite existing weights.
    with (model / ".mag-download.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        remaining = 0
        for name, size in zip(names, sizes):
            final, part = model / name, model / (name + ".part")
            if final.exists() or final.is_symlink():
                require(identity(final)[2] == size, f"Wrong size: {final}")
                continue
            have = identity(part)[2] if part.exists() or part.is_symlink() else 0
            require(have <= size, f"Oversized partial file: {part}")
            remaining += size - have
        # Reserve disk space for dense pack and OS. This is a conservative floor,
        # not a promise of the exact final pack size.
        free = shutil.disk_usage(model).free
        require(free >= remaining + 32 * GIB,
                f"Insufficient disk: {free/GIB:.1f} GiB free; need {remaining/GIB:.1f} GiB remaining weights + 32 GiB reserve")
        # A completed pack already records verified shard hashes and identities.
        # Reuse it under the same writer lock; changed artifacts fail closed.
        manifest = model / "mag-maya-manifest.json"
        pack = model / "mag-maya-pack"
        if manifest.exists() or manifest.is_symlink() or pack.exists() or pack.is_symlink():
            validate_manifest({"manifest": str(manifest), "manifest_sha256": sha(manifest), "quant": a.quant})
            print("Verified existing Maya manifest; no weight rehash or download needed.", flush=True)
            return
        for name, size, digest in zip(names, sizes, hashes):
            final = model / name
            if final.exists() or final.is_symlink():
                verified_file(final, digest, size)
                continue
            part = model / (name + ".part")
            if part.exists() or part.is_symlink():
                require(identity(part)[2] <= size, f"Oversized partial file: {part}")
            if not part.exists() or part.stat().st_size != size:
                url = f"https://huggingface.co/{repo}/resolve/{revision}/{folder}/{name}"
                subprocess.run(["curl", "--fail", "--location", "--retry", "3",
                                "--continue-at", "-", "--output", str(part), url],
                               env=clean_env(), check=True)
            verified_file(part, digest, size)
            os.link(part, final)  # atomically refuse an existing destination
            part.unlink()
            print(f"Verified {final}", flush=True)


def prepare(a):
    model = a.model_dir.absolute()
    require(model.is_dir() and not model.is_symlink(), "Model directory missing")
    with (model / ".mag-download.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prepare_locked(a)


def prepare_locked(a):
    names, sizes, hashes, _, revision, _, label = quant_info(a.quant)
    runtime, model, python = map(lambda p: p.absolute(), (a.runtime, a.model_dir, a.python))
    nodes = check_devices(a.bdfs, a.transfer)
    runtime_check(runtime)
    if a.transfer == "staged" and len(a.bdfs) > 1:
        require(staged_test_path(runtime).is_file() and os.access(staged_test_path(runtime), os.X_OK),
                "Build the staged-transfer parity executable first")
    require(python.is_file() and os.access(python, os.X_OK), "Dedicated Maya Python missing")
    require(model.is_dir() and not model.is_symlink(), "Model directory missing")
    require({p.name for p in model.glob("*.gguf")} == set(names), "Expected exactly the selected pinned GGUF shards")
    pack = model / "mag-maya-pack"
    manifest = model / "mag-maya-manifest.json"
    if pack.exists() or manifest.exists():
        # The verified weights are independent of GPU count; keep them across upgrades.
        validate_manifest({"manifest": str(manifest), "manifest_sha256": sha(manifest), "quant": a.quant})
    else:
        entries = {}
        for n, size, digest in zip(names, sizes, hashes):
            print(f"Verifying {n}", flush=True)
            entries[n] = verified_file(model / n, digest, size)
        pack = model / "mag-maya-pack"
        require(not pack.exists(), "Pack already exists; use a separate reviewed directory for a new pack")
        temp = Path(tempfile.mkdtemp(prefix=".mag-pack-", dir=model))
        env = clean_env()
        env["MAYA_GGUF_PY"] = str(runtime / "ggml/gguf-py")
        subprocess.run([str(python), str(runtime / "src/tools/iq_pack.py"),
                        "--gguf", str(model / names[0]), "--out", str(temp), "--compat-bf16"],
                       env=env, check=True)
        pack_paths(temp)
        # Match the pinned upstream pack_step's sources.json format.
        atomic_json(temp / "sources.json", {"files": [
            {"name": n, "size": size, "mtime_ns": (model / n).stat().st_mtime_ns}
            for n, size in zip(names, sizes)]})
        for n in names:
            require(identity(model / n) == entries[n]["identity"], f"Shard changed while packing: {n}")
        # No replacement or deletion of model data; failed pack builds stay isolated.
        temp.rename(pack)
        for p in pack_paths(pack):
            entries[str(p.relative_to(model))] = verified_file(p)
        manifest = model / "mag-maya-manifest.json"
        require(not manifest.exists(), "Manifest already exists; refuse replacement")
        atomic_json(manifest, {"schema": 1, "model_revision": revision, "source_revision": REV, "files": entries})
    default_ctx = 32768 if len(a.bdfs) == 1 else 131072
    default_profile = f"g{(1 << len(a.bdfs))-1}-i-{default_ctx//1024}-m"
    out = {"gpu_runtime_variant": "maya-glm53", "label": f"GLM-5.3 Full 744B · {label}" + (" · host-staged" if a.transfer == "staged" else ""),
           "gpu": "mi50", "thinking_control": "toggle", "cpus": a.cpus, "threads": 28,
           "ctx": default_ctx, "room_ctx": default_ctx - min(8192, default_ctx // 4),
           "model": {"path": str(model / names[0]), "local": True, "size": sizes[0], "sha256": hashes[0]},
           "maya": {"quant": a.quant, "runtime": str(runtime), "python": str(python), "manifest": str(manifest),
                    "manifest_sha256": sha(manifest), "devices": a.bdfs, "numa_nodes": list(nodes),
                    "transfer": a.transfer},
           "hardware_profiles": profiles(a.bdfs, nodes), "default_hardware_profile": default_profile,
           "args": [], "mtp_args": []}
    require(not a.output.exists(), "Candidate output already exists")
    atomic_json(a.output, out)
    print(f"Prepared {a.output}; no running configuration changed.")


def validate_manifest(cfg):
    names, sizes, hashes, _, revision, _, _ = quant_info(cfg.get("quant", "iq2"))
    path = Path(cfg["manifest"])
    require(sha(path) == cfg["manifest_sha256"], "Pinned manifest changed")
    m = read_json(path)
    require(m["schema"] == 1 and m["model_revision"] == revision and m["source_revision"] == REV,
            "Wrong model or runtime manifest")
    root = path.parent
    pack = root / "mag-maya-pack"
    expected = set(names) | {str(p.relative_to(root)) for p in pack_paths(pack)}
    require(set(m["files"]) == expected, "Manifest coverage changed")
    require({p.name for p in root.glob("*.gguf")} == set(names), "Unexpected GGUF shard set")
    for n, size, digest in zip(names, sizes, hashes):
        row = m["files"][n]
        require(row["sha256"] == digest and row["identity"][2] == size, f"Unpinned shard: {n}")
    for name, row in m["files"].items():
        require(identity(root / name) == row["identity"], f"Artifact changed, re-verify before launch: {name}")
    return pack


def cpu_set(s):
    out = set()
    for part in s.split(","):
        a, sep, b = part.partition("-")
        lo, hi = int(a), int(b) if sep else int(a)
        require(0 <= lo <= hi < 4096, "Invalid CPU list")
        out.update(range(lo, hi+1))
    return out


def hardware_command(profile, spec, nodes, required_ram=None):
    cpus = cpu_set(spec["cpus"]) & os.sched_getaffinity(0)
    headroom = HOST_HEADROOM
    if profile["host_policy"] == "local":
        require(len(set(nodes)) == 1, "Local memory binding requires one GPU NUMA island")
        node = nodes[0]
        cpus &= cpu_set(Path(f"/sys/devices/system/node/node{node}/cpulist").read_text().strip())
        mem = Path(f"/sys/devices/system/node/node{node}/meminfo").read_text()
        match = re.search(r"MemFree:\s+(\d+) kB", mem)
        require(match, "Cannot establish local NUMA free RAM")
        local_free = int(match.group(1)) * 1024
        require(required_ram is not None and local_free >= required_ram,
                "Local NUMA RAM headroom too small; select explicit interleave profile")
        # Upstream sizes its pinned RAM pool from machine-wide availability.
        # Leave remote-node memory out of that budget when binding locally.
        headroom += max(0, mem_available() - local_free)
        memory = f"--membind={node}"
    else:
        require(profile["host_policy"] == "interleave", "Unknown memory policy")
        memory = "--interleave=all"
    require(cpus, "No allowed CPUs for selected hardware policy")
    require(profile["cpu_lane"] == "auto" or profile["cpu_lane"] <= len(cpus),
            "Requested CPU expert lanes exceed allowed CPUs")
    return ["numactl", "--physcpubind=" + ",".join(map(str, sorted(cpus))), memory], (headroom + GIB - 1) // GIB


def qualification_profiles(spec, ctx, policy, tune_cpu=False, required_ram=None):
    """Fixed GPU set; compare eligible NUMA placements, never change count."""
    cfg = spec["maya"]
    bdfs, nodes = cfg["devices"], tuple(cfg["numa_nodes"])
    valid = profiles(bdfs, nodes)
    require(spec["hardware_profiles"] == valid, "Candidate hardware profile schema changed")
    transfer = cfg.get("transfer", "native")
    require(tuple(check_devices(bdfs, transfer)) == nodes, "GPU NUMA placement changed")
    need = required_ram if required_ram is not None else capacity_check(bdfs, ctx, idle=True, quant=cfg.get("quant", "iq2"))
    mask = (1 << len(bdfs)) - 1
    selected = []
    rejected = []
    for mode in ("local", "interleave"):
        if policy != "auto" and mode != policy:
            continue
        base = f"g{mask}-{mode[0]}-{ctx//1024}"
        for mtp in ("n", "m"):
            for lane in (("auto", 0, 8, 14, 28) if tune_cpu else ("auto",)):
                pid = f"{base}-{mtp}" + ("" if lane == "auto" else f"-c{lane}")
                if pid not in valid:
                    continue
                try:
                    hardware_command(valid[pid], spec, nodes, need)
                except (OSError, ValueError) as exc:
                    rejected.append({"profile": pid, "reason": str(exc)})
                    continue
                selected.append(pid)
    require(selected, "No feasible fixed-count profile for requested NUMA policy/context: " + str(rejected))
    return {"profiles": selected, "rejected": rejected, "devices": bdfs,
            "numa_nodes": list(nodes), "ctx": ctx, "required_ram_bytes": need, "transfer": transfer}


def plan(a):
    spec = read_json(a.config)["bots"]["qwen"]
    require(spec["gpu_runtime_variant"] == "maya-glm53", "Maya is not configured")
    with contextlib.redirect_stdout(sys.stderr):
        result = qualification_profiles(spec, a.ctx, a.numa, a.tune_cpu)
    print(json.dumps(result))


def staged_test_path(runtime):
    return runtime / "parity-build/staged-test"


def transfer_command(runtime, left, right, transfer):
    if transfer == "native":
        return [str(runtime / "peer-test"), left, right], "PASS: direct peer read/write, both directions, data checked."
    require(transfer == "staged", "Unknown transfer policy")
    return [str(staged_test_path(runtime)), left, right, "--staged"], "PASS: host-staged read/write, both directions, data checked."


def validated_peer_mode(runtime, devices, env, transfer="native"):
    """Fail closed: never turn failed native P2P into a staged success."""
    require(transfer in ("native", "staged"), "Unknown transfer policy")
    # The caller already owns MAG's exclusive GPU guard. For a staged profile
    # the test never enables peer access. Only the explicit native policy may
    # request the upstream direct transfer switch.
    for left, right in itertools.combinations(devices, 2):
        command, marker = transfer_command(runtime, left, right, transfer)
        result = subprocess.run(["timeout", "--kill-after=5s", "60s", *command],
                                env=env, check=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        print(result.stdout, end="", flush=True)
        require(marker in result.stdout, "Missing transfer integrity result")
    return "1" if transfer == "native" and len(devices) > 1 else "0"


def launch(a):
    conf = read_json(a.config)
    spec = conf["bots"][a.bot]
    cfg = spec["maya"]
    runtime = Path(cfg["runtime"])
    runtime_check(runtime)
    pack = validate_manifest(cfg)
    # The pinned manifest verifies all shards and derived artifacts by identity.
    # No redundant generic modeld stamp or first-shard hash is needed.
    names, sizes, hashes, _, _, _, _ = quant_info(cfg.get("quant", "iq2"))
    require(spec["model"] == {"path": str(pack.parent / names[0]), "local": True,
                               "size": sizes[0], "sha256": hashes[0]}, "Model descriptor differs from pinned manifest")
    all_bdfs = cfg["devices"]
    validate_bdfs(all_bdfs)
    nodes = tuple(cfg.get("numa_nodes", ()))
    require(len(nodes) == len(all_bdfs), "Regenerate candidate for the current NUMA inventory")
    # Recompute the allowlist; never run unrecognised settings.
    valid = profiles(all_bdfs, nodes)
    selected = subprocess.check_output([str(a.config.parent / "mag-modeld"), "--config",
                    str(a.config), "hardware-profile", a.bot], text=True).strip()
    require(selected in valid and spec["hardware_profiles"].get(selected) == valid[selected],
            "Unrecognised or altered hardware profile")
    p = valid[selected]
    # llama.cpp's layer split hands activations between cards through the host:
    # it needs no peer link, so cards on different sockets are fine.
    transfer = "staged" if p.get("engine") == "llamacpp" else cfg.get("transfer", "native")
    active_nodes = check_devices(p["devices"], transfer)
    require(active_nodes == tuple(nodes[all_bdfs.index(b)] for b in p["devices"]),
            "GPU NUMA placement changed; regenerate candidate")
    require(all(b in all_bdfs for b in p["devices"]), "Unconfigured GPU")
    env = clean_env()
    rocm = Path((runtime / "rocm-path").read_text().strip())
    env["LD_LIBRARY_PATH"] = str(rocm / "lib")
    mapping = inventory_mapping(runtime, env)
    require(all(b in mapping for b in p["devices"]), "HIP inventory does not match configured BDFs")
    required_ram = capacity_check(p["devices"], p["ctx"], idle=True, quant=cfg.get("quant", "iq2"))
    prefix, headroom = hardware_command(p, spec, active_nodes, required_ram)
    if p.get("engine") == "llamacpp":
        launch_llamacpp(a, conf, spec, p, selected, prefix, pack.parent / names[0],
                        [mapping[b] for b in p["devices"]])
    env["MAYA_GLM_P2P"] = validated_peer_mode(runtime, p["devices"], env, transfer)
    # The separate dual-link prefill optimization also uses direct peers.
    # Do not let it bypass the chosen transfer policy or the validated path.
    env["MAYA_GLM_DUAL_PREFILL"] = "0"
    slots = Path(conf["state_dir"]) / "slots" / a.bot
    work = slots / ("maya-glm53-xs" if cfg.get("quant") == "xs" else "maya-glm53") / selected
    work.mkdir(parents=True, exist_ok=True)
    # The model serves in RAM or fails. No quality-changing route skipping,
    # no disk conversation snapshots, no automatic model management or updates.
    env.update({"MAYA_GLM_RAM_HEADROOM_GB": str(headroom), "MAYA_GLM_RESERVE_MB": "1536",
                "MAYA_GLM_DROP_CACHE": "0", "MAYA_GLM_CKPTS": "0",
                "MAYA_GLM_CPU_CAL": str(work / "cpu-cal.txt"),
                "MAYA_WEB_UI": "0", "MAYA_UPDATE_CHECK": "0", "MAYA_PAR_MAX": "1",
                "MAYA_GLM_NO_MTP": "0" if p["mtp"] else "1"})
    if p["cpu_lane"] != "auto":
        env["MAYA_GLM_CPU_LANE"] = str(p["cpu_lane"])
    if p["mtp"] and len(p["devices"]) == 1:
        env["MAYA_GLM_MTP_DECODE"] = "1"
    if not p["mtp"]:
        env["MAYA_GLM_MTP_DECODE"] = "0"
    args = ["--glm-pack", str(pack), "--max-context", str(p["ctx"]), "--expert-cache", "auto",
            "--prefill", "auto", "--kv", "int8", "--kv-streaming", "off",
            "--glm-ram-resident", "--parallel", "1"]
    if len(p["devices"]) > 1:
        args += ["--layer-split", "auto"]
    server = {"exe": str(runtime / "build/maya"), "args": args,
              "cwd": str(runtime / "src"), "tokenizer": str(pack / "tokenizer"),
              "model_name": a.bot, "backend": "hip", "gpu": [mapping[b] for b in p["devices"]],
              "host": "127.0.0.1", "port": spec["port"], "web_ui": False,
              "model_management": False, "lib_dirs": [str(rocm / "lib")], "idle_unload_s": 0}
    config = work / "run.json"
    atomic_json(config, server)
    hash_ = subprocess.check_output([str(a.config.parent / "mag-modeld"), "--config",
                                      str(a.config), "spec-hash", a.bot], text=True).strip()
    again = subprocess.check_output([str(a.config.parent / "mag-modeld"), "--config",
                                     str(a.config), "hardware-profile", a.bot], text=True).strip()
    require(again == selected, "Profile changed during startup; retry via supervisor")
    error_file = slots / ".maya-error"
    if error_file.exists():
        error_file.unlink()
    spec_temp = slots / ".spec.maya-next"
    spec_temp.write_text(f"{hash_} draft={int(p['mtp'])} mmproj=0 runtime=maya-glm53 hw={selected}\n")
    os.replace(spec_temp, slots / ".spec")
    cmd = prefix + [cfg["python"], str(runtime / "src/serve/server.py"), "--engine", "maya",
                    "--config", str(config), "--host", "127.0.0.1", "--port", str(spec["port"])]
    print("Maya profile:", selected, "NUMA", active_nodes, "HIP", server["gpu"],
          "transfer:", transfer, "validated P2P requested:", env["MAYA_GLM_P2P"], flush=True)
    os.execvpe(cmd[0], cmd, env)


def llamacpp_command(conf, spec, p, model, bot):
    rt = conf["runtime"]
    require(re.fullmatch("[a-f0-9]{40}", rt["rev"]), "Invalid llama.cpp runtime revision")
    binary = Path(rt["dir"]) / rt["rev"] / "hip-gfx906/bin/llama-server"
    require(os.access(binary, os.X_OK) and (binary.parent / "source-commit").read_text().strip() == rt["rev"],
            "Pinned HIP llama.cpp runtime missing; build with ops/models/build-runtime.sh hip")
    threads = int(p["threads"])
    require(1 <= threads <= 56, "Invalid thread count")
    # The verify batch (2 tokens) and the MTP draft alternate; one OpenMP team size
    # for both avoids rebuilding the team per graph (1.4 instead of 3.9 t/s).
    batch_threads = threads if p["mtp"] else 2 * threads
    cmd = [str(binary), "--model", str(model), "--alias", bot, "--host", "127.0.0.1",
           "--port", str(spec["port"]), "--ctx-size", str(p["ctx"]), "--parallel", "1",
           "--threads", str(threads), "--threads-batch", str(batch_threads),
           "--device", ",".join(f"ROCm{i}" for i in range(len(p["devices"]))),
           "--split-mode", "layer", "--fit", "on",
           # One card keeps its qualified margin; with several the last GiB per card holds experts.
           "--fit-target", "2048" if len(p["devices"]) == 1 else "1024",
           "--fit-ctx", str(p["ctx"]), "--load-mode", "mmap", "--lazy-mode", "off",
           "--batch-size", "512", "--ubatch-size", "512", "--jinja", "--reasoning-format", "auto",
           "--no-ui", "--slots", "--cache-ram", "0", "--ctx-checkpoints", "0", "--cache-reuse", "256",
           # Host experts stay on the CPU also for prompt batches: copying them over PCIe
           # per batch is slower than the AVX2 kernels (11.4 vs 10.0 t/s prefill).
           "--no-op-offload"]
    if p["mtp"]:
        cmd += ["--spec-type", "draft-mtp", "--spec-draft-n-max", "1"]
    return cmd


def launch_llamacpp(a, conf, spec, p, selected, prefix, model, hip_indices):
    cmd = llamacpp_command(conf, spec, p, model, a.bot)
    env = clean_env()
    # ROCm0..n follow the profile's card order.
    env.update({"HIP_VISIBLE_DEVICES": ",".join(map(str, hip_indices)), "HSA_XNACK": "0"})
    slots = Path(conf["state_dir"]) / "slots" / a.bot
    hash_ = subprocess.check_output([str(a.config.parent / "mag-modeld"), "--config",
                                      str(a.config), "spec-hash", a.bot], text=True).strip()
    again = subprocess.check_output([str(a.config.parent / "mag-modeld"), "--config",
                                     str(a.config), "hardware-profile", a.bot], text=True).strip()
    require(again == selected, "Profile changed during startup; retry via supervisor")
    error_file = slots / ".maya-error"
    if error_file.exists():
        error_file.unlink()
    spec_temp = slots / ".spec.maya-next"
    spec_temp.write_text(f"{hash_} draft={int(p['mtp'])} mmproj=0 runtime=maya-glm53 hw={selected}\n")
    os.replace(spec_temp, slots / ".spec")
    print("llama.cpp profile:", selected, "HIP", env["HIP_VISIBLE_DEVICES"], " ".join(cmd[1:]), flush=True)
    full = prefix + cmd
    os.execvpe(full[0], full, env)


# Selected pinned upstream microchecks; success requires the explicit marker,
# not merely a zero exit status (a skipped test is not a pass).
PARITY_CASES = (
    ("hip_intrinsics", (), "HIP intrinsics parity OK:"),
    ("hip_expert_kernel_bench", ("--parity-only",), "hip_expert_kernel_bench: PASS"),
    ("glm_mv_bench", ("--parity-only",), "glm_mv_bench: PASS"),
    ("glm_attn_bench", ("--parity-only",), "glm_attn_bench: PASS"),
    ("hip_prefill_mmq_parity", (), "MMQ parity screen passed"),
    ("hip_expert_cache_staging", (), "HIP expert staging: variable slots, repeated payloads, close/reopen passed"),
    ("hip_glm_handoff", (), "PASS invalid decode/predicted/lookahead and prompt routing:"),
    ("hip_prefill_native_batch", (), "Native prefill batch parity: PASS"),
)


def parity_priority(priority):
    try:
        fcntl.flock(priority, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError("Idol demand pending; stop qualification") from None
    fcntl.flock(priority, fcntl.LOCK_UN)


def parity_output(command, env, gpu, priority, seconds=180):
    # No GPU access outside the existing shared lock. Keep it inherited by
    # the test process if the qualification parent disappears. A demand from
    # Idol cancels the test rather than waiting for its full deadline.
    parity_priority(priority)
    with tempfile.TemporaryFile() as output:
        child = subprocess.Popen(command, env=env, stdout=output, stderr=subprocess.STDOUT,
                                 start_new_session=True, pass_fds=(gpu.fileno(),))
        deadline = time.monotonic() + seconds
        try:
            while child.poll() is None:
                parity_priority(priority)
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command, seconds)
                time.sleep(0.2)
            parity_priority(priority)
        finally:
            if child.poll() is None:
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
            output.seek(0)
            report = output.read().decode("utf-8", errors="replace")
            print(report, end="" if report.endswith("\n") else "\n", flush=True)
        require(child.returncode == 0, f"Parity command failed: {command[0]} ({child.returncode})")
        return report


def parity(a):
    runtime = a.runtime.absolute()
    runtime_check(runtime)
    validate_bdfs(a.bdfs)
    check_devices(a.bdfs, a.transfer)
    env = clean_env()
    rocm = Path((runtime / "rocm-path").read_text().strip())
    env["LD_LIBRARY_PATH"] = str(rocm / "lib")
    build = runtime / "parity-build"
    for test, _, _ in PARITY_CASES:
        require((build / test).is_file() and os.access(build / test, os.X_OK),
                f"Missing parity executable: {test}")
    lock = os.environ.get("MAG_GPU_LOCK", "/var/lib/mag-idol/gpu.lock")

    def interrupted(_signum, _frame):
        raise InterruptedError("Parity interrupted")

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        with open(lock, "rb") as gpu, open(lock + ".idol", "rb") as priority:
            fcntl.flock(gpu, fcntl.LOCK_EX | fcntl.LOCK_NB)
            inventory = parity_output([str(runtime / "hip-inventory")], env, gpu, priority, 30)
            rows = [line.split() for line in inventory.splitlines()]
            mapping = {row[1].lower(): row[0] for row in rows
                       if len(row) == 3 and row[2].split(":")[0] == "gfx906"}
            require(set(a.bdfs) <= set(mapping), "Parity inventory does not match selected MI50s")
            # Verify every requested peer pair, including cross-socket traffic.
            # No native transfer is claimed merely because a BAR exists.
            for left, right in itertools.combinations(a.bdfs, 2):
                command, marker = transfer_command(runtime, left, right, a.transfer)
                result = parity_output(command, env, gpu, priority, 60)
                require(marker in result, "Selected transfer data validation did not complete")
            count = 0
            for bdf in a.bdfs:
                card_env = dict(env, HIP_VISIBLE_DEVICES=mapping[bdf])
                visible = parity_output([str(runtime / "hip-inventory")], card_env, gpu, priority, 30)
                rows = visible.split()
                require(len(rows) == 3 and rows[0] == "0" and rows[1].lower() == bdf
                        and rows[2].split(":")[0] == "gfx906", "Single-card HIP isolation not confirmed")
                for name, args, marker in PARITY_CASES:
                    print(f"Parity {bdf}: {name}", flush=True)
                    result = parity_output([str(build / name), *args], card_env, gpu, priority)
                    require(marker in result, f"Missing positive parity result: {name}")
                    count += 1
            require(count == len(a.bdfs) * len(PARITY_CASES), "Incomplete parity suite")
            print(f"PASS: {count} selected gfx906 microchecks on {len(a.bdfs)} physical MI50(s)", flush=True)
    finally:
        signal.signal(signal.SIGTERM, previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    d = sub.add_parser("download")
    d.add_argument("--model-dir", type=Path, required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--runtime", type=Path, required=True)
    p.add_argument("--model-dir", type=Path, required=True)
    p.add_argument("--python", type=Path, required=True)
    p.add_argument("--bdfs", nargs="+", required=True)
    p.add_argument("--cpus", default="28-55")
    p.add_argument("--output", type=Path, required=True)
    inv = sub.add_parser("discover")
    inv.add_argument("--runtime", type=Path, required=True)
    inv.add_argument("--gpus", choices=("auto", "1", "2", "3", "4"), default="auto")
    cap = sub.add_parser("capacity")
    cap.add_argument("--bdfs", nargs="+", required=True)
    cap.add_argument("--ctx", type=int, required=True)
    pl = sub.add_parser("plan")
    pl.add_argument("--config", type=Path, required=True)
    pl.add_argument("--ctx", type=int, required=True)
    pl.add_argument("--numa", choices=("auto", "local", "interleave"), default="auto")
    pl.add_argument("--tune-cpu", action="store_true")
    q = sub.add_parser("parity")
    q.add_argument("--runtime", type=Path, required=True)
    q.add_argument("--bdfs", nargs="+", required=True)
    for command in (d, p, cap):
        command.add_argument("--quant", choices=("iq2", "xs"), default="iq2")
    for command in (p, inv, cap, q):
        command.add_argument("--transfer", choices=("native", "staged"), default="native")
    r = sub.add_parser("launch")
    r.add_argument("--config", type=Path, required=True)
    r.add_argument("--bot", required=True)
    a = parser.parse_args()
    try:
        {"download": download, "prepare": prepare, "parity": parity, "launch": launch,
         "discover": discover, "capacity": capacity, "plan": plan}[a.action](a)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print("MAG Maya:", exc, file=sys.stderr)
        if a.action == "launch":
            try:
                state = Path(read_json(a.config)["state_dir"])
                (state / "slots" / a.bot / ".maya-error").write_text(str(exc)[:512] + "\n")
            except (OSError, ValueError, KeyError):
                pass
        return 78
    return 0


if __name__ == "__main__":
    sys.exit(main())
