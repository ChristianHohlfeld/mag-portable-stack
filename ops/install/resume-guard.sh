#!/usr/bin/env bash
# Install only while the teacher is off. Derive ExecStart from the reviewed
# upstream unit, retaining its gate, hook, fit, arguments and sandbox.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
unit=/etc/systemd/system/mag-lehrer.service
work=/opt/kern-lehrer-dienst
[[ $(systemctl show mag-lehrer.service -p ActiveState --value) =~ ^(inactive|failed)$ ]]
[[ $(git hash-object "$unit") == 0d772eb4b9d3b95b7df9d9358084a32df8076fe6 ]] || { echo 'Unexpected Kern unit'; exit 1; }
python3 -I - "$here/strict-resume.py" "$work/kern/tools/lehrer_remote.py" <<'PY'
from pathlib import Path
import runpy, sys
runpy.run_path(sys.argv[1])['adapt'](Path(sys.argv[2]).read_bytes())
PY
install -D -m 0644 "$here/strict-resume.py" /usr/local/lib/mag-stack/strict-resume.py
dir=/etc/systemd/system/mag-lehrer.service.d
install -d "$dir"
{
  echo '[Service]'
  echo 'ExecStart='
  sed -n 's|^ExecStart=/usr/bin/python3 |ExecStart=/usr/bin/python3 -I /usr/local/lib/mag-stack/strict-resume.py |p' "$unit"
  echo 'RestartPreventExitStatus=1'
  if [[ ${1:-} == resume ]]; then
    [[ $(taskset -c 0-55 python3 -I -c 'import os;print(len(os.sched_getaffinity(0)))') == 56 ]] || exit 1
    echo 'CPUAffinity='
    echo 'CPUAffinity=0-55'
  fi
} > "$dir/.strict.next"
mv "$dir/.strict.next" "$dir/90-mag-strict.conf"
systemctl daemon-reload
systemctl show mag-lehrer.service -p ExecStart --value | grep -F '/usr/local/lib/mag-stack/strict-resume.py' >/dev/null
