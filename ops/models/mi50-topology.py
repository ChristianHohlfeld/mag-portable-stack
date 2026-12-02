#!/usr/bin/env python3
"""Read-only PCI preconditions for MAG's native peer-memory test."""
import argparse
import itertools
from pathlib import Path
import re
import sys

GIB = 1 << 30
DMA_LIMIT = 1 << 44
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", re.ASCII)


def validate_ids(ids):
    if not 1 <= len(ids) <= 4 or len(set(ids)) != len(ids):
        raise ValueError("Select one to four distinct PCI BDFs")
    if any(not BDF.fullmatch(bdf) for bdf in ids):
        raise ValueError("Use full lowercase PCI BDFs (domain:bus:device.function)")


def inspect_device(root, bdf, require_peer=True):
    p = root / bdf

    def read(name):
        return (p / name).read_text().strip()

    if read("vendor") != "0x1002" or (p / "driver").resolve(strict=True).name != "amdgpu":
        raise ValueError(f"{bdf}: not an AMD GPU bound to amdgpu")
    node = int(read("numa_node"))
    total = int(read("mem_info_vram_total"))
    visible = int(read("mem_info_vis_vram_total"))
    resources = [tuple(int(x, 16) for x in line.split())
                 for line in read("resource").splitlines()]
    failures = []
    print(f"{bdf}: NUMA {node}, VRAM {total/GIB:.3f} GiB, visible {visible/GIB:.3f} GiB")
    if node < 0:
        failures.append("NUMA unknown")
    if not 31 * GIB <= total <= 32 * GIB:
        failures.append("32 GiB physical VRAM required")
    if require_peer and visible < total:
        failures.append("Full VRAM visibility required for peer access")
    for idx in (0, 2):
        start, end, flags = resources[idx]
        size = end - start + 1 if start else 0
        print(f"  BAR{idx}: {start:#x}..{end:#x}, {size/GIB:.6f} GiB")
        if require_peer and not (0 < start <= end < DMA_LIMIT and flags & 0x200):
            failures.append(f"BAR{idx} invalid or outside native 44-bit DMA range")
        if require_peer and idx == 0 and size < 32 * GIB:
            failures.append("BAR0 smaller than 32 GiB")
    for q in (p.resolve(), *p.resolve().parents):
        if (q / "current_link_width").exists():
            print(" ", q.name, (q / "current_link_speed").read_text().strip(),
                  "x" + (q / "current_link_width").read_text().strip())
    print("  IOMMU group:", (p / "iommu_group").resolve().name
          if (p / "iommu_group").exists() else "none")
    return node, failures


def inspect(root, ids, require_peer=True):
    validate_ids(ids)
    nodes = []
    failures = []
    for bdf in ids:
        node, problems = inspect_device(root, bdf, require_peer=require_peer and len(ids) > 1)
        nodes.append(node)
        failures.extend(f"{bdf}: {problem}" for problem in problems)
    if any(n < 0 for n in nodes):
        failures.append("Each GPU must have a known NUMA node")
    elif len(set(nodes)) > 1:
        print("Cross-NUMA layout: interleave only; direct peer traffic requires native data validation")
    for a, b in itertools.combinations(ids, 2):
        print(f"Required peer pair: {a} <-> {b}")
    for problem in failures:
        print("NOT MET:", problem, file=sys.stderr)
    print("Hardware/peer test preconditions:", "NOT MET" if failures else "PASS")
    return not failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-ready", action="store_true")
    parser.add_argument("--staged", action="store_true", help="Inspect host-staged mode without native-peer BAR requirements")
    parser.add_argument("bdfs", nargs="+")
    args = parser.parse_args()
    try:
        ready = inspect(Path("/sys/bus/pci/devices"), args.bdfs, require_peer=not args.staged)
    except (OSError, ValueError, IndexError) as exc:
        print(f"PCI inspection failed: {exc}", file=sys.stderr)
        return 2
    print("Kernel:", Path("/proc/sys/kernel/osrelease").read_text().strip())
    print("Kernel command line:", Path("/proc/cmdline").read_text().strip())
    return 2 if args.require_ready and not ready else 0


if __name__ == "__main__":
    sys.exit(main())
