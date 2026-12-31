#!/usr/bin/env python3
"""The repository's units on a host with a hardware plan.

  units.py show            the drop-ins, nothing is written
  units.py apply [--root DIR]
  units.py remove [--root DIR]

The unit files keep the reference host's CPU sets. Every one that names CPUs or
memory nodes gets one drop-in, made from the unit file itself, so a new unit
cannot be forgotten. The drop-ins lie in /etc/systemd/system.control, which a
deploy leaves alone (it rewrites the units, and removes mag-120.service.d).
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OPS = HERE.parent
NAME = "80-mag-hardware.conf"
HEAD = "# Written by ops/hardware/units.py from /etc/mag-stack/hardware.json. Do not edit.\n"
RESET = ("CPUAffinity", "AllowedCPUs", "AllowedMemoryNodes", "NUMAMask")


def translate(text, plan):
    cpu = plan["cpu"]
    table = {"28-55": cpu["service"], "28-41": cpu["background"], "14-27": cpu["model"]}
    return re.sub(r"\b(28-55|28-41|14-27)\b", lambda m: table[m.group(1)], text)


def dropins(plan):
    """unit name -> content, for every unit of the repository that needs one."""
    out = {}
    for unit in sorted(OPS.rglob("*.service")):
        lines = []
        for line in unit.read_text().splitlines():
            key = line.partition("=")[0]
            if line.startswith("#") or "=" not in line:
                continue
            if key in RESET:
                new = translate(line, plan)
                if key == "NUMAMask":
                    new = f"NUMAMask={plan['cpu']['background_nodes']}"
                lines += [f"{key}=", new]
                if key == "NUMAMask":
                    lines.append("NUMAPolicy=bind")
            elif key == "ExecStart" and "numactl" in line:
                lines += ["ExecStart=", translate(line, plan).replace("--membind=0", f"--membind={plan['cpu']['background_nodes']}")]
        if lines:
            out[unit.name] = "[Service]\n" + "\n".join(lines) + "\n"
    after = "[Unit]\nWants=mag-hw.service\nAfter=mag-hw.service\n"
    plan_env = "EnvironmentFile=-/etc/mag-stack/hardware.env\n"
    out["mag-120.service"] += plan_env                                  # MAG_ROOM_CTX_TOKENS
    out["mag-idol.service"] = after + out["mag-idol.service"] + plan_env + "EnvironmentFile=-/run/mag-hw/idol.env\n"
    out["mag-h3d.service"] = after + out["mag-h3d.service"] + "EnvironmentFile=-/run/mag-hw/idol.env\n"
    out["mag-modeld.service"] = after + out["mag-modeld.service"]
    place = after
    if plan["model"]["backend"] != "cpu":
        place += "[Service]\nSupplementaryGroups=render video\n"
    out["mag-model@lena.service"] = place
    if plan.get('profile') == 'epyc':
        out["mag-lehrer.service"] = ("[Unit]\nRequires=mag-hw.service\nAfter=mag-hw.service\n"
            "[Service]\nExecStartPre=+/usr/bin/python3 -I /usr/local/lib/mag-models/mag_hw.py teacher-check\n")
    if plan["host"]["vendor"] != "GenuineIntel":
        # The unit sets Intel's knobs (uncore, energy bias) and fails without them.
        out["mag-cpu-tune.service"] = ("[Service]\nExecStartPre=\nExecStart=\n"
                                       "ExecStart=/usr/bin/cpupower frequency-set -g performance\n")
    return out


def remove(root):
    base = root / "etc/systemd/system.control"
    files = sorted(base.glob(f"*.d/{NAME}"))
    for f in files:
        if f.is_symlink() or f.parent.is_symlink() or not f.read_text().startswith(HEAD):
            sys.exit(f"Unmanaged drop-in: {f}")
    for f in files:
        f.unlink()
        if not any(f.parent.iterdir()):
            f.parent.rmdir()


def main():
    args = sys.argv[1:]
    root = Path("/")
    if "--root" in args:
        i = args.index("--root")
        root = Path(args[i + 1])
        del args[i:i + 2]
    if args not in (["show"], ["apply"], ["remove"]):
        sys.exit(__doc__)
    service = root / "etc/systemd/system/mag-hw.service"
    if args == ["remove"]:
        remove(root)
        service.unlink(missing_ok=True)
        return
    made = dropins(json.loads((root / "etc/mag-stack/hardware.json").read_text()))
    if args == ["show"]:
        for unit, body in made.items():
            print(f"# {unit}.d/{NAME}\n{body}")
        return
    remove(root)
    for unit, body in made.items():
        target = root / "etc/systemd/system.control" / f"{unit}.d" / NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(HEAD + body)
    service.parent.mkdir(parents=True, exist_ok=True)
    service.write_text((HERE / "mag-hw.service").read_text())
    print(f"{len(made)} units follow the hardware plan")


if __name__ == "__main__":
    main()
