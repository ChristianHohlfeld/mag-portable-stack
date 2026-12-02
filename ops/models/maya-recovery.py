#!/usr/bin/env python3
"""Root-owned durable recovery of temporary qualification and backend switching.

Incomplete transactions roll back before modeld starts. Completed explicit
selection persists. Only Qwen configuration and its own lifecycle flags change.
"""
import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import importlib.util
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

LIB = Path("/usr/local/lib/mag-models")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data, mode):
    fd, name = tempfile.mkstemp(prefix=".maya-txn-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        fsync_dir(path.parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def write_json(path, value, mode=0o600):
    atomic_write(path, (json.dumps(value, sort_keys=True) + "\n").encode(), mode)


def read_json(path):
    require(not path.is_symlink() and path.is_file(), f"Not a regular file: {path}")
    return json.loads(path.read_text())


def remove(path):
    path.unlink(missing_ok=True)
    fsync_dir(path.parent)


def snapshot(path):
    if not path.exists() and not path.is_symlink():
        return None
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= 4096,
            f"Unexpected flag file: {path}")
    return {"bytes": base64.b64encode(path.read_bytes()).decode(), "mode": stat.S_IMODE(info.st_mode)}


def restore_flag(path, value):
    if value is None:
        remove(path)
    else:
        require(value["mode"] in (0o600, 0o640, 0o644, 0o660), "Invalid flag mode")
        atomic_write(path, base64.b64decode(value["bytes"], validate=True), value["mode"])


def backend(spec):
    return spec.get("gpu_runtime_variant", "upstream")


def state_path(conf):
    path = Path(conf["state_dir"])
    require(path.is_absolute() and path.is_dir() and path.resolve() == path
            and Path("/var/lib") in path.parents, "Unexpected model state directory")
    return path


def archive_backup(lib, original):
    backup = lib / "maya-original-qwen.json"
    if backup.exists() or backup.is_symlink():
        require(read_json(backup) == original, "Qwen backup differs from qualification journal")
        # Never destroy the backup until an equivalent archived copy is durable.
        archive = lib / "maya-qualification-recovered-qwen.json"
        write_json(archive, original)
        remove(backup)


def process_identity(pid):
    require(type(pid) is int and pid > 1, "Invalid qualification owner PID")
    try:
        # /proc stat's comm field may contain spaces and closing parentheses.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] in ("Z", "X", "x"):
            return None
        return fields[19]  # field 22: process start time in boot ticks
    except (OSError, IndexError):
        return None


def owner_alive(txn):
    pid = txn.get("owner_pid")
    start = txn.get("owner_start")
    return type(pid) is int and pid > 1 and isinstance(start, str) and process_identity(pid) == start


def begin(lib, boot_id, expected=None, owner_pid=None):
    journal = lib / "maya-qualification.json"
    require(not journal.exists() and not journal.is_symlink(), "Unfinished Maya qualification; recover first")
    require(not (lib / "maya-original-qwen.json").exists() and not (lib / "maya-original-qwen.json").is_symlink(), "Existing Maya cutover; restore first")
    conf = read_json(lib / "models.json")
    original = conf["bots"]["qwen"]
    require(original.get("gpu") == "mi50" and backend(original) != "maya-glm53",
            "Original Qwen must be the installed non-Maya GPU model")
    if expected is not None:
        require(original == expected, "Original Qwen changed before journaling")
    state = state_path(conf)
    txn = {"schema": 1, "kind": "qualification", "boot_id": boot_id, "state_dir": str(state),
           "original": original, "stopped": snapshot(state / "qwen.stopped"),
           "hardware": snapshot(state / "qwen.hardware")}
    if owner_pid is not None:
        start = process_identity(owner_pid)
        require(start is not None, "Qualification owner is not alive")
        txn.update(owner_pid=owner_pid, owner_start=start)
    write_json(journal, txn)
    return txn


def get_transaction(lib):
    path = lib / "maya-qualification.json"
    txn = read_json(path)
    kind = txn.get("kind", "qualification")
    require(txn["schema"] == 1 and kind in ("qualification", "switch") and isinstance(txn["boot_id"], str)
            and txn["original"]["gpu"] == "mi50", "Invalid Maya recovery journal")
    if kind == "qualification":
        require(backend(txn["original"]) != "maya-glm53", "Invalid qualification origin")
    else:
        require(txn["target"]["gpu"] == "mi50" and
                (backend(txn["original"]) == "maya-glm53") != (backend(txn["target"]) == "maya-glm53"),
                "Invalid backend-switch journal")
    conf = read_json(lib / "models.json")
    state = state_path(conf)
    require(str(state) == txn["state_dir"], "Model state path changed during qualification")
    current = conf["bots"]["qwen"]
    require(current == txn["original"] or (current == txn["target"] if kind == "switch" else backend(current) == "maya-glm53"),
            "Qwen changed independently; refuse to overwrite")
    return path, txn, conf, state


