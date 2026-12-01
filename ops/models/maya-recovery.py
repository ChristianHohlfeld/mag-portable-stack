#!/usr/bin/env python3
"""Root-owned durable recovery of a temporary Maya qualification.

Only a qualification writes this journal. Permanent, explicit Maya selection
does not. At boot restore before modeld can start a model. Never touch another
bot's configuration or flags, model weights, ROCm, or room data.
"""
import argparse
import base64
import contextlib
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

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


def begin(lib, boot_id, expected=None):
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
    txn = {"schema": 1, "boot_id": boot_id, "state_dir": str(state),
           "original": original, "stopped": snapshot(state / "qwen.stopped"),
           "hardware": snapshot(state / "qwen.hardware")}
    write_json(journal, txn)
    return txn


def get_transaction(lib):
    path = lib / "maya-qualification.json"
    txn = read_json(path)
    require(txn["schema"] == 1 and isinstance(txn["boot_id"], str)
            and txn["original"]["gpu"] == "mi50" and backend(txn["original"]) != "maya-glm53",
            "Invalid Maya recovery journal")
    conf = read_json(lib / "models.json")
    state = state_path(conf)
    require(str(state) == txn["state_dir"], "Model state path changed during qualification")
    current = conf["bots"]["qwen"]
    require(current == txn["original"] or backend(current) == "maya-glm53",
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
    # Keep the journal through every mutation; a second power cut retries.
    # Clear only the old Qwen control request from the interrupted run.
    remove(state / "control/qwen")
    archive_backup(lib, txn["original"])
    conf["bots"]["qwen"] = txn["original"]
    write_json(lib / "models.json", conf, 0o644)
    restore_flag(state / "qwen.hardware", txn["hardware"])
    restore_flag(state / "qwen.stopped", txn["stopped"])
    remove(path)
    return True


def finish(lib, boot_id):
    path, txn, conf, state = get_transaction(lib)
    require(txn["boot_id"] == boot_id and conf["bots"]["qwen"] == txn["original"],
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
    return (unit in unit_property("mag-modeld.service", "Requires").split()
            and unit in unit_property("mag-modeld.service", "After").split()
            and unit_property(unit, "LoadState") == "loaded")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("begin", "finish", "boot"))
    parser.add_argument("--expected", type=Path)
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
    with (LIB / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if a.action == "begin":
            require(boot_hook_installed(), "Recovery boot dependency not installed")
            txn = begin(LIB, boot_id, read_json(a.expected) if a.expected else None)
            print("stopped" if txn["stopped"] is not None else "running")
        elif a.action == "finish":
            finish(LIB, boot_id)
        else:
            if recover(LIB, boot_id, lambda: unit_property("mag-model@qwen.service", "ActiveState") in ("inactive", "failed")):
                print("Recovered interrupted Maya qualification; original Qwen intent restored.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"MAG Maya recovery: {exc}", file=sys.stderr)
        sys.exit(78)
