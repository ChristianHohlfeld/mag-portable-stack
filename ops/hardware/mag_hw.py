#!/usr/bin/env python3
"""What this host is made of, and who gets which part of it.

  mag_hw.py detect                      the hardware as JSON (read-only)
  mag_hw.py check [--profile epyc]      every requirement: ok, WARN, FAIL or OPEN (read-only)
  mag_hw.py plan [--backend cpu|hip|cuda] [--count N] [--context KEEP|128k|256k|N] [--write]
                                        CPU sets, cards and context; --write puts it into /etc/mag-stack
  mag_hw.py resolve --backend hip|cuda --devices PCI,PCI
                                        KEY=VALUE for the launcher; fails when a card is not usable
  mag_hw.py boot                        root, once per boot: the plan against the cards that are there
  mag_hw.py overlay                     stdin: a bot's spec from models.json; stdout: with this host's plan

A host without /etc/mag-stack/hardware.json is the reference host (two Xeons,
CPU sets as they stand in the repository): nothing here changes it.
Cards are named by their PCI address and handed to a runtime by UUID, never by
an index. CPU and context are never reduced quietly: what does not fit fails.
MAG_HW_ROOT=<dir> reads a made-up machine (tests); its output says "fixture"
and is no statement about hardware.
"""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = os.environ.get("MAG_HW_ROOT", "")
PLAN = "/etc/mag-stack/hardware.json"
ENV = "/etc/mag-stack/hardware.env"
RUN = "/run/mag-hw"
MARKER = "/run/mag-lehrer-exclusive.json"
KINDS = {("0x1002", "0x66a1"): "mi50", ("0x10de", "0x13bd"): "m10"}
DRIVER = {"mi50": "amdgpu", "m10": "nvidia"}
BACKEND_KIND = {"hip": "mi50", "cuda": "m10"}
GIB = 1024 ** 3
VRAM_MIN = {"mi50": 30 * GIB, "m10": int(7.5 * GIB)}
# What a runtime needs on every card beside weights and context (compute
# buffers, runtime context). An allowance, not a measurement.
CARD_OVERHEAD = {"mi50": int(1.0 * GIB), "m10": int(0.6 * GIB)}
RAM_RESERVE = 16 * GIB
# mag-room/native/llm.hpp: kOutputTokens + kReserveTokens. A slot holds the
# bot's usable context and these.
SLOT_RESERVE = 16384
H3_MAX_CARDS = 3  # ops/video/h3/three-cards*.patch was made for and seen with three


def at(path):
    return Path(ROOT + str(path))


def read(path, default=""):
    try:
        return Path(path).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return default


def number(path, default=None):
    try:
        return int(read(path), 0)
    except ValueError:
        return default


def cpulist(text):
    out = []
    for part in filter(None, text.strip().split(",")):
        a, _, b = part.partition("-")
        out.extend(range(int(a), int(b or a) + 1))
    return out


def cpustr(cpus):
    out, cpus = [], sorted(set(cpus))
    while cpus:
        end = 0
        while end + 1 < len(cpus) and cpus[end + 1] == cpus[end] + 1:
            end += 1
        out.append(str(cpus[0]) if end == 0 else f"{cpus[0]}-{cpus[end]}")
        cpus = cpus[end + 1:]
    return ",".join(out)


# ------------------------------------------------------------------ detection
def read_cpu():
    info = read(at("/proc/cpuinfo"))

    def field(name):
        m = re.search(rf"^{name}\s*:\s*(.*)$", info, re.M)
        return m.group(1).strip() if m else ""
    base = at("/sys/devices/system")
    nodes, sockets = [], set()
    for d in sorted((base / "node").glob("node[0-9]*"), key=lambda p: int(p.name[4:])):
        cpus = cpulist(read(d / "cpulist"))
        cores = []
        for c in cpus:
            topo = base / f"cpu/cpu{c}/topology"
            sockets.add(read(topo / "physical_package_id", "0"))
            if min(cpulist(read(topo / "thread_siblings_list", str(c)))) == c:
                cores.append(c)
        m = re.search(r"MemTotal:\s+(\d+)", read(d / "meminfo"))
        nodes.append({"id": int(d.name[4:]), "cpus": cpus, "cores": cores,
                      "siblings": sorted(set(cpus) - set(cores)), "mem": int(m.group(1)) * 1024 if m else 0})
    return {"vendor": field("vendor_id"), "family": field("cpu family"), "model": field("model"),
            "name": field("model name"), "sockets": len(sockets), "cores": sum(len(n["cores"]) for n in nodes),
            "threads": sum(len(n["cpus"]) for n in nodes), "nodes": nodes,
            "avx2": " avx2" in field("flags"), "virtual": bool(re.search(r"\b(svm|vmx)\b", field("flags")))}


def width(dev, which="current"):
    m = re.search(r"\d+", read(dev / f"{which}_link_width"))
    return int(m.group()) if m else 0


def link(dev):
    """The narrowest link between the chip and the CPU. A card's own bridge
    reports its inner link (an MI50 always x16 Gen4), so the way up counts."""
    path, chain = dev.resolve(), []
    while re.match(r"[0-9a-f]{4}:[0-9a-f]{2}:", path.name):
        if width(path):
            chain.append((width(path), path.name))
        path = path.parent
    if not chain:
        return {"width": 0, "limited_at": "", "slot_width": 0, "slot_speed": ""}
    narrow = min(chain, key=lambda x: x[0])
    slot = dev.resolve().parent.parent  # the card's upstream port
    if not width(slot):
        slot = dev.resolve()
    # The speed of an idle card is lowered by its driver: information only.
    return {"width": narrow[0], "limited_at": narrow[1], "slot_width": width(slot),
            "slot_max_width": width(slot, "max"), "slot_speed": read(slot / "current_link_speed")}


def aer(dev):
    total = 0
    for name in ("aer_dev_correctable", "aer_dev_nonfatal", "aer_dev_fatal"):
        m = re.search(r"TOTAL_ERR_\w+\s+(\d+)", read(dev / name))
        total += int(m.group(1)) if m else 0
    return total


