"""Local build transformation for the pinned AX900 V1.1 ZIP. GPL-2.0."""
import hashlib
from pathlib import Path

# Only offsets, fingerprints and the MAG additions live here.
RULES = {
    'Makefile': ((), '9778f65453dd1ba6ac064638cc2e910381bbf3cc0ed6a8182388873480e963cb', 'c3a22a1e5c7c210f2d61ef2df4d26a7aafceaddfa1221a2dac64464f13f0a31e'),
    'aic_priv_cmd.c': ((1717, 1725, 1752, 2014), '9053f060bb692375cbb1c2767cdf1da22f2ecd5ba48503c4efe6dfc7953534ed', '99c67c71f473d1fc2574b7b694bc910a9890d292ac1b1bc424a7079af8b84005'),
    'rwnx_main.c': ((4150, 4210, 4705), '614ca741ec204f25db025da337bab5fed2c160f0256a4b27181960279b942196', '2bd52a7d88f3ba2450e798b692afa18d1800674692bbe684dc0b70d7a4398b30'),
}
FLAGS = rb"""
# mag-bambu: distro kernels (e.g. Ubuntu 6.8.0-151) backport the 6.13 cfg80211
# set_monitor_channel(wiphy, netdev, chandef) signature. Detect it from the headers.
AIC_CFG80211_H := $(firstword $(wildcard $(srctree)/include/net/cfg80211.h $(KDIR)/include/net/cfg80211.h))
ifneq ($(AIC_CFG80211_H),)
ifneq ($(shell grep -A1 '(\*set_monitor_channel)' $(AIC_CFG80211_H) | grep -c net_device),0)
ccflags-y += -DAIC_MONCH_NETDEV
endif
endif
"""


def adapt(directory):
    outputs = {}
    for name, (positions, before, after) in RULES.items():
        path = directory/name
        data = path.read_bytes()
        if path.is_symlink() or hashlib.sha256(data).hexdigest() != before:
            raise ValueError(f"Unexpected AX900 source: {name}")
        if positions:
            lines = data.splitlines(keepends=True)
            for number in positions:
                line = lines[number-1]
                lines[number-1] = line[:-1] + b" || defined(AIC_MONCH_NETDEV)" + line[-1:]
            data = b"".join(lines)
        else:
            data += FLAGS
        if hashlib.sha256(data).hexdigest() != after:
            raise ValueError(f"Unexpected AX900 result: {name}")
        outputs[path] = data
    for path, data in outputs.items():
        path.write_bytes(data)


if __name__ == "__main__":
    adapt(Path('drivers/aic8800/aic8800_fdrv'))
