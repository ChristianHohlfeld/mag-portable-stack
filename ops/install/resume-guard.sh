#!/usr/bin/env bash
# resume-guard.sh [resume|held]. Install only while the teacher is off. Derive ExecStart from the reviewed
# upstream unit, retaining its gate, hook, fit, arguments and sandbox.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
source "$here/../host.sh"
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
install -m 0755 "$here/teacher-audit.sh" /usr/local/lib/mag-stack/
update=/etc/systemd/system/mag-lehrer-update.service.d
install -d "$update"
printf '[Service]\nExecStart=\nExecStart=/usr/local/lib/mag-stack/teacher-audit.sh\n' > "$update/.next"
mv "$update/.next" "$update/95-mag-pinned.conf"
# Do not retain the old passwordless installer right on the migrated disk.
hook=/usr/local/lib/kern-lehrer/mag-exclusive.py
sudoers=/etc/sudoers.d/kern-lehrer
[[ ! -L $sudoers ]]
if [[ -e $sudoers && ! -e /var/lib/mag-hardware/before/kern-lehrer.sudoers && -d /var/lib/mag-hardware/before ]]; then
  cp -p "$sudoers" /var/lib/mag-hardware/before/kern-lehrer.sudoers
fi
temp=$(mktemp /etc/sudoers.d/.mag.XXXXXXXX)
printf '%s ALL=(root) NOPASSWD: %s take, %s enter, %s leave\n' "$MAG_OWNER" "$hook" "$hook" "$hook" > "$temp"
visudo -cf "$temp" >/dev/null
chmod 0440 "$temp"
mv -T "$temp" "$sudoers"
systemctl daemon-reload
# held: prepared before the cards are in (kern.sh prepare); start verifies.
[[ ${1:-} == held ]] || bash "$here/verify-teacher.sh"