def kfd():
    """PCI address -> position and UUID, in the order the ROCm runtime counts."""
    out, order = {}, 0
    nodes = at("/sys/class/kfd/kfd/topology/nodes")
    for d in sorted(nodes.glob("[0-9]*"), key=lambda p: int(p.name)) if nodes.exists() else []:
        prop = dict(line.split() for line in read(d / "properties").splitlines() if len(line.split()) == 2)
        if int(prop.get("simd_count", 0)) == 0:
            continue
        loc = int(prop.get("location_id", 0))
        pci = "%04x:%02x:%02x.%d" % (int(prop.get("domain", 0)), loc >> 8 & 255, loc >> 3 & 31, loc & 7)
        uid = int(prop.get("unique_id", 0))
        out[pci] = {"ordinal": order, "uuid": "GPU-%016x" % uid if uid else "", "others": strangers(read(d / "gpu_id"))}
        order += 1
    return out


def strangers(gpu_id):
    """Memory on a card held by services that are not MAG's (the phone's
    vision service, for one): the model cannot count on it."""
    total = 0
    for held in at("/sys/class/kfd/kfd/proc").glob(f"*/vram_{gpu_id}"):
        unit = read(at(f"/proc/{held.parent.name}/cgroup"))
        if not re.search(r"mag-(model@|h3d|idol|lehrer)", unit):
            total += number(held, 0)
    return total


