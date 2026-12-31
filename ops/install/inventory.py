#!/usr/bin/env python3
"""Read only names and package identities. Never print file content, commands,
addresses, process environments, journals, private filenames in home or jobs."""
from pathlib import Path
import json
import sys

PATTERNS = (
    "etc/systemd/system/*.service", "etc/systemd/system/*.timer", "etc/systemd/system/*.socket",
    "etc/systemd/system/*.path", "etc/systemd/system/*.slice", "etc/systemd/system/*.d/*.conf",
    "etc/systemd/system.control/*.d/*.conf", "etc/systemd/user/*.service",
    "etc/systemd/user/*.timer", "home/*/.config/systemd/user/*.service",
    "home/*/.config/systemd/user/*.timer", "root/.config/systemd/user/*.service",
    "etc/netplan/*.yaml", "etc/udev/rules.d/*.rules", "etc/dnsmasq.d/*.conf",
    "etc/modprobe.d/*.conf", "etc/modules-load.d/*.conf", "etc/nftables.d/*.nft",
    "etc/cron.d/*", "etc/cron.daily/*", "etc/cron.hourly/*", "etc/sudoers.d/*",
    "etc/sysctl.d/*.conf", "etc/systemd/network/*.network", "etc/systemd/network/*.link",
    "usr/local/bin/*", "usr/local/sbin/*", "usr/local/lib/mag*/**/*.sh",
    "usr/local/lib/mag*/**/*.py", "usr/local/lib/kern-lehrer/**/*.py",
    "usr/local/lib/kern-lehrer/**/*.sh", "usr/src/*/dkms.conf",
)


def inventory(root):
    paths = set()
    for pattern in PATTERNS:
        for f in root.glob(pattern):
            if f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(root.resolve()):
                paths.add('/' + str(f.relative_to(root)))
    return sorted(paths)


if __name__ == '__main__':
    found = inventory(Path('/'))
    if len(sys.argv) == 1:
        print(json.dumps(found, indent=2))
    elif len(sys.argv) == 2:
        expected = set(json.loads(Path(sys.argv[1]).read_text()))
        print(json.dumps(dict(unaccounted=sorted(set(found)-expected), missing=sorted(expected-set(found))), indent=2))
        sys.exit(set(found) != expected)
    else:
        sys.exit('Usage: inventory.py [reviewed-inventory.json]')
