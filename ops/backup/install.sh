#!/usr/bin/env bash
# Installs the local backup (root): scripts, units and timers, then one first
# backup that has to succeed before the timers are enabled.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Root required' >&2; exit 1; }
here=$(cd -- "$(dirname -- "$0")" && pwd)
for cmd in restic jq flock sqlite3 numactl nice ionice systemctl; do
 command -v "$cmd" >/dev/null || { echo "Missing dependency: $cmd" >&2; exit 1; }
done
# units.py supplies the NUMA policy for this machine, including NPS1.
if [[ ! -s /etc/mag-stack/hardware.json ]]; then
  numactl -H | grep -E '^available: 2 nodes \(0-1\)' >/dev/null || {
    echo 'Create the hardware plan before installing on another topology' >&2; exit 1;
  }
fi
[[ ! -e /etc/mag-backup || ( -d /etc/mag-backup && ! -L /etc/mag-backup ) ]] || exit 1
install -d -m 0700 -o root -g root /etc/mag-backup /var/lib/mag-backup/work /var/backups/mag-full
install -d -m 0711 -o root -g root /var/lib/mag-backup
# Never generate a password file: the local repositories are passwordless
# (restic >= 0.17).
restic --help | grep -F -- '--insecure-no-password' >/dev/null ||
  { echo 'Install restic >=0.17 (ops/backup/install-restic-0181.sh)' >&2; exit 1; }
if [[ -e /etc/mag-backup/config.env ]]; then
  [[ -f /etc/mag-backup/config.env && ! -L /etc/mag-backup/config.env ]] || exit 1
  chmod 0600 /etc/mag-backup/config.env
fi
install -d -m 0755 /usr/local/lib/mag-backup
for name in common.sh backup.sh restore.sh maintenance.sh system.sh system-restore.sh install-restic-0181.sh; do
  install -m 0755 "$here/$name" "/usr/local/lib/mag-backup/$name"
done
for unit in "$here"/units/*.service "$here"/units/*.timer; do
  install -m 0644 "$unit" "/etc/systemd/system/$(basename "$unit")"
done
systemctl daemon-reload
"$here/backup.sh" daily
systemctl enable --now mag-backup-daily.timer mag-backup-weekly.timer \
 mag-backup-monthly.timer mag-backup-restore-test.timer mag-backup-monitor.timer
echo 'Local MAG backup active. Passwordless restic: whoever can read the repository can read its contents. Local only; no offsite copy.'