def recover(lib, boot_id, inactive):
    path = lib / "maya-qualification.json"
    if not path.exists() and not path.is_symlink():
        return False
    # Called also by a supervisor restart during a live qualification.
    # Same-boot recovery is the explicit qualifier's rollback, not this hook.
    if read_json(path)["boot_id"] == boot_id:
        return False
    path, txn, conf, state = get_transaction(lib)
    require(inactive(), "Qwen is already active; cannot recover before modeld")
    restore_transaction(lib, path, txn, conf, state)
    return True


def restore_transaction(lib, path, txn, conf, state, retire=True, keep_stopped=False):
    # Keep the journal through every mutation; a second power cut retries.
    remove(state / "control/qwen")
    if txn.get("kind") == "switch":
        backup = lib / "maya-original-qwen.json"
        current = read_json(backup) if backup.exists() else None
        require(current in (txn["backup_before"], txn["backup_after"], None), "Unexpected original Qwen backup")
        if txn["backup_before"] is None:
            remove(backup)
        else:
            write_json(backup, txn["backup_before"])
    else:
        archive_backup(lib, txn["original"])
    conf["bots"]["qwen"] = txn["original"]
    write_json(lib / "models.json", conf, 0o644)
    restore_flag(state / "qwen.hardware", txn["hardware"])
    if keep_stopped:
        atomic_write(state / "qwen.stopped", b"1\n", 0o644)
    else:
        restore_flag(state / "qwen.stopped", txn["stopped"])
    if retire:
        remove(path)


def finish(lib, boot_id):
    path, txn, conf, state = get_transaction(lib)
    require(txn.get("kind", "qualification") == "qualification" and txn["boot_id"] == boot_id and conf["bots"]["qwen"] == txn["original"],
            "Original Qwen configuration not restored")
    require((snapshot(state / "qwen.stopped") is None) == (txn["stopped"] is None),
            "Original Qwen stop/start intent not restored")
    archive_backup(lib, txn["original"])
    restore_flag(state / "qwen.hardware", txn["hardware"])
    # Persist the original state before retiring the recovery record.
    restore_flag(state / "qwen.stopped", txn["stopped"])
    fsync_dir(state)
    fsync_dir(lib)
    remove(path)


def unit_property(unit, prop):
    return subprocess.check_output(["systemctl", "show", unit, "-p", prop, "--value"],
                                   text=True, timeout=15).strip()


def boot_hook_installed():
    unit = "mag-maya-recovery.service"
    return (unit in unit_property("mag-modeld.service", "Wants").split()
            and unit in unit_property("mag-modeld.service", "After").split()
            and unit_property(unit, "LoadState") == "loaded")


