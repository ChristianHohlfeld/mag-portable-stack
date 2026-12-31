#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../host.sh"
teacher=mag-lehrer.service
show() { systemctl show "$teacher" -p "$1" --value; }
work=/opt/kern-lehrer-dienst
[[ $(show User) == "$MAG_OWNER" && $(show BindPaths) == *"$work:/opt/kern-lehrer"* ]]
[[ $(show ExecStart) == *'/usr/bin/python3 -I /usr/local/lib/mag-stack/strict-resume.py /opt/kern-lehrer/kern/tools/lehrer_remote.py '* ]]
[[ $(show Environment) == *'ROCR_VISIBLE_DEVICES=0,1'* ]]
if grep -Eq '^[[:space:]]*(ROCR_VISIBLE_DEVICES|HIP_VISIBLE_DEVICES|CUDA_VISIBLE_DEVICES)=' /etc/kern-lehrer.env; then exit 1; fi
if grep -qs MZ32-AR0 /sys/class/dmi/id/board_name || grep -qs AuthenticAMD /proc/cpuinfo; then
  jq -e '.profile=="epyc" or .host.vendor=="AuthenticAMD"' /etc/mag-stack/hardware.json >/dev/null
  for field in Requires After; do
    [[ " $(show "$field") " == *' mag-hw.service '* ]]
  done
  [[ $(show ExecStartPre) == *'/usr/local/lib/mag-models/mag_hw.py teacher-check'* ]]
  python3 -I /usr/local/lib/mag-models/mag_hw.py teacher-check
  jq -e '.kern|length==2' /etc/mag-stack/hardware.json >/dev/null
  systemctl is-active --quiet mag-hw.service
fi
if grep -qx 'CPUAffinity=0-55' /etc/systemd/system/mag-lehrer.service.d/90-mag-strict.conf; then
  [[ $(show CPUAffinity) == 0-55 ]]
fi
if systemctl is-active --quiet "$teacher"; then
  pid=$(show MainPID)
  [[ $pid =~ ^[1-9][0-9]*$ ]]
  grep -azFxq /usr/local/lib/mag-stack/strict-resume.py "/proc/$pid/cmdline"
  grep -azFxq ROCR_VISIBLE_DEVICES=0,1 "/proc/$pid/environ"
fi
hook=/usr/local/lib/kern-lehrer/mag-exclusive.py
sudoers=/etc/sudoers.d/kern-lehrer
[[ ! -L $sudoers && $(stat -c '%u:%a' "$sudoers") == 0:440 ]]
printf '%s ALL=(root) NOPASSWD: %s take, %s enter, %s leave\n' "$MAG_OWNER" "$hook" "$hook" "$hook" | cmp - "$sudoers"
visudo -cf "$sudoers" >/dev/null
[[ $(systemctl show mag-lehrer-update.service -p ExecStart --value) == *'/usr/local/lib/mag-stack/teacher-audit.sh'* ]]
/usr/local/lib/mag-stack/firewall.sh check
cmp "$(dirname "$0")/strict-resume.py" /usr/local/lib/mag-stack/strict-resume.py
python3 -I - "$work/kern/tools/lehrer_remote.py" <<'PY'
from pathlib import Path
import runpy,sys
runpy.run_path('/usr/local/lib/mag-stack/strict-resume.py')['adapt'](Path(sys.argv[1]).read_bytes())
PY
