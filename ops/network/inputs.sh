#!/usr/bin/env bash
set -euo pipefail
r=${MAG_MIGRATE_ROOT:-}
psk=$r/etc/credstore/mag-bambu.psk
[[ ! -e $r/etc/mag-bambu/wifi-password ]] || psk=$r/etc/mag-bambu/wifi-password
[[ -s $psk && -f $psk && ! -L $psk && $(stat -c '%u:%a' "$psk") =~ ^$EUID:(400|600)$ ]]
python3 -I - "$psk" <<'PY'
import re,sys
from pathlib import Path
if not re.fullmatch(r'[ -~]{8,63}|[0-9a-fA-F]{64}',Path(sys.argv[1]).read_text().removesuffix('\n')):
    sys.exit('Check PSK format')
PY
mac=$r/etc/mag-stack/printer.mac
[[ ! -L $mac ]]
if [[ -f $mac && ! -L $mac ]]; then printer=$(cat "$mac")
else printer=$(sed -nE 's/^dhcp-host=(([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}),192\.168\.237\.10(,.*)?$/\1/p' "$r/etc/mag-bambu/dnsmasq.conf")
fi
[[ $printer =~ ^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$ ]]
