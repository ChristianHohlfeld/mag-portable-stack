#!/usr/bin/env python3
"""The system tools of a made-up host, one file under many names. Every call
is a line in <root>/calls; the state is files below <root>/fake."""
import json
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(os.environ["MAG_MIGRATE_ROOT"])
REPO = pathlib.Path(__file__).resolve().parents[3]
FAKE = ROOT / "fake"
LIB = ROOT / "usr/local/lib/mag-models"
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
with (ROOT / "calls").open("a") as f:
    f.write(" ".join([name, *args]) + "\n")


def broken(what):
    if (FAKE / "break" / what).exists():
        print(f"made-up failure: {what}", file=sys.stderr)
        sys.exit(1)


def held(unit):
    for f in (ROOT / "etc/systemd/system.control" / (unit + ".d")).glob("*.conf"):
        for path in re.findall(r"^ConditionPathExists=!(.*)$", f.read_text(), re.M):
            if (ROOT / path.lstrip("/")).exists():
                return True
    return False


def active(unit, on=None):
    p = FAKE / "active" / unit
    if on is not None:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch() if on else p.unlink(missing_ok=True)
    return p.exists()


def model(verb):
    """mag-modeld and its one server: what runs is the spec it was started with."""
    spec = json.loads((LIB / "models.json").read_text())["bots"]["lena"]
    running, off = FAKE / "running.json", FAKE / "off"
    if verb == "stop":
        off.touch()
    elif verb == "start":
        off.unlink(missing_ok=True)
    if off.exists() or not active("mag-modeld.service"):
        running.unlink(missing_ok=True)
        active("mag-model@lena.service", False)
    elif verb == "restart" or not running.exists():
        running.write_text(json.dumps(spec))
        active("mag-model@lena.service", True)
    now = json.loads(running.read_text()) if running.exists() else spec
    state = "stopped" if off.exists() else "failed" if (FAKE / "break/model").exists() else "ready"
    status = {"state": state, "detail": "", "backend": now.get("placement", {}).get("backend", "cpu"), "slots": now["slots"], "port": now["port"],
              "ctx": now.get("ctx_per_slot") or now["ctx"] // now["slots"], "restart_pending": now != spec}
    out = ROOT / "run/mag-models/status.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"updated":__import__("time").time()-0.01,"bots": {"lena": status}}))


def packages(new=None):
    p = FAKE / "packages"
    if new is not None:
        p.write_text("\n".join(sorted(set(new))) + "\n")
    return p.read_text().split()


def systemctl():
    verb, units = args[0], [a for a in args[1:] if not a.startswith("-")]
    if verb in ("start", "restart", "try-restart"):
        for u in units:
            broken("start-" + u)
            if verb == "try-restart" and not active(u) or held(u):
                continue
            if u == "mag-hw.service":
                r = subprocess.run([sys.executable, "-I", str(REPO / "ops/hardware/mag_hw.py"), "boot"], stdout=subprocess.DEVNULL)
                sys.exit(r.returncode)
            active(u, True)
            if u == "mag-modeld.service":
                model("")
    elif verb == "stop":
        for u in units:
            active(u, False)
            if u == "mag-model@lena.service":
                (FAKE / "running.json").unlink(missing_ok=True)
    elif verb == "show" and "ActiveState" in args:
        print("active" if active(units[0]) else "inactive")
    elif verb == "is-active":
        sys.exit(0 if active(units[0]) else 3)


def virsh():
    line = " ".join(args)
    vms = FAKE / "vms"
    broken("virsh")
    if "autostart" in args:
        p = FAKE / "autostart-disabled"
        p.touch() if "--disable" in args else p.unlink(missing_ok=True)
    elif "--autostart" in args:
        if not (FAKE / "autostart-disabled").exists():
            print("magbot-agent1")
    elif "start" in args:
        vms.write_text("magbot-agent1\n")
    elif "shutdown" in args:
        if not (FAKE / "break/vm-stays").exists():
            vms.write_text("")
    elif "dumpxml" in args:
        print("<domain/>")
    elif "--with-managed-save" in args:
        if (FAKE / "break/managed-save").exists():
            print("magbot-agent1")
    elif "list" in args:
        print("magbot-agent1" if "--all" in line else vms.read_text().strip())


def apt_get():
    want = [a for a in args if not a.startswith("-") and a != "install"]
    gone = [w[:-1] for w in want if w.endswith("-")]
    new = [w for w in want if not w.endswith("-")]
    if "-s" in args:
        print("\n".join([f"Remv {g} [1]" for g in gone] + [f"Inst {n} (2)" for n in new]))
        if (FAKE / "break/apt-removes-more").exists():
            print("Remv openssh-server [1]")
        return
    broken("apt")
    packages([p for p in packages() if p not in gone] + new)


def dpkg_query():
    broken("dpkg-query")
    if args[-1].startswith("${"):
        print("\n".join("ii  " + p for p in packages()))
    elif args[-1] in packages():
        print("ii ")
    else:
        sys.exit(1)


def restic():
    if "backup" in args:
        broken("backup")
        print(json.dumps({"message_type":"summary","snapshot_id":"fixture"}))
    if "ls" not in args:
        return
    for top in ("var/lib/kern-lehrer", "opt/kern-lehrer"):
        for p in (ROOT / top).rglob("*"):
            if p.is_file() and not (FAKE / "break/snapshot").exists():
                print(json.dumps({"type": "file", "path": "/" + str(p.relative_to(ROOT))}))


def build(backend):
    conf = json.loads((LIB / "models.json").read_text())["runtime"]
    b = ROOT / conf["dir"].lstrip("/") / conf["rev"] / backend / "bin"
    b.mkdir(parents=True, exist_ok=True)
    (b / "llama-server").write_text(f"#!/bin/sh\n# built here {backend}\n")
    (b / "llama-server").chmod(0o755)
    if backend:
        probe = b / "gpu-probe"
        ok = "false" if (FAKE / "break" / f"card-{backend}").exists() else "true"
        hw = json.loads(subprocess.check_output([sys.executable, "-I", str(REPO/"ops/hardware/mag_hw.py"),"detect"]))
        rows = [json.dumps(dict(device=i,pci=p,ok=ok=="true",tested_mib=256,wrong_words=0))
                for i,p in enumerate(g["pci"] for g in hw["gpus"] if g["kind"]=={"hip":"mi50","cuda":"m10"}[backend])]
        probe.write_text("#!/bin/bash\ncat <<'EOF'\n"+"\n".join(rows)+"\nEOF\n"+ok+"\n")
        probe.chmod(0o755)


def install():
    spec = json.loads((LIB / "models.json").read_text())
    r = subprocess.run([sys.executable, "-I", str(REPO / "ops/hardware/mag_hw.py"), "overlay"], input=json.dumps(spec["bots"]["lena"]),
                       capture_output=True, text=True, check=True)
    spec["bots"]["lena"] = json.loads(r.stdout)
    (LIB / "models.json").write_text(json.dumps(spec, indent=2))
    broken("install")
    if active("mag-modeld.service"):
        model("")


if name == "systemctl":
    systemctl()
elif name == "virsh":
    virsh()
elif name == "apt-get":
    apt_get()
elif name == "df":
    print("Avail\n" + ("5G" if (FAKE / "break/space").exists() else "900G"))
elif name == "apt-cache":
    print("  Candidate: 580.196.07")
elif name == "dpkg-query":
    dpkg_query()
elif name == "restic":
    restic()
elif name == "mountpoint":
    sys.exit(1 if (FAKE / "break/target").exists() else 0)
elif name == "mag-modeld":
    model(args[2])
elif name == "curl":
    if '4844/api/health' in ' '.join(args):
        broken("gateway-health")
    print(json.dumps([{}] * 4))
elif name == "ops-backup-system":
    broken("backup")
    out = ROOT / "var/lib/mag-backup/system-status.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"last_snapshot": "abc"}))
elif name == "ops-models-build-runtime":
    build("")
elif name == "ops-hardware-build-gpu-runtime":
    build(args[0])
elif name == "ops-models-install":
    install()