def nvidia():
    """What the NVIDIA driver itself says: PCI address -> UUID, memory."""
    if not at("/proc/driver/nvidia/version").exists():
        return {}, "kein NVIDIA-Treiber geladen"
    tool = os.environ.get("MAG_HW_NVIDIA_SMI", "nvidia-smi")
    try:
        r = subprocess.run([tool, "--query-gpu=pci.bus_id,uuid,memory.total,memory.used,temperature.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {}, f"nvidia-smi: {e.__class__.__name__}"
    out = {}
    for line in r.stdout.splitlines():
        f = [x.strip() for x in line.split(",")]
        m = re.fullmatch(r"(?:[0-9A-Fa-f]{4})?([0-9A-Fa-f]{4}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}\.[0-7])", f[0]) if len(f) == 5 else None
        if m and f[2].isdigit():
            out[m.group(1).lower()] = {"uuid": f[1], "vram": int(f[2]) * 1024 ** 2,
                                       "used": int(f[3]) * 1024 ** 2 if f[3].isdigit() else None,
                                       "temp": int(f[4]) if f[4].isdigit() else None}
    return out, "" if r.returncode == 0 else f"nvidia-smi endet mit {r.returncode}"


def read_gpus():
    gpus, unknown = [], []
    amd = kfd()
    devices = at("/sys/bus/pci/devices")
    found = sorted(devices.iterdir()) if devices.exists() else []
    nv, nv_error = nvidia() if any(read(d / "device") == "0x13bd" for d in found) else ({}, "")
    for d in found:
        ids = (read(d / "vendor"), read(d / "device"))
        kind = KINDS.get(ids)
        if not kind:
            if ids[0] in ("0x1002", "0x10de") and read(d / "class")[:4] in ("0x03", "0x12"):
                unknown.append(f"{d.name} ({ids[0][2:]}:{ids[1][2:]})")
            continue
        driver = (d / "driver").resolve().name if (d / "driver").exists() else ""
        g = {"pci": d.name, "kind": kind, "card": d.resolve().parent.parent.name, "numa": max(0, number(d / "numa_node", 0)),
             "driver": driver, "link": link(d), "aer": aer(d.resolve()) + aer(d.resolve().parent.parent), "uuid": "", "vram": 0,
             "used": None, "temp": None, "ordinal": None, "others": 0}
        why = "" if driver == DRIVER[kind] else f"Treiber {DRIVER[kind]} nicht gebunden" + (f" (statt dessen {driver})" if driver else "")
        if kind == "mi50":
            g["vram"], g["used"] = number(d / "mem_info_vram_total", 0), number(d / "mem_info_vram_used")
            temps = [number(p) for p in d.glob("hwmon/hwmon*/temp*_input")]
            g["temp"] = max((t // 1000 for t in temps if t), default=None)
            caps = [number(p) for p in d.glob("hwmon/hwmon*/power1_cap")]
            g["power_cap_w"] = max((c // 1_000_000 for c in caps if c), default=None)
            entry = amd.get(d.name)
            if entry:
                g.update(entry)
            why = why or ("" if entry else "fehlt in der KFD-Topologie (ROCm sieht die Karte nicht)")
            why = why or ("" if g["uuid"] else "ohne eindeutige Kennung (unique_id)")
        else:
            entry = nv.get(d.name)
            if entry:
                g.update(entry)
            why = why or ("" if entry else "von nvidia-smi nicht gemeldet" + (f" ({nv_error})" if nv_error else ""))
        why = why or ("" if g["vram"] >= VRAM_MIN[kind] else
                      f"nur {g['vram'] / GIB:.1f} GiB Speicher, erwartet mindestens {VRAM_MIN[kind] / GIB:.1f}")
        g["ready"], g["why"] = not why, why
        gpus.append(g)
    return gpus, unknown


def read_nvme():
    out = []
    base = at("/sys/class/nvme")
    for d in sorted(base.glob("nvme[0-9]*")) if base.exists() else []:
        dev = d / "device"
        size = sum(number(b / "size", 0) * 512 for b in at("/sys/block").glob(d.name + "n[0-9]*"))
        out.append({"name": d.name, "pci": dev.resolve().name, "model": read(d / "model"), "state": read(d / "state"),
                    "size": size, "width": width(dev), "max_width": width(dev, "max"), "speed": read(dev / "current_link_speed")})
    return out


def memory_devices():
    """Type 17 records from dmi_sysfs, or the kernel's raw SMBIOS table."""
    entries = at('/sys/firmware/dmi/entries')
    if entries.is_dir():
        paths = sorted(p/'raw' for p in entries.iterdir() if p.name.startswith('17-'))
        if paths:
            for path in paths:
                yield path.read_bytes()
            return
    table = at('/sys/firmware/dmi/tables/DMI').read_bytes()
    pos = 0
    while pos < len(table):
        if pos+4 > len(table) or table[pos+1] < 4:
            raise ValueError('SMBIOS-Kopf beschädigt')
        end = table.find(b'\0\0',pos + table[pos+1])
        if end < 0:
            raise ValueError('SMBIOS-Tabelle unvollständig')
        if table[pos] == 127:
            break
        if table[pos] == 17:
            yield table[pos:end+2]
        pos = end+2


def dimms():
    """Only slot and capacity leave this function, never serials."""
    slots = {}
    try:
        for data in memory_devices():
            if (len(data)<18 or data[0]!=17 or not 18<=data[1]<=len(data)
                    or not data.endswith(b'\0\0')):
                raise ValueError('SMBIOS Typ 17 beschädigt')
            size = int.from_bytes(data[12:14],'little')
            if size == 0x7fff:
                if data[1] < 32:
                    raise ValueError('DIMM-Größe fehlt')
                size = int.from_bytes(data[28:32],'little') & 0x7fffffff
            elif size == 0xffff:
                size = 0
            elif size & 0x8000:
                size = (size & 0x7fff)//1024
            strings = data[data[1]:].split(b'\0')
            locator = strings[data[16]-1].decode('ascii').upper().strip() if data[16] else ''
            # Channel letter and slot digit. The MZ32-AR0 counts DIMM_P0_A0 and
            # DIMM_P0_A1, other boards 1 and 2: the digit stays as it is printed.
            match = re.search(r'(?:^|[^A-Z]|DIMM)([A-H])[-_ ]?([0-2])$',locator)
            if not match:
                if size:
                    raise ValueError('Belegter DIMM ohne eindeutige Steckplatzbezeichnung')
                continue
            slot = ''.join(match.groups())
            if slot in slots:
                raise ValueError('Doppelte DIMM-Bezeichnung '+slot)
            slots[slot] = size
    except PermissionError:
        return {}, 'Keine Leserechte auf SMBIOS, mit sudo prüfen'
    except FileNotFoundError:
        return {}, 'SMBIOS fehlt. dmi_sysfs mit sudo modprobe dmi_sysfs laden und erneut prüfen'
    except (OSError,IndexError,UnicodeError):
        return {}, 'SMBIOS Typ 17 nicht lesbar'
    except ValueError as exc:
        return {}, str(exc)
    return slots, '' if slots else 'Keine zuordenbaren SMBIOS Typ 17 Einträge'


def ram_channels(hw, requested=''):
    if hw.get('dmi_error'):
        return False, hw['dmi_error']
    slots = hw.get('dimms',{})
    occupied = sorted(k for k,v in slots.items() if v)
    if requested:
        want = requested.upper().split(',')
        if not all(re.fullmatch('[A-H][0-2]',s) for s in want) or len(set(want)) != len(want):
            raise ValueError('RAM-Steckplätze z.B. H1,C1,G1,D1')
        missing = sorted(set(want)-set(occupied))
    else:
        missing = sorted(set('ABCDEFGH')-{s[0] for s in occupied})
    text = 'SMBIOS belegt: ' + (', '.join(occupied) or 'nicht nachweisbar')
    if missing:
        text += '. Fehlend, abgeschaltet oder nicht nachweisbar: ' + ', '.join(missing)
    reported = sum(slots.values()) / 1024
    mismatch = hw['mem'] < reported * GIB * 0.96
    if mismatch:
        text += f'. Firmware meldet {reported:g} GiB, Linux nur {hw["mem"]/GIB:.1f} GiB. Abschaltung im BIOS/BMC prüfen'
    return not missing and not mismatch, text


def epyc_identity(hw):
    cpu = hw['cpu']
    return (hw['board'].startswith('MZ32-AR0') and '7K62' in cpu['name'] and
            (cpu['vendor'],cpu['family'],cpu['model']) == ('AuthenticAMD','23','49'))


def detect():
    slots, dmi_error = dimms()
    gpus, unknown = read_gpus()
    total = re.search(r"MemTotal:\s+(\d+)", read(at("/proc/meminfo")))
    mcs = list(at("/sys/devices/system/edac/mc").glob("mc[0-9]*"))
    version = read(at("/proc/driver/nvidia/version")).splitlines()
    return {"source": "fixture" if ROOT else "hardware", "board": read(at("/sys/class/dmi/id/board_name")),
            "bios": read(at("/sys/class/dmi/id/bios_version")), "kernel": read(at("/proc/sys/kernel/osrelease")),
            "cpu": read_cpu(), "mem": int(total.group(1)) * 1024 if total else 0, "dimms": slots, "dmi_error": dmi_error,
            "ecc": {"controllers": len(mcs), "readable": all(read(m / k).isdecimal() for m in mcs for k in ("ue_count","ce_count")), "corrected": sum(number(m / "ce_count", 0) for m in mcs),
                    "uncorrected": sum(number(m / "ue_count", 0) for m in mcs)},
            "kvm": at("/dev/kvm").exists(), "nvidia_driver": version[0] if version else "",
            "gpus": gpus, "unknown_accelerators": unknown, "nvme": read_nvme()}


# --------------------------------------------------------------------- model
def gguf_header(path):
    """The metadata of a GGUF file (its tensors are not read)."""
    fmt = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
    with open(path, "rb") as f:
        def take(f_):
            size = struct.calcsize("<" + f_)
            return struct.unpack("<" + f_, f.read(size))

        def text():
            return f.read(take("Q")[0]).decode("utf-8", "replace")

        def value(kind):
            if kind == 8:
                return text()
            if kind == 9:
                inner, n = take("IQ")
                return [value(inner) for _ in range(n)]
            return take(fmt[kind])[0]
        if f.read(4) != b"GGUF":
            raise ValueError(f"{path}: keine GGUF-Datei")
        _, _, n = take("IQQ")
        out = {}
        for _ in range(n):
            key = text()
            out[key] = value(take("I")[0])
        return out


def model_facts(path, draft=""):
    """Size of the files and what a token of context costs (attention layers only, f16)."""
    head = gguf_header(at(path))
    arch = head["general.architecture"]

    def key(name, default=0):
        return head.get(f"{arch}.{name}", default)
    layers = key("block_count")
    heads = key("attention.head_count")
    kv = key("attention.head_count_kv", heads)
    per_layer = kv if isinstance(kv, list) else [kv] * layers
    most = max(heads) if isinstance(heads, list) else heads
    size = key("attention.key_length") or key("embedding_length") // max(1, most)
    vsize = key("attention.value_length") or size
    # DeepSeek-like models (GLM, Kimi) keep a compressed K only.
    if key("attention.kv_lora_rank") or key("attention.key_length_mla"):
        per_token = layers * (key("attention.kv_lora_rank", 512) + key("rope.dimension_count", 64)) * 2
    else:
        per_token = sum(n * (size + vsize) * 2 for n in per_layer)
    split = head.get("split.count", 0)
    files = [at(path)]
    if split > 1:
        files = sorted(at(path).parent.glob(re.sub(r"-\d{5}-of-\d{5}\.gguf$", "-*-of-*.gguf", Path(path).name)))
    return {"arch": arch, "layers": layers, "ctx_train": key("context_length"), "kv_per_token": per_token,
            "bytes": sum(p.stat().st_size for p in files),
            "draft_bytes": at(draft).stat().st_size if draft and at(draft).exists() else 0,
            "file_type": head.get("general.file_type")}


def context_budget(text, slots, facts, current):
    """(tokens a slot holds, tokens a bot can use, tokens of the whole pool)."""
    if str(text).upper() == "KEEP":
        per_slot = current // slots
        return per_slot, max(per_slot // 2, per_slot - SLOT_RESERVE), current, False
    m = re.fullmatch(r"(\d+)(k?)", str(text).lower())
    if not m:
        raise ValueError(f"Kontext '{text}': KEEP, 128k, 256k oder eine Zahl")
    usable = int(m.group(1)) * (1024 if m.group(2) else 1)
    if usable < 4096:
        raise ValueError(f"Kontext {usable}: mindestens 4096 Token je Bot")
    per_slot = -(-(usable + SLOT_RESERVE) // 256) * 256
    if facts and facts["ctx_train"] and per_slot > facts["ctx_train"]:
        raise ValueError(f"{usable} nutzbare Token je Bot brauchen {per_slot} je Platz, das Modell kann {facts['ctx_train']}; "
                         f"höchstens möglich: {max(0, facts['ctx_train'] - SLOT_RESERVE)}. Es wird nichts gekürzt.")
    return per_slot, usable, per_slot * slots, True


# ---------------------------------------------------------------------- plan
def cpu_sets(cpu, reserve=0):
    """Who computes where. Two sockets: the model has the physical cores of
    the node with the most memory, everything else the hyperthreads of both.
    One socket: a third of the cores (both threads) is kept for everything
    else, because there is no second socket to go to."""
    nodes = [n for n in cpu["nodes"] if n["cores"]]
    if not nodes or cpu["cores"] < 8:
        raise ValueError(f"nur {cpu['cores']} Kerne gefunden; mindestens 8 nötig")
    siblings = {c: s for n in nodes for c, s in zip(n["cores"], n["siblings"])} if all(
        len(n["siblings"]) == len(n["cores"]) for n in nodes) else {}
    if cpu["sockets"] > 1 and len(nodes) > 1 and siblings:
        best = max(nodes, key=lambda n: (n["mem"], n["id"]))
        other = min((n for n in nodes if n is not best), key=lambda n: n["id"])
        return {"model": cpustr(best["cores"]), "model_nodes": str(best["id"]),
                "service": cpustr(siblings.values()), "background": cpustr(other["siblings"]), "background_nodes": str(other["id"])}
    cores = [c for n in nodes for c in n["cores"]]
    keep = reserve or max(4, len(cores) // 3)
    if not 2 <= keep <= len(cores) - 4:
        raise ValueError(f"{keep} Kerne für die übrigen Dienste passen nicht zu {len(cores)} Kernen")
    model, rest = cores[:-keep], cores[-keep:]
    late = rest[len(rest) // 2:]

    def both(some):
        return cpustr(some + [siblings[c] for c in some if c in siblings])

    def homes(some):
        return cpustr(n["id"] for n in nodes if set(n["cores"]) & set(some))
    # Memory of every node of the socket: a model on two thirds of the cores
    # is limited by memory bandwidth, and all channels belong to it.
    return {"model": cpustr(model), "model_nodes": cpustr(n["id"] for n in nodes),
            "service": both(rest), "background": both(late), "background_nodes": homes(late)}


def kern_ordinals():
    """The cards the Kern trainer takes by its own unit (not ours, only read)."""
    if ROOT:
        text = read(at("/fixture/kern"))
    else:
        r = subprocess.run(["systemctl", "show", "mag-lehrer.service", "-p", "Environment", "--value"], capture_output=True, text=True)
        text = r.stdout
    m = re.search(r"ROCR_VISIBLE_DEVICES=([0-9,]+)", text)
    return [int(x) for x in m.group(1).split(",") if x] if m else []


def fits(facts, pool, cards):
    """Whether weights, drafter and context fit, whole layers on each card."""
    unit = (facts["bytes"] + facts["draft_bytes"] + facts["kv_per_token"] * pool) / max(1, facts["layers"])
    room = [max(0, c["vram"] - c["others"] - CARD_OVERHEAD[c["kind"]]) for c in cards]
    return sum(int(r // unit) for r in room) >= facts["layers"], unit * facts["layers"]


def choose_cards(hw, backend, count, facts, pool, kern):
    kind = BACKEND_KIND[backend]
    have = [g for g in hw["gpus"] if g["kind"] == kind]
    ready = [g for g in have if g["ready"]]
    if not have:
        raise ValueError(f"Backend {backend}: keine {kind.upper()} im Rechner. Es wird nicht auf die CPU ausgewichen.")
    broken = [f"{g['pci']}: {g['why']}" for g in have if not g["ready"]]
    if kind == "mi50":
        free = [g for g in ready if g["pci"] not in kern]
        tries = [free[-count:]] if count else [free[-n:] for n in range(1, len(free) + 1)]
        if count and len(free) < count or not free:
            raise ValueError(f"Backend hip: {count or 1} freie MI50 verlangt, {len(free)} vorhanden (bereit {len(ready)}, davon für Kern "
                             f"reserviert: {', '.join(kern) or 'keine'})" + ("; " + "; ".join(broken) if broken else ""))
    else:
        cards = {}
        for g in ready:
            cards.setdefault(g["card"], []).append(g)
        whole = [c for c in cards.values() if len(c) == 4]
        chips = [g for c in whole for g in c]
        if count and (count % 4 or count > len(chips)) or not chips:
            raise ValueError(f"Backend cuda: {count or 4} M10-Chips verlangt (ganze Karten zu vier), {len(chips)} auf vollständigen Karten bereit"
                             + ("; " + "; ".join(broken) if broken else ""))
        tries = [chips[:count]] if count else [chips[:n] for n in range(4, len(chips) + 1, 4)]
    for chosen in tries:
        ok, need = fits(facts, pool, chosen)
        if ok:
            return [g["pci"] for g in chosen]
    taken = sum(g["others"] for g in tries[-1])
    raise ValueError(f"Backend {backend}: Modell und Kontext brauchen rund {need / GIB:.1f} GiB, auf {len(tries[-1])} Karten/Chips passen sie nicht"
                     + (f" (dort hält ein fremder Dienst {taken / GIB:.1f} GiB)" if taken else "") + ". "
                     "Weniger Kontext oder mehr Karten; es wird nichts gekürzt und nichts auf die CPU verschoben.")


def make_plan(hw, spec, backend="cpu", count=0, context="KEEP", reserve=0, facts=None, kern=None):
    profile = 'epyc' if hw['cpu']['vendor']=='AuthenticAMD' or hw['board'].startswith('MZ32-AR0') else 'host'
    if profile == 'epyc' and not epyc_identity(hw):
        raise ValueError('Board oder EPYC 7K62 nicht identifiziert')
    if profile == 'epyc':
        ok, message = ram_channels(hw)
        if not ok:
            raise ValueError(message)
    cpu = cpu_sets(hw["cpu"], reserve)
    slots = int(spec.get("slots", 1))
    if facts is None and at(spec["model"]["path"]).exists():
        facts = model_facts(spec["model"]["path"], (spec.get("draft") or {}).get("path", ""))
    if facts is None and (backend != "cpu" or str(context).upper() != "KEEP"):
        raise ValueError(f"Modelldatei fehlt: {spec['model']['path']}; ohne sie lässt sich der Speicher nicht rechnen")
    per_slot, usable, pool, capped = context_budget(context, slots, facts, int(spec["ctx"]))
    mi50 = sorted((g for g in hw["gpus"] if g["kind"] == "mi50"), key=lambda g: (g["ordinal"] is None, g["ordinal"], g["pci"]))
    ordinals = kern_ordinals() if kern is None else kern
    kern_cards = [g["pci"] for g in mi50 if g["ordinal"] in ordinals]
    notes = []
    if backend == "cpu":
        devices = []
        if facts:
            nodes = cpulist(cpu["model_nodes"])
            have = sum(n["mem"] for n in hw["cpu"]["nodes"] if n["id"] in nodes)
            need = facts["bytes"] + facts["draft_bytes"] + facts["kv_per_token"] * pool + RAM_RESERVE
            if have < need:
                raise ValueError(f"CPU: Modell und Kontext brauchen rund {need / GIB:.0f} GiB, NUMA-Knoten {cpu['model_nodes']} hat {have / GIB:.0f}")
    else:
        devices = choose_cards(hw, backend, count, facts, pool, kern_cards)
    idol = [g["pci"] for g in mi50 if g["ready"] and g["pci"] not in devices]
    if len(ordinals) > len(kern_cards) and mi50:
        notes.append(f"Kern verlangt die Karten {ordinals}, zugeordnet sind {len(kern_cards)}")
    for g in hw["gpus"]:
        if g["others"] > GIB // 4:
            notes.append(f"{g['pci']}: {g['others'] / GIB:.1f} GiB belegt ein Dienst, der nicht zu MAG gehört")
        if not g["ready"]:
            notes.append(f"{g['pci']} ({g['kind']}) bleibt außen vor: {g['why']}")
    return {"schema": 1, "profile": profile, "source": hw["source"], "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "host": {"board": hw["board"], "cpu": hw["cpu"]["name"], "vendor": hw["cpu"]["vendor"],
                     "build_cpu": "%s-%s-%s" % (hw["cpu"]["vendor"], hw["cpu"]["family"], hw["cpu"]["model"])},
            "cpu": cpu,
            "model": {"backend": backend, "devices": devices, "cpus": cpu["model"], "numa": cpu["model_nodes"],
                      "threads": len(cpulist(cpu["model"])), "slots": slots, "ctx": pool,
                      "ctx_per_slot": per_slot if capped else None, "usable_per_bot": usable},
            "kern": kern_cards, "idol": idol,
            "uuid": {g["pci"]: g["uuid"] for g in hw["gpus"] if g["uuid"]},
            "expect": {"mi50": len(mi50), "m10": sum(g["kind"] == "m10" for g in hw["gpus"]), "nvme": len(hw["nvme"])},
            "facts": facts, "notes": notes}


def plan_env(plan):
    """What scripts, units and the VM helper read (ops/host.sh, vm.cpp)."""
    service = plan["cpu"]["service"]
    out = {"MAG_SERVICE_CPUS": service, "MAG_BUILD_CPUS": service, "MAG_VM_CPUSET": service, "MAG_IDOL_CPUS": service,
           "MAG_BACKGROUND_CPUS": plan["cpu"]["background"], "MAG_BACKGROUND_NODES": plan["cpu"]["background_nodes"],
           "MAG_MODEL_CPUS": plan["cpu"]["model"], "MAG_MODEL_NODES": plan["cpu"]["model_nodes"],
           "MAG_HOST_CPU_VENDOR": plan["host"]["vendor"]}
    if plan["model"]["ctx_per_slot"]:
        # The room keeps as much of a chat as the slot is sized for. Without
        # this it would go on compacting at its small default.
        out["MAG_ROOM_CTX_TOKENS"] = str(plan["model"]["usable_per_bot"])
    return "".join(f"{k}={v}\n" for k, v in out.items())


def overlay(spec, plan):
    """The bot's spec with this host's place for it; slots, model, drafter and arguments stay as they are."""
    m = plan["model"]
    numa = int(m["numa"]) if m["numa"].isdigit() else m["numa"]
    out = dict(spec, numa=numa, cpus=m["cpus"], threads=m["threads"], ctx=m["ctx"])
    out.pop("ctx_per_slot", None)
    out.pop("placement", None)
    if m["ctx_per_slot"]:
        out["ctx_per_slot"] = m["ctx_per_slot"]
    if m["backend"] != "cpu":
        out["placement"] = {"backend": m["backend"], "devices": m["devices"]}
    if int(spec.get("slots", 1)) != m["slots"]:
        raise ValueError(f"der Plan ist für {m['slots']} Plätze gemacht, die Spezifikation hat {spec.get('slots', 1)}; neu planen")
    return out


# ------------------------------------------------------------------ run time
def resolve(hw, backend, devices, planned=None):
    kind, by_pci = BACKEND_KIND[backend], {g["pci"]: g for g in hw["gpus"]}
    uuids = []
    for pci in devices:
        g = by_pci.get(pci)
        if not g:
            raise ValueError(f"Karte {pci} fehlt")
        if g["kind"] != kind:
            raise ValueError(f"{pci} ist eine {g['kind'].upper()}, das Backend {backend} braucht {kind.upper()}")
        if not g["ready"]:
            raise ValueError(f"Karte {pci}: {g['why']}")
        if planned and planned.get(pci) and planned[pci] != g["uuid"]:
            raise ValueError(f"an {pci} steckt eine andere Karte als geplant (neu planen)")
        uuids.append(g["uuid"])
    if not uuids or len(set(uuids)) != len(uuids):
        raise ValueError("keine oder doppelte Karten")
    if backend == "hip":
        return {"ROCR_VISIBLE_DEVICES": ",".join(uuids), "MAG_DEVICES": ",".join(f"ROCm{i}" for i in range(len(uuids)))}
    return {"CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": ",".join(uuids),
            "MAG_DEVICES": ",".join(f"CUDA{i}" for i in range(len(uuids)))}


def boot(hw, plan):
    """What Idol gets this time, and every difference to the plan."""
    problems, by_pci = [], {g["pci"]: g for g in hw["gpus"]}

    def usable(pci):
        g = by_pci.get(pci)
        why = "fehlt" if not g else g["why"] or ("" if plan["uuid"].get(pci) in (None, g["uuid"]) else "ist eine andere Karte als geplant")
        if why and f"{pci}: {why}" not in problems:
            problems.append(f"{pci}: {why}")
        return not why
    if "%s-%s-%s" % (hw["cpu"]["vendor"], hw["cpu"]["family"], hw["cpu"]["model"]) != plan["host"]["build_cpu"]:
        problems.append("anderer Prozessor als geplant (Hardware umgebaut, aber nicht neu geplant)")
    for pci in list(plan["model"]["devices"]) + plan["kern"]:
        usable(pci)
    idol = [p for p in plan["idol"] if usable(p)]
    if plan["kern"]:
        ordinals = {g["ordinal"] for p, g in by_pci.items() if p in plan["model"]["devices"] and g["kind"] == "mi50"}
        if ordinals & set(kern_ordinals()):
            problems.append("eine Karte des Modells liegt auf einer Nummer, die der Kern-Trainer nimmt")
    for kind in ("mi50", "m10"):
        seen = sum(g["kind"] == kind for g in hw["gpus"])
        if seen != plan["expect"][kind]:
            problems.append(f"{kind.upper()}: {seen} statt {plan['expect'][kind]}")
    if (plan.get("profile") == "epyc" or plan["host"]["vendor"] == "AuthenticAMD"
            or hw["cpu"]["vendor"] == "AuthenticAMD" or hw["board"].startswith("MZ32-AR0")):
        if plan.get("profile") != "epyc" or not epyc_identity(hw):
            problems.append("EPYC-Profil oder Identität fehlt")
        expected = dict(plan["expect"], cores=48, ram_gib=384)
        expected["nvme"] = max(1, expected["nvme"])
        for row in check(hw, expected):
            if row["state"] == "FAIL":
                problems.append(row["name"] + ": " + row["text"])
        if hw["board"] != plan["host"]["board"] or "7K62" not in hw["cpu"]["name"]:
            problems.append("Board oder CPU abweichend")
        ecc = hw["ecc"]
        if not ecc["controllers"] or not ecc["readable"] or ecc["corrected"] or ecc["uncorrected"]:
            problems.append("ECC nicht fehlerfrei nachgewiesen")
        if any(not (0 < (g.get("power_cap_w") or 0) <= 72) for g in hw["gpus"] if g["kind"] == "mi50"):
            problems.append("MI50-Leistungsgrenze")
        if {g["pci"]:g["uuid"] for g in hw["gpus"]} != plan["uuid"] or not all(g["ready"] and g["uuid"] for g in hw["gpus"]):
            problems.append("Kartenbestand abweichend")
        cards = {g["pci"] for g in hw["gpus"] if g["kind"] == "mi50"}
        teacher = {p for p in cards if by_pci[p]["ordinal"] in kern_ordinals()}
        # A plan made before the cards are in (install.sh --interim) names none.
        if (teacher != set(plan["kern"]) or len(teacher) != (2 if cards or plan["expect"]["mi50"] else 0) or
                cards - set(plan["model"]["devices"]) != set(plan["idol"])):
            problems.append("Kartenrollen abweichend")
    h3 = ",".join(str(i) for i in range(min(len(idol), H3_MAX_CARDS)))
    env = {"ROCR_VISIBLE_DEVICES": ",".join(plan["uuid"][p] for p in idol) or "GPU-none",
           "HIP_VISIBLE_DEVICES": h3, "GGML_CUDA_MGPU": h3, "MAG_H3_CARDS": h3}
    return {"ok": not problems, "problems": problems, "source": hw["source"], "idol": idol, "at": int(time.time())}, env


# -------------------------------------------------------------------- checks
OPEN = [
    ("Netzteil", "Nennleistung, Zahl und Belegung der 8-polige Leitungen sind per Software nicht messbar (Rechnung siehe 'Leistung')"),
    ("Kühlung", "MI50 und M10 sind passiv: gerichteter Luftstrom durch jede Karte, unter Last zu prüfen"),
    ("Steckplätze", "Abstand, Riser, Verkabelung und Lane-Aufteilung für 3 MI50 und eine M10 am Board prüfen"),
    ("BIOS", "EPYC-7002-Unterstützung, Above 4G Decoding, SVM, IOMMU und NPS1 prüfen. Bifurcation nur für passende Riser"),
    ("Arbeitsspeicher", "Bestückung aller acht Kanäle und Takt am Board/BMC ablesen; Speichertest vor dem ersten Dienstbetrieb"),
]


def power_worst(gpus, capped):
    cards = len({g["card"] for g in gpus if g["kind"] == "m10"})
    mi50 = sum(g["kind"] == "mi50" for g in gpus)
    return mi50 * (72 if capped else 300) + cards * 225 + 240 + 150


def check(hw, expect, epyc=True, bus_only=False):
    rows = []

    def row(state, name, text):
        rows.append({"state": state, "name": name, "text": text})

    def need(ok, name, text, soft=False):
        row("ok" if ok else "WARN" if soft else "FAIL", name, text)
    cpu = hw["cpu"]
    if epyc:
        need(cpu["vendor"] == "AuthenticAMD" and "EPYC" in cpu["name"], "Prozessor", cpu["name"] or "unbekannt")
        need(cpu["cores"] >= expect["cores"], "Kerne", f"{cpu['cores']} Kerne, {cpu['threads']} Threads (erwartet {expect['cores']})")
        need(epyc_identity(hw), "Board", f"{hw['board'] or 'unbekannt'}, BIOS {hw['bios'] or '?'} (MZ32-AR0 / 7K62 erforderlich)")
        complete, message = ram_channels(hw, expect.get('ram_slots',''))
        need(complete, "RAM-Kanäle", message)
        need(len(cpu["nodes"]) == 1, "NUMA", f"{len(cpu['nodes'])} Knoten (empfohlen NPS1; andere werden verschränkt benutzt)", soft=True)
    else:
        row("ok", "Prozessor", f"{cpu['name']}, {cpu['cores']} Kerne, {len(cpu['nodes'])} NUMA-Knoten")
    need(cpu["avx2"], "AVX2", "vorhanden" if cpu["avx2"] else "fehlt")
    need(hw["kvm"], "KVM", "/dev/kvm vorhanden" if hw["kvm"] else "/dev/kvm fehlt: SVM/VT-x im BIOS einschalten, die Bot-VMs starten sonst nicht")
    # The kernel and firmware keep a few GiB for themselves.
    need(hw["mem"] >= expect["ram_gib"] * 0.96 * GIB, "Arbeitsspeicher", f"{hw['mem'] / GIB:.0f} GiB sichtbar (erwartet {expect['ram_gib']})")
    ecc = hw["ecc"]
    need(ecc["controllers"] > 0, "ECC", f"{ecc['controllers']} Speichercontroller melden Fehlerzähler" if ecc["controllers"] else "kein EDAC-Zähler: ECC ist nicht nachgewiesen", soft=True)
    if ecc["controllers"]:
        need(ecc["uncorrected"] == 0, "ECC-Fehler", f"{ecc['uncorrected']} nicht korrigierbar, {ecc['corrected']} korrigiert")
        if ecc["corrected"]:
            row("WARN", "ECC-Fehler", "korrigierte Fehler: Modul und Sitz prüfen")
    for kind, label, unit in (("mi50", "MI50", 1), ("m10", "M10-Chips", 4)):
        gpus = [g for g in hw["gpus"] if g["kind"] == kind]
        # Before the NVIDIA driver is there the chips can only be counted.
        early = bus_only and kind == "m10"
        ready = gpus if early else [g for g in gpus if g["ready"]]
        want = expect[kind]
        need(len(ready) >= want, label, f"{len(ready)} von {want} am Bus (Treiber folgt)" if early
             else f"{len(ready)} von {want} bereit, {len(gpus)} am Bus")
        for g in gpus:
            if not g["ready"] and not early:
                row("FAIL" if want else "WARN", f"{label} {g['pci']}", g["why"])
            l = g["link"]
            need(l["width"] >= 8, f"PCIe {g['pci']}", f"x{l['width']} (Steckplatz x{l['slot_width']} {l['slot_speed']}, Engstelle {l['limited_at']})")
            if g["aer"]:
                row("WARN", f"PCIe {g['pci']}", f"{g['aer']} PCIe-Fehler seit dem Start (Sitz, Riser)")
            if g["temp"] is not None and g["temp"] >= 82:
                row("FAIL", f"Temperatur {g['pci']}", f"{g['temp']} °C")
            if kind == "mi50" and (g.get("power_cap_w") or 0) > 72:
                row("WARN", f"Leistungsgrenze {g['pci']}", f"{g['power_cap_w']} W statt 72 W; mag-idol/mag-hw senkt sie beim Start")
        if unit == 4:
            cards = {}
            for g in gpus:
                cards.setdefault(g["card"], []).append(g)
            for card, chips in cards.items():
                if len(chips) != 4:
                    row("FAIL", f"M10 {card}", f"nur {len(chips)} von 4 Chips sichtbar")
    if expect["m10"]:
        text = hw["nvidia_driver"]
        good = bool(re.search(r"\b580\.\d+", text)) and "Open Kernel" not in text
        if bus_only and not text:
            row("OPEN", "NVIDIA-Treiber", "noch nicht geladen; NVIDIA führt die M10 im Zweig 580 nicht auf, erst der geladene Treiber zeigt es")
        else:
            need(good, "NVIDIA-Treiber", text or "nicht geladen; nötig ist Zweig 580, nicht 'open' (der letzte mit Maxwell)")
    for u in hw["unknown_accelerators"]:
        row("WARN", "Unbekannte Karte", u)
    need(len(hw["nvme"]) >= expect["nvme"], "NVMe", f"{len(hw['nvme'])} erkannt, {expect['nvme']} erwartet"
         + ("" if len(hw["nvme"]) >= expect["nvme"] else " (Sitz der NVMe und Port-Konfiguration prüfen)"))
    for n in hw["nvme"]:
        need(n["width"] >= min(4, n["max_width"] or 4) and n["state"] == "live", f"NVMe {n['name']}",
             f"{n['model']}, {n['size'] / 1e9:.0f} GB, x{n['width']} von x{n['max_width']}, {n['state']}")
    for name in ("mi50", "m10"):
        if not any(g["kind"] == name for g in hw["gpus"]) and not expect[name]:
            row("ok", name.upper(), "nicht erwartet")
    row("OPEN", "Leistung", f"rechnerisch bis {power_worst(hw['gpus'], False)} W vor dem Setzen der 72-W-Grenze, "
        f"{power_worst(hw['gpus'], True)} W danach (MI50 300/72 W, M10 225 W, CPU 240 W, Rest 150 W; Datenblattwerte, nicht gemessen)")
    if epyc:
        for name, text in OPEN:
            row("OPEN", name, text)
    if at(MARKER).exists():
        row("FAIL", "Kern", "ein Training hält die Maschine; nichts umstellen")
    return rows


# ---------------------------------------------------------------------- main
def write(path, body, mode=0o644):
    target = at(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".next")
    tmp.write_text(body)
    tmp.chmod(mode)
    os.replace(tmp, target)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="verb", required=True)
    sub.add_parser("detect")
    c = sub.add_parser("check")
    c.add_argument("--profile", choices=("epyc", "host"), default="epyc")
    c.add_argument("--ram-slots", default="", help="diagnostic only: expected slots e.g. H1,C1,G1,D1")
    c.add_argument("--json", action="store_true")
    c.add_argument("--bus-only", action="store_true", help="count the M10 on the bus, their driver comes later")
    for name, value in (("mi50", 3), ("m10", 4), ("nvme", 1), ("cores", 48), ("ram-gib", 384)):
        c.add_argument("--" + name, type=int, default=value)
    c = sub.add_parser("plan")
    c.add_argument("--backend", choices=("cpu", "hip", "cuda"), default="cpu")
    c.add_argument("--count", type=int, default=0)
    c.add_argument("--context", default="KEEP")
    c.add_argument("--service-cores", type=int, default=0)
    c.add_argument("--models", default="/usr/local/lib/mag-models/models.json")
    c.add_argument("--bot", default="lena")
    c.add_argument("--write", action="store_true")
    c = sub.add_parser("resolve")
    c.add_argument("--backend", choices=("hip", "cuda"), required=True)
    c.add_argument("--devices", required=True)
    sub.add_parser("boot")
    sub.add_parser("teacher-check")
    sub.add_parser("overlay")
    a = p.parse_args()
    if a.verb == "detect":
        print(json.dumps(detect(), indent=2, ensure_ascii=False))
    elif a.verb == "check":
        rows = check(detect(), {"mi50": a.mi50, "m10": a.m10, "nvme": a.nvme, "cores": a.cores, "ram_gib": a.ram_gib, "ram_slots":a.ram_slots}, a.profile == "epyc", a.bus_only)
        if a.json:
            print(json.dumps({"source": "fixture" if ROOT else "hardware", "rows": rows}, indent=2, ensure_ascii=False))
        else:
            if ROOT:
                print("FIXTURE: erfundene Maschine, keine Aussage über echte Hardware")
            for r in rows:
                print(f"{r['state']:<5} {r['name']}: {r['text']}")
            print(", ".join(f"{sum(r['state'] == s for r in rows)} {s}" for s in ("ok", "WARN", "FAIL", "OPEN")))
        return 1 if any(r["state"] == "FAIL" for r in rows) else 0
    elif a.verb == "plan":
        spec = json.loads(at(a.models).read_text())["bots"][a.bot]
        plan = make_plan(detect(), spec, a.backend, a.count, a.context, a.service_cores)
        if a.write:
            write(ENV, plan_env(plan))
            write(PLAN, json.dumps(plan, indent=2, ensure_ascii=False) + "\n")
        print(json.dumps(plan, indent=2, ensure_ascii=False))
    elif a.verb == "resolve":
        planned = json.loads(at(PLAN).read_text())["uuid"] if at(PLAN).exists() else None
        for k, v in resolve(detect(), a.backend, a.devices.split(","), planned).items():
            print(f"{k}={v}")
    elif a.verb == "overlay":
        spec = json.load(sys.stdin)
        print(json.dumps(overlay(spec, json.loads(at(PLAN).read_text())) if at(PLAN).exists() else spec, ensure_ascii=False))
    elif a.verb == "teacher-check":
        data = at(PLAN).read_bytes()
        plan = json.loads(data)
        status = json.loads(at(RUN + "/status.json").read_bytes())
        boot_id = read(at("/proc/sys/kernel/random/boot_id"))
        if (not boot_id or plan.get('profile') != 'epyc' or status.get('ok') is not True
                or status.get('boot') != boot_id or status.get('plan') != hashlib.sha256(data).hexdigest()
                or not boot(detect(), plan)[0]['ok'] or at(PLAN).read_bytes() != data):
            raise ValueError('Kein aktueller EPYC-Nachweis für den Lehrer')
    elif a.verb == "boot":
        if not at(PLAN).exists():
            print("kein Hardware-Plan: Referenzrechner, nichts zu tun")
            return 0
        at(RUN + "/status.json").unlink(missing_ok=True)
        plan_bytes = at(PLAN).read_bytes()
        plan = json.loads(plan_bytes)
        if not ROOT and plan["model"]["backend"] == "cuda" or plan["expect"]["m10"]:
            # Services run without the right to load modules or make device
            # nodes (NoNewPrivileges): root does it here, once.
            for command in (["modprobe", "nvidia_uvm"], ["nvidia-modprobe", "-u", "-c=0"], ["nvidia-smi", "-L"]):
                if not ROOT:
                    try:
                        subprocess.run(command, capture_output=True, timeout=90)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
        # The graphics drivers load beside this: give them a minute.
        for again in range(1 if ROOT else 13):
            status, env = boot(detect(), plan)
            if status["ok"]:
                break
            if not ROOT and again < 12:
                time.sleep(5)
        status.update(boot=read(at("/proc/sys/kernel/random/boot_id")),
                      plan=hashlib.sha256(plan_bytes).hexdigest())
        if at(PLAN).read_bytes() != plan_bytes:
            raise ValueError("Plan während Prüfung geändert")
        write(RUN + "/idol.env", "".join(f"{k}={v}\n" for k, v in env.items()))
        write(RUN + "/status.json", json.dumps(status, ensure_ascii=False) + "\n")
        print("Hardware wie geplant" if status["ok"] else "ABWEICHUNG vom Hardware-Plan: " + "; ".join(status["problems"]))
        return 0 if status["ok"] else 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError) as e:
        print(f"mag_hw: {e if not isinstance(e, KeyError) else 'Angabe fehlt: ' + str(e)}", file=sys.stderr)
        sys.exit(78)
