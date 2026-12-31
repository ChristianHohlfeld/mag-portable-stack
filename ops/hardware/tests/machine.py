"""A made-up host for the tests: a root directory with the files of /sys, /proc
and /etc that ops/hardware reads. Nothing measured on it says anything about
hardware; every output made from it is marked "fixture"."""
import json
import os
import pathlib
import struct

REPO = pathlib.Path(__file__).resolve().parents[3]
REV = json.loads((REPO / "ops/models/models.json").read_text())["runtime"]["rev"]
GIB = 1024 ** 3
KV = [2 if i in (5, 12, 19, 26, 33, 42, 52) else 0 for i in range(53)]


def gguf(path, size, layers=53, kv=KV, train=1048576):
    """A header with the real model's figures and nothing behind it (sparse)."""
    def text(s):
        return struct.pack("<Q", len(s)) + s.encode()
    fields = [("general.architecture", 8, text("nemotron_h_moe")), ("general.file_type", 4, struct.pack("<I", 15))]
    for name, value in (("block_count", layers), ("context_length", train), ("embedding_length", 2688), ("attention.head_count", 32),
                        ("attention.key_length", 128), ("attention.value_length", 128)):
        fields.append(("nemotron_h_moe." + name, 4, struct.pack("<I", value)))
    fields.append(("nemotron_h_moe.attention.head_count_kv", 9, struct.pack("<IQ", 4, len(kv)) + struct.pack(f"<{len(kv)}I", *kv)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.write(b"GGUF" + struct.pack("<IQQ", 3, 0, len(fields)))
        for key, kind, body in fields:
            f.write(text(key) + struct.pack("<I", kind) + body)
        f.truncate(max(size, f.tell()))


class Machine:
    def __init__(self, root, name="epyc", nodes=1, mi50=3, m10=4, nvidia=True, nvme=4, ram=512, kern="0,1", real_sizes=True):
        self.root = pathlib.Path(root)
        self.port = 1
        self.kfd = 0
        self.smi = []
        self.nvidia_driver = nvidia
        self.put("/proc/sys/kernel/osrelease", "6.8.0-test")
        self.put("/proc/sys/kernel/random/boot_id", "boot-1")
        self.put("/dev/kvm", "")
        self.put("/fixture/kern", f"ROCR_VISIBLE_DEVICES={kern}")
        if name == "xeon":
            self.cpu("GenuineIntel", 6, 79, "Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz", 2, [range(0, 14), range(14, 28)], 28, [126, 252], "S2600CWR")
        else:
            per = 48 // nodes
            # The board's own names: two slots a channel, DIMM_P0_A0 and
            # DIMM_P0_A1. One module a channel sits in slot 1, slot 0 is empty.
            for i,ch in enumerate("ABCDEFGH"):
                self.dimm(ch+'1',ram*1024//8,2*i+1)
                self.dimm(ch+'0',0,2*i)
            self.cpu("AuthenticAMD", 23, 49, "AMD EPYC 7K62 48-Core Processor", 1, [range(i * per, (i + 1) * per) for i in range(nodes)], 48,
                     [ram // nodes] * nodes, "MZ32-AR0-00")
        for _ in range(mi50):
            self.mi50()
        for _ in range(m10):
            self.m10()
        for i in range(nvme):
            self.nvme(i)
        self.driver_state()
        self.model(real_sizes)

    def dimm(self, slot, mib, index=None):
        """One SMBIOS type 17 record, named as the MZ32-AR0 names its slots."""
        if index is None:
            index = 2*"ABCDEFGH".index(slot[0]) + int(slot[1])
        raw = bytearray(32)
        raw[0],raw[1],raw[16] = 17,32,1
        raw[12:14] = min(mib,32767).to_bytes(2,'little')
        raw[28:32] = mib.to_bytes(4,'little')
        self.put(f"/sys/firmware/dmi/entries/17-{index}/raw","").write_bytes(
            bytes(raw) + f'DIMM_P0_{slot}\0\0'.encode())

    # ---------------------------------------------------------------- files
    def path(self, name):
        return self.root / name.lstrip("/")

    def put(self, name, text):
        p = self.path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(text) + "\n")
        return p

    def cpu(self, vendor, family, model, name, sockets, nodes, offset, mem, board):
        info = "".join(f"processor\t: {i}\nvendor_id\t: {vendor}\ncpu family\t: {family}\nmodel\t\t: {model}\nmodel name\t: {name}\n"
                       f"flags\t\t: fpu {'svm' if 'AMD' in vendor else 'vmx'} avx avx2 fma\n\n" for i in range(2))
        self.put("/proc/cpuinfo", info)
        self.put("/proc/meminfo", f"MemTotal:       {sum(mem) * 1024 * 1024 * 98 // 100} kB")
        self.put("/sys/class/dmi/id/board_name", board)
        self.put("/sys/class/dmi/id/bios_version", "TEST")
        self.put("/sys/devices/system/edac/mc/mc0/ce_count", 0)
        self.put("/sys/devices/system/edac/mc/mc0/ue_count", 0)
        for n, cores in enumerate(nodes):
            base = f"/sys/devices/system/node/node{n}"
            self.put(base + "/cpulist", f"{cores[0]}-{cores[-1]},{cores[0] + offset}-{cores[-1] + offset}")
            self.put(base + "/meminfo", f"Node {n} MemTotal:       {mem[n] * 1024 * 1024} kB")
            for c in cores:
                for cpu in (c, c + offset):
                    topo = f"/sys/devices/system/cpu/cpu{cpu}/topology"
                    self.put(topo + "/physical_package_id", n if sockets > 1 else 0)
                    self.put(topo + "/thread_siblings_list", f"{c},{c + offset}")

    def chip(self, where, bus, vendor, device, driver, width):
        """One chip below its own downstream port."""
        address = f"0000:{bus:02x}:00.0"
        d = f"{where}/{address}"
        for k, v in (("vendor", vendor), ("device", device), ("class", "0x030200"), ("numa_node", 0), ("current_link_width", width),
                     ("max_link_width", 16), ("current_link_speed", "16.0 GT/s PCIe")):
            self.put(f"{d}/{k}", v)
        if driver:
            self.path(f"/sys/bus/pci/drivers/{driver}").mkdir(parents=True, exist_ok=True)
            self.path(d + "/driver").symlink_to(self.path(f"/sys/bus/pci/drivers/{driver}"))
        link = self.path(f"/sys/bus/pci/devices/{address}")
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(self.path(d))
        return address, d

    def card(self, width):
        """Root port and the card's upstream port; returns the latter's path."""
        root = f"/sys/devices/pci0000:00/0000:00:{self.port:02x}.0"
        bus = 0x10 + self.port * 8
        self.port += 1
        up = f"{root}/0000:{bus:02x}:00.0"
        for d in (root, up):
            self.put(d + "/current_link_width", width)
            self.put(d + "/max_link_width", 16)
            self.put(d + "/current_link_speed", "8.0 GT/s PCIe")
        return up, bus

    def mi50(self, width=16, vram=32, driver="amdgpu", used=0, temp=40, cap=72):
        up, bus = self.card(width)
        pci, d = self.chip(f"{up}/0000:{bus + 1:02x}:00.0", bus + 2, "0x1002", "0x66a1", driver, 16)
        if driver:
            self.put(d + "/mem_info_vram_total", vram * GIB - 16 * 1024 * 1024)
            self.put(d + "/mem_info_vram_used", used)
            self.put(d + "/hwmon/hwmon0/temp1_input", temp * 1000)
            self.put(d + "/hwmon/hwmon0/power1_cap", cap * 1_000_000)
            node = f"/sys/class/kfd/kfd/topology/nodes/{self.kfd + 1}"
            self.put(node + "/gpu_id", 1000 + self.kfd)
            self.put(node + "/properties", f"simd_count 240\nlocation_id {(bus + 2) << 8}\ndomain 0\nunique_id {0xabc0000 + bus}")
            self.kfd += 1
        return pci

    def m10(self, chips=4, width=8, driver="nvidia", vram=8192):
        up, bus = self.card(width)
        out = []
        for i in range(chips):
            pci, _ = self.chip(f"{up}/0000:{bus + 1:02x}:{i:02x}.0", bus + 2 + i, "0x10de", "0x13bd", driver if self.nvidia_driver else "", width)
            out.append(pci)
            self.smi.append(f"0000{pci.upper()}, GPU-{bus + 2 + i:08x}-0000-0000-0000-000000000000, {vram}, 0, 35")
        return out

    def nvme(self, i, width=4):
        d = f"/sys/devices/pci0000:40/0000:40:{i + 1:02x}.0/0000:{0xe0 + i:02x}:00.0"
        for k, v in (("current_link_width", width), ("max_link_width", 4), ("current_link_speed", "8.0 GT/s PCIe")):
            self.put(f"{d}/{k}", v)
        n = f"/sys/class/nvme/nvme{i}"
        self.put(n + "/model", "TEST SSD")
        self.put(n + "/state", "live")
        self.path(n + "/device").symlink_to(self.path(d))
        self.put(f"/sys/block/nvme{i}n1/size", 2_000_000_000)

    def driver_state(self, version="580.196.07"):
        smi = self.path("/bin/nvidia-smi")
        smi.parent.mkdir(parents=True, exist_ok=True)
        smi.write_text("#!/bin/sh\ncat <<'EOF'\n" + "\n".join(self.smi) + "\nEOF\n")
        smi.chmod(0o755)
        if self.smi and self.nvidia_driver:
            self.put("/proc/driver/nvidia/version", f"NVRM version: NVIDIA UNIX x86_64 Kernel Module  {version}  Test")

    def model(self, real_sizes):
        """The repository's manifest, its files (sparse) and a runtime that is a fake server."""
        conf = json.loads((REPO / "ops/models/models.json").read_text())
        spec = conf["bots"]["lena"]
        home = self.path("/home/chris")
        conf["runtime"]["dir"] = str(home / "rt")
        conf["state_dir"] = str(self.path("/var/lib/mag-models"))
        self.manifest = conf
        for kind, size in (("model", 25477403616), ("draft", 1155907616)):
            name = "/home/chris/models/" + pathlib.Path(spec[kind]["path"]).name
            gguf(self.path(name), size if real_sizes else 4096)
            spec[kind]["path"] = name
        self.put("/usr/local/lib/mag-models/models.json", json.dumps(conf, indent=2))
        for sub in ("", "hip/", "cuda/"):
            b = home / "rt" / REV / sub / "bin"
            b.mkdir(parents=True)
            (b / "llama-server").write_text((pathlib.Path(__file__).parent / "fake_server.py").read_text())
            (b / "llama-server").chmod(0o755)

    def env(self, **more):
        return dict(os.environ, MAG_HW_ROOT=str(self.root), MAG_HW_NVIDIA_SMI=str(self.path("/bin/nvidia-smi")), **more)
