#!/usr/bin/env bash
# The timer is report-only. No fetch, service stop, checkout change or restart.
set -euo pipefail
exec 9</var/lib/kern-lehrer/jobs
flock -n 9 || exit 75
[[ ! -e /run/mag-lehrer-exclusive.json && ! -e /etc/mag-stack/kern-hold && ! -e /etc/mag-stack/update-hold ]] || exit 75
python3 -I - <<'PY'
from pathlib import Path
import runpy
runpy.run_path('/usr/local/lib/mag-stack/strict-resume.py')['adapt'](Path('/opt/kern-lehrer/kern/tools/lehrer_remote.py').read_bytes())
PY