def load_maya():
    spec = importlib.util.spec_from_file_location("mag_maya", LIB / "maya-glm53.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def selected_candidate(candidate, comparison):
    """Register only an explicitly reviewed, measured fixed-count profile."""
    require(backend(candidate) == "maya-glm53" and candidate["gpu"] == "mi50",
            "Not a Maya candidate")
    cfg = candidate["maya"]
    bdfs, nodes = cfg["devices"], cfg["numa_nodes"]
    require(1 <= len(bdfs) <= 4 and len(set(bdfs)) == len(bdfs), "Invalid fixed GPU count")
    require(comparison["devices"] == bdfs and comparison["numa_nodes"] == nodes
            and comparison["transfer"] == cfg["transfer"], "Measurement topology differs from candidate")
    winner = comparison["winner"]
    p = candidate["hardware_profiles"][winner]
    require(p["devices"] == bdfs, "Winner does not use requested fixed GPU set")
    rows = [row for row in comparison["profiles"] if row["profile"] == winner]
    require(len(rows) == 1 and len(rows[0]["runs"]) == 2, "Winner needs two measured repetitions")
    minimum = comparison["minimum_prompt_tokens"]
    require(type(minimum) is int and minimum >= 8192 and minimum < p["ctx"], "Invalid occupied context")
    rates = []
    for run in rows[0]["runs"]:
        require(run["passed"] is True and run["actual_prompt_tokens"] >= minimum
                and run["completion_tokens"] >= 256 and run["actual_prompt_tokens"] + run["completion_tokens"] <= p["ctx"],
                "Incomplete measured inference")
        rate = run["decode_tps"]
        require(type(rate) in (int, float) and math.isfinite(rate) and rate > 0, "Invalid measured rate")
        rates.append(rate)
    require(min(rates) == comparison["minimum_decode_tps"] == rows[0]["minimum_decode_tps"],
            "Winner throughput evidence mismatch")
    # Only the actually measured winner is offered after registration.
    # An expanded hardware inventory requires a fresh qualification.
    candidate = dict(candidate, hardware_profiles={winner: p}, default_hardware_profile=winner,
                     ctx=p["ctx"], room_ctx=p["room_ctx"])
    return candidate, {"profile": winner, "minimum_decode_tps": min(rates),
                       "minimum_prompt_tokens": minimum, "met_target": min(rates) >= 25}


def preflight(candidate, original):
    m = load_maya()
    cfg = candidate["maya"]
    devices, nodes = cfg["devices"], cfg["numa_nodes"]
    transfer = cfg["transfer"]
    p = candidate["hardware_profiles"][candidate["default_hardware_profile"]]
    require(backend(candidate) == "maya-glm53" and candidate.get("gpu") == "mi50", "Not a Maya candidate")
    require(p["devices"] == devices and tuple(m.check_devices(devices, transfer)) == tuple(nodes),
            "Registered physical GPU/NUMA inventory no longer matches")
    require(m.profiles(devices, nodes).get(candidate["default_hardware_profile"]) == p,
            "Registered hardware profile no longer matches launcher")
    # Check immutable manifest identities without executing anything from the
    # owner's runtime as root. The actual launcher verifies source and P2P
    # again, under its normal unprivileged user and the GPU lock.
    pack = m.validate_manifest(cfg)
    names, sizes, hashes, _, _, _, _ = m.quant_info(cfg.get("quant", "iq2"))
    require(candidate["model"] == {"path": str(pack.parent / names[0]), "local": True,
                                    "size": sizes[0], "sha256": hashes[0]}, "Model descriptor differs from pinned manifest")
    require(Path(cfg["python"]).is_file() and os.access(cfg["python"], os.X_OK), "Maya Python is not ready")
    runtime = Path(cfg["runtime"])
    require((runtime / "ready").read_text().strip() == m.REV and
            os.access(runtime / "build/maya", os.X_OK), "Maya runtime is not ready")
    need = m.capacity_check(devices, p["ctx"], quant=cfg.get("quant", "iq2"))
    m.hardware_command(p, original, nodes, need)
    return candidate


def systemctl(*args, timeout=330):
    subprocess.run(["systemctl", *args], check=True, timeout=timeout)


def ctl(lib, verb):
    subprocess.run([str(lib / "mag-modeld"), "ctl", "qwen", verb], check=True, timeout=15)


def stop_qwen(lib, state):
    ctl(lib, "stop")
    deadline = time.monotonic() + 330
    while time.monotonic() < deadline:
        if (state / "qwen.stopped").is_file() and unit_property("mag-model@qwen.service", "ActiveState") in ("inactive", "failed"):
            return
        time.sleep(1)
    raise ValueError("Qwen stop not confirmed; refusing backend change")


def resume(lib, state, original_stopped, expect_maya, timeout=1800):
    if original_stopped is None:
        ctl(lib, "start")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        output = subprocess.check_output([str(lib / "mag-modeld"), "status"], text=True, timeout=10)
        try:
            q = json.loads(output)["bots"]["qwen"]
            selected = (q.get("backend") == "maya-glm53") == expect_maya
            if selected and original_stopped is not None and q["state"] == "stopped":
                return
            if selected and original_stopped is None and q["state"] == "ready":
                return
            if selected and q["state"] in ("failed", "corrupt"):
                raise RuntimeError("Selected backend failed: " + q.get("detail", ""))
        except (json.JSONDecodeError, KeyError):
            pass
        time.sleep(2)
    raise ValueError("Selected backend did not reach expected lifecycle state")


def register(lib, candidate_file, comparison_file=None, profile=None):
    require(not (lib / "maya-qualification.json").exists(), "Qualification in progress")
    conf = read_json(lib / "models.json")
    original = conf["bots"]["qwen"]
    require(backend(original) != "maya-glm53", "Return to Qwen before registering a new inventory")
    require(candidate_file.is_file() and not candidate_file.is_symlink(), "Invalid candidate file")
    data = candidate_file.read_bytes()
    candidate = json.loads(data)
    if comparison_file is not None:
        require(profile is None, "Choose either a measured winner or an explicit prepared profile")
        comparison = read_json(comparison_file)
        require(hashlib.sha256(data).hexdigest() == comparison["candidate_sha256"],
                "Candidate differs from the measured report")
        release = Path("/opt/mag-stack/current/SOURCE_COMMIT").read_text().strip()
        require(release == comparison["source_commit"], "Measurement is from a different installed release")
        candidate, evidence = selected_candidate(candidate, comparison)
    else:
        # Explicit owner registration, independent of optional performance tests.
        require(profile is not None, "An explicit prepared hardware profile is required")
        p = candidate["hardware_profiles"][profile]
        candidate = dict(candidate, hardware_profiles={profile: p}, default_hardware_profile=profile,
                         ctx=p["ctx"], room_ctx=p["room_ctx"])
        evidence = {"profile": profile, "measured": False}
    preflight(candidate, original)
    write_json(lib / "maya-registered.json", {"candidate": candidate, "evidence": evidence})
    print("Registered Maya backend:", evidence)


def switch(lib, boot_id, target_mode):
    journal = lib / "maya-qualification.json"
    require(not journal.exists(), "Unfinished qualification/switch; recover first")
    conf = read_json(lib / "models.json")
    original = conf["bots"]["qwen"]
    require(original["gpu"] == "mi50", "Qwen GPU backend unavailable")
    is_maya = backend(original) == "maya-glm53"
    require(target_mode in ("maya", "qwen"), "Unknown backend")
    if is_maya == (target_mode == "maya"):
        return
    state = state_path(conf)
    backup_path = lib / "maya-original-qwen.json"
    before = read_json(backup_path) if backup_path.exists() else None
    if target_mode == "maya":
        require(before is None, "Original Qwen backup already exists")
        reg = read_json(lib / "maya-registered.json")
        candidate = preflight(reg["candidate"], original)
        target = dict(candidate, port=original["port"], room_name=original.get("room_name"),
                      cpus=original["cpus"], threads=original["threads"])
        after = original
    else:
        require(before and before["gpu"] == "mi50" and backend(before) != "maya-glm53",
                "Original Qwen backup unavailable")
        target, after = before, None
    txn = {"schema": 1, "kind": "switch", "target_mode": target_mode, "boot_id": boot_id, "state_dir": str(state),
           "original": original, "target": target, "backup_before": before, "backup_after": after,
           "stopped": snapshot(state / "qwen.stopped"), "hardware": snapshot(state / "qwen.hardware")}
    write_json(journal, txn)
    try:
        stop_qwen(lib, state)
        # Re-read config after stopping; leave other model definitions intact.
        conf = read_json(lib / "models.json")
        require(conf["bots"]["qwen"] == original, "Qwen changed during switch")
        if after is None:
            remove(backup_path)
        else:
            write_json(backup_path, after)
        conf["bots"]["qwen"] = target
        write_json(lib / "models.json", conf, 0o644)
        remove(state / "qwen.hardware")
        systemctl("restart", "mag-modeld.service")
        resume(lib, state, txn["stopped"], target_mode == "maya")
        restore_flag(state / "qwen.stopped", txn["stopped"])
        remove(journal)
    except Exception:
        # Keep the journal until rollback is durable. A forced kill/power
        # failure leaves it for the boot recovery hook instead.
        abort_switch(lib, boot_id, target_mode)
        raise


def abort_switch(lib, boot_id, mode):
    journal = lib / "maya-qualification.json"
    if not journal.exists():
        return False
    tx = read_json(journal)
    if tx.get("kind") != "switch" or tx.get("target_mode") != mode or tx["boot_id"] != boot_id:
        return False
    path, saved, current, state = get_transaction(lib)
    switch_status(lib, mode, "switching", "Restoring previous backend")
    stop_qwen(lib, state)
    restore_transaction(lib, path, saved, current, state, retire=False, keep_stopped=True)
    systemctl("restart", "mag-modeld.service")
    # Keep the new supervisor stopped until it acknowledges the original
    # backend. Then restore the original start/stop intent, without waiting
    # for the other model's weights to load.
    resume(lib, state, {"mode": 0o644}, backend(saved["original"]) == "maya-glm53", timeout=60)
    if saved["stopped"] is None and unit_property("mag-model@qwen.service", "ActiveState") == "failed":
        systemctl("reset-failed", "mag-model@qwen.service", timeout=15)
    restore_flag(state / "qwen.stopped", saved["stopped"])
    remove(path)
    return True


def recover_orphan(lib, boot_id):
    journal = lib / "maya-qualification.json"
    if not journal.exists():
        return False
    tx = read_json(journal)
    if tx.get("kind") != "qualification" or tx["boot_id"] != boot_id or owner_alive(tx):
        return False
    # Older journals without an owner identity must be recovered explicitly,
    # not mistaken for an orphan by a newly installed supervisor.
    require("owner_pid" in tx and "owner_start" in tx, "Qualification journal lacks owner identity")
    path, saved, conf, state = get_transaction(lib)
    # modeld refuses new starts while the owner is absent. Stop the one
    # affected unit directly, without depending on its control-file loop.
    atomic_write(state / "qwen.stopped", b"1\n", 0o644)
    systemctl("stop", "mag-model@qwen.service")
    require(unit_property("mag-model@qwen.service", "ActiveState") in ("inactive", "failed"),
            "Qwen stop not confirmed during orphan recovery")
    restore_transaction(lib, path, saved, conf, state, retire=False, keep_stopped=True)
    systemctl("restart", "mag-modeld.service")
    if saved["stopped"] is None and unit_property("mag-model@qwen.service", "ActiveState") == "failed":
        systemctl("reset-failed", "mag-model@qwen.service", timeout=15)
    restore_flag(state / "qwen.stopped", saved["stopped"])
    remove(path)
    print("Recovered abandoned qualification; original Qwen intent restored.")
    return True


def switch_status(lib, mode, status, message=""):
    state = state_path(read_json(lib / "models.json"))
    write_json(state / "qwen.switch-status.json",
               {"mode": mode, "status": status, "message": str(message)[:512],
                "boot_id": BOOT_ID.read_text().strip()}, 0o644)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("begin", "finish", "boot", "register", "switch", "abort-switch", "recover-orphan"))
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--comparison", type=Path)
    parser.add_argument("--profile")
    parser.add_argument("--mode", choices=("qwen", "maya"))
    parser.add_argument("--expected", type=Path)
    parser.add_argument("--owner-pid", type=int)
    a = parser.parse_args()
    require(os.geteuid() == 0, "Root required")
    boot_id = BOOT_ID.read_text().strip()
    journal = LIB / "maya-qualification.json"
    # Never wait on install.lock during an ordinary same-boot supervisor
    # restart: the installer/configuration command may own it.
    if a.action == "boot":
        if not journal.exists() and not journal.is_symlink():
            return 0
        if read_json(journal)["boot_id"] == boot_id:
            return 0
    with contextlib.ExitStack() as stack:
        if a.action in ("begin", "register", "switch", "abort-switch", "recover-orphan"):
            deploy_lock = stack.enter_context(Path("/run/lock/mag-private-deploy.lock").open("a"))
            fcntl.flock(deploy_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock = stack.enter_context((LIB / ".install.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if a.action == "begin":
            require(boot_hook_installed(), "Recovery boot dependency not installed")
            require(a.owner_pid is not None, "Qualification owner PID required")
            txn = begin(LIB, boot_id, read_json(a.expected) if a.expected else None, a.owner_pid)
            print("stopped" if txn["stopped"] is not None else "running")
        elif a.action == "finish":
            finish(LIB, boot_id)
        elif a.action == "recover-orphan":
            recover_orphan(LIB, boot_id)
        elif a.action == "register":
            require(a.candidate and (a.comparison or a.profile), "Candidate and comparison or explicit profile required")
            register(LIB, a.candidate, a.comparison, a.profile)
        elif a.action == "switch":
            require(boot_hook_installed() and a.mode, "Recovery boot dependency and mode required")
            switch_status(LIB, a.mode, "switching")
            try:
                switch(LIB, boot_id, a.mode)
            except Exception as exc:
                switch_status(LIB, a.mode, "failed", exc)
                raise
            else:
                switch_status(LIB, a.mode, "complete")
        elif a.action == "abort-switch":
            try:
                rolled_back = abort_switch(LIB, boot_id, a.mode)
            except Exception as exc:
                switch_status(LIB, a.mode, "failed", exc)
                raise
            if rolled_back:
                switch_status(LIB, a.mode, "failed", "Interrupted switch rolled back")
            else:
                # A kill before writing the journal must not leave the UI busy.
                state = state_path(read_json(LIB / "models.json"))
                status = state / "qwen.switch-status.json"
                if status.exists():
                    value = read_json(status)
                    if value.get("mode") == a.mode and value.get("status") == "switching":
                        switch_status(LIB, a.mode, "failed", "Switch interrupted before cutover")
        else:
            if recover(LIB, boot_id, lambda: unit_property("mag-model@qwen.service", "ActiveState") in ("inactive", "failed")):
                print("Recovered interrupted Maya qualification; original Qwen intent restored.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"MAG Maya recovery: {exc}", file=sys.stderr)
        sys.exit(78)
