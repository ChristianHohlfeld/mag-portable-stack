#!/usr/bin/env bash
# Fresh installations only. No updates of existing checkouts or jobs. The
# pinned object supplies the RTL watchdog, the trainer and its systemd units.
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
here=$(cd -- "$(dirname -- "$0")" && pwd)
source "$here/../host.sh"
rev=50b1651a2b1859cbf055c0c2e0b72a2ff0c5d743
src=/var/lib/mag-install/kern-source
work=/opt/kern-lehrer-dienst
out=$work/build-hip
rocm=$MAG_IDOL_BASE/rocm-6.3.4/current
fail() { echo "kern: $*" >&2; exit 1; }
as_owner() { sudo -Hu "$MAG_OWNER" env HIPCC="$rocm/bin/hipcc" HIP_PATH="$rocm" ROCM_PATH="$rocm" \
  PATH="$rocm/bin:$PATH" LD_LIBRARY_PATH="$rocm/lib" KERN_JOBS=8 KERN_LEHRER_HIP=1 KERN_HIP_ARCH=gfx906 "$@"; }

check() {
  bash "$here/verify-teacher.sh"
  local data
  data=$(curl --noproxy '*' -fsS --max-time 10 --retry 5 --retry-connrefused \
    -H 'X-Kern-Lehrer: 1' http://127.0.0.1:8799/v1/info)
  jq -e --arg b "$(cat "$out/BUILD")" '.build==$b and (.build|length)>0' <<<"$data" >/dev/null ||
    fail 'Trainer identity differs from BUILD'
  for u in mag-oom-schutz.timer mag-rtnl-wacht.timer; do systemctl is-active --quiet "$u" || fail "$u"; done
}
if [[ ${1:-} == check ]]; then check; exit; fi
source "$here/../maintenance.sh"
mag_job_lock
[[ ! -e /run/mag-lehrer-exclusive.json && ! -e /etc/mag-stack/kern-hold && ! -e /etc/mag-stack/hardware-hold ]] || fail 'Held or training'
[[ ! -e /var/lib/kern-lehrer/jobs/current.json ]] || fail 'Existing job. Use the migration procedure.'
[[ $MAG_OWNER == chris ]] || fail 'The pinned upstream service requires the owner account chris'
if [[ $1 == source ]]; then
  # Only the root-owned checkout is ever used to install privileged files.
  install -d -m 0700 /var/lib/mag-install
  if [[ ! -d $src/.git ]]; then git init -q "$src"; fi
  if ! git -C "$src" cat-file -e "$rev^{commit}" 2>/dev/null; then
    git -C "$src" fetch --no-tags --depth=1 https://github.com/ChristianHohlfeld/kernengine.de.git "$rev"
  fi
  git -C "$src" checkout -q --detach "$rev"
  git -C "$src" diff --quiet "$rev" -- || fail 'Unexpected local changes'
  exit
fi
[[ $(git -C "$src" rev-parse HEAD) == "$rev" ]] || fail 'Run the network/source phase first'
git -C "$src" diff --quiet "$rev" -- || fail 'Source changed'
if [[ $1 == build ]]; then
  if [[ ! -d /var/lib/kern-lehrer/jobs ]]; then
    install -d -o "$MAG_OWNER" -g "$MAG_OWNER" -m 0700 /var/lib/kern-lehrer{,/jobs}
  fi
  mag_job_lock
  if [[ ! -d $work/.git ]]; then
    [[ ! -e $work || -z $(ls -A "$work") ]] || fail 'Refusing to overwrite an existing teacher'
    install -d -o "$MAG_OWNER" -g "$MAG_OWNER" "$work"
    as_owner git init -q "$work"
  fi
  if ! as_owner git -C "$work" rev-parse --verify HEAD >/dev/null 2>&1; then
    as_owner git -C "$work" fetch --no-tags --depth=1 https://github.com/ChristianHohlfeld/kernengine.de.git "$rev"
    as_owner git -C "$work" checkout -q --detach "$rev"
  fi
  [[ $(as_owner git -C "$work" rev-parse HEAD) == "$rev" ]] || fail 'Existing checkout differs. Preserve the trainer.'
  as_owner git -C "$work" diff --quiet "$rev" -- || fail 'Existing sources differ'
  cd "$work"
  as_owner kern/tools/lehrer.sh "$out"
  trainer=$(as_owner kern/tools/trainer_id.sh "$out/kern_lehrer")
  [[ $trainer =~ ^[0-9a-f]{40}$ ]] || fail 'Invalid trainer ID'
  printf '%s\n' "$trainer" | as_owner tee "$out/BUILD" >/dev/null
  as_owner kern/tools/trainer_id.sh --quelle | as_owner tee "$out/QUELLE" >/dev/null
  printf '%s\n' "$rocm/bin/hipcc" | as_owner tee "$out/.hipcc" >/dev/null
  # Readable to the planner, disabled until the rest of MAG is ready.
  install -d /opt/kern-lehrer
  for unit in mag-lehrer mag-lehrer-update; do
    install -d "/etc/systemd/system/$unit.service.d"
    printf '[Service]\nBindPaths=%s:/opt/kern-lehrer\n' "$work" > "/etc/systemd/system/$unit.service.d/10-eigener-checkout.conf"
  done
  install -m 0644 "$src/kern/tools/mag-lehrer.service" /etc/systemd/system/
  systemctl daemon-reload
  exit
fi
[[ ( $1 == start || $1 == prepare ) && -s $out/BUILD ]] || fail 'Expected source, build, prepare, start or check'
# prepare: everything of start but the teacher itself. It stays held until
# the cards are in and start has seen their proof.
if [[ $1 == start ]]; then
  for lock in /var/lib/mag-idol/gpu.lock{,.idol}; do
    [[ -f $lock ]] && as_owner test -w "$lock" || fail "GPU lock $lock is missing or inaccessible"
  done
  [[ -f /etc/kern-lehrer.env ]] || fail 'Provision /etc/kern-lehrer.env first'
fi
if systemctl is-active --quiet mag-lehrer.service; then check; exit; fi
install_hold=/etc/mag-stack/teacher-install-hold
install -d /etc/mag-stack
touch "$install_hold"
for u in mag-lehrer.service mag-lehrer-update.timer mag-lehrer-update.service; do
  install -d "/etc/systemd/system/$u.d"
  printf '[Unit]\nConditionPathExists=!%s\n' "$install_hold" > "/etc/systemd/system/$u.d/70-install.conf"
done
systemctl daemon-reload
# No automatic fetches or standing orders on first boot. Explicit enablement
# after verifying the Studio release and its trainer id (see REBUILD.md).
for unit in mag-lehrer-update.timer mag-lehrer-update.service; do
  install -d "/etc/systemd/system/$unit.d"
  printf '[Unit]\nConditionPathExists=/etc/mag-stack/allow-kern-updates\n' > "/etc/systemd/system/$unit.d/80-mag-opt-in.conf"
done
install -d /etc/systemd/system/mag-lehrer.service.d
printf '[Unit]\nAfter=mag-hw.service\nRequires=mag-hw.service\n[Service]\nEnvironment=LD_LIBRARY_PATH=%s/lib:%s/lib64\n' \
  "$rocm" "$rocm" > /etc/systemd/system/mag-lehrer.service.d/80-mag.conf
# Keep the upstream installer out of sudoers. Only the three GPU operations
# are needed by the running service. Updates of root files require review.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
KERN_LEHRER_SUDOERS="$tmp/upstream" bash "$src/kern/tools/mag-root-install.sh" "$src" "$rev"
hook=/usr/local/lib/kern-lehrer/mag-exclusive.py
printf '%s ALL=(root) NOPASSWD: %s take, %s enter, %s leave\n' "$MAG_OWNER" "$hook" "$hook" "$hook" > "$tmp/hooks"
visudo -cf "$tmp/hooks" >/dev/null
install -m 0440 "$tmp/hooks" /etc/sudoers.d/kern-lehrer
if [[ $1 == prepare ]]; then bash "$here/resume-guard.sh" held; else bash "$here/resume-guard.sh"; fi
systemctl disable mag-lehrer-update.timer
[[ ! -e /etc/mag-stack/allow-kern-updates ]]
if [[ $1 == prepare ]]; then
  [[ -e $install_hold ]] && ! systemctl is-active --quiet mag-lehrer.service
  for u in mag-oom-schutz.timer mag-rtnl-wacht.timer; do systemctl is-active --quiet "$u" || fail "$u"; done
  exit
fi
# Also gate a direct restart after an interrupted installation.
REPO=$(cd "$here/../.." && pwd)
DONE=/var/lib/mag-install
M10=${MAG_M10_CHIPS:-4}
stop() { fail "$@"; }
source "$here/epyc.sh"
fresh_verify
bash "$here/live.sh" epyc
rm -f "$install_hold"
systemctl start mag-lehrer.service
check
