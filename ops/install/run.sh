#!/usr/bin/env bash
# MAG on a fresh Ubuntu 24.04 server, from this repository alone (./install.sh).
# Fresh means: no data of a lost host (that is ops/backup/system-restore.sh),
# but everything running: packages, users, kernel settings, Tailscale, TLS,
# nginx, the audit layer, the golden VM image, Gitea, the model
# runtime and the models (mag-modeld downloads them), speech,
# the Idol worker with its weights, the room, the bots and their VMs, backups.
#
# Phases run in order; each one that went through is remembered in
# /var/lib/mag-install, so running it again goes on where it stopped.
#   sudo ./install.sh                 every phase not yet done
#   sudo ./install.sh --list          the phases and which are done
#   sudo ./install.sh --only PHASE    one phase (again)
#   sudo ./install.sh --from PHASE    that phase and all after it (again)
#   sudo ./install.sh --probe         a trial install on a throwaway server:
#        everything that runs without a tailnet, a domain, KVM or a GPU
#        (no Tailscale, TLS, golden image, bot VMs, Idol, Funnel, backups),
#        no model downloads, a placeholder owner; the room answers on
#        127.0.0.1:8766. Any 2 vCPU / 4 GB Ubuntu 24.04 machine will do.
#   sudo ./install.sh --epyc --interim   the EPYC before its cards are in and
#        before DNS points to it (docs/REBUILD.md, "Zwischenstand"): everything
#        that runs on the CPU. The same command without --interim finishes it.
#
# Secrets are never in the repository. Where one is needed the phase stops
# with what to put where; the templates are in ops/install/templates and
# docs/INSTALL.md lists them all. Builds and downloads run on CPUs 28-55.
set -euo pipefail
export LC_ALL=C.UTF-8
[[ $EUID == 0 ]] || { echo 'Run with sudo: sudo ./install.sh' >&2; exit 1; }
REPO=$(cd -- "$(dirname -- "$(readlink -f "$0")")/../.." && pwd)
DONE=/var/lib/mag-install
[[ ! -e /etc/mag-stack/hardware-hold && ! -e /etc/mag-stack/kern-hold && ! -e /run/mag-lehrer-exclusive.json ]] ||
  { echo 'Migration or training in progress. Installation refused.' >&2; exit 75; }
if [[ ! -s $DONE/profile && ( -e /opt/mag-stack/current || -e /var/lib/kern-lehrer/jobs/current.json || -e /etc/systemd/system/mag-bambu-ap.service ) ]]; then
  echo 'Existing host: use docs/EPYC.md instead of a fresh installation.' >&2
  exit 75
fi
exec 7>/run/lock/mag-install.lock
flock -n 7 || exit 75
source "$REPO/ops/maintenance.sh"
mag_job_lock
TPL=$REPO/ops/install/templates
# Who and where this host is: /etc/mag-stack/host.env, written once from the
# template with the account that ran sudo as its owner (ops/host.env).
install -d -m 0755 /etc/mag-stack
python3 -I "$REPO/ops/install/inputs.py"
if [[ ! -e /etc/mag-stack/host.env ]]; then
  sed "s/^MAG_OWNER=.*/MAG_OWNER=${MAG_OWNER:-${SUDO_USER:-chris}}/" "$TPL/host.env" > /etc/mag-stack/host.env
  chmod 0644 /etc/mag-stack/host.env
fi
# shellcheck source=../host.sh
source "$REPO/ops/host.sh"
OWNER=$MAG_OWNER OWNER_HOME=$MAG_OWNER_HOME
CPUS=${MAG_BUILD_CPUS:-28-55}
# A smaller machine (a trial install) has no CPUs 28-55: then all of them.
taskset -c "$CPUS" true 2>/dev/null || CPUS=0-$(( $(nproc --all) - 1 ))
JOBS=$(( $(nproc) < 12 ? $(nproc) : 12 ))
PROBE=0
[[ " $* " == *" --probe "* ]] && PROBE=1
install -d -m 0700 "$DONE"
EPYC=0 M10=${MAG_M10_CHIPS:-4} INTERIM=0
[[ " $* " == *" --interim "* ]] && INTERIM=1
[[ $M10 == 4 || $M10 == 0 ]] || { echo 'Use 4 for one M10, 0 only with the card removed'; exit 2; }
if (( PROBE )); then
  profile=probe JOBS=2
elif [[ " $* " == *" --epyc "* ]] || grep -qs 'MZ32-AR0' /sys/class/dmi/id/board_name || grep -qs '^epyc$' "$DONE/profile"; then
  EPYC=1 profile=epyc
else profile=standard; fi
if (( INTERIM )); then
  (( EPYC )) || { echo '--interim belongs to the EPYC profile' >&2; exit 2; }
  M10=0
fi
if [[ -f $DONE/profile && $(cat "$DONE/profile") != "$profile" ]]; then
  echo 'Do not reuse an installation (especially --probe) for another profile.' >&2
  exit 3
fi
source "$REPO/ops/install/epyc.sh"
log() { printf '\n== install: %s\n' "$*"; }
note() { printf 'install: %s\n' "$*"; }
stop() { printf '\ninstall: STOPPED in phase %s:\n  %s\nFix that, then run sudo ./install.sh again; it goes on here.\n' "$phase" "$*" >&2; exit 3; }
as_owner() { sudo -u "$OWNER" -H taskset -c "$CPUS" nice -n 10 "$@"; }
pinned() { taskset -c "$CPUS" nice -n 10 "$@"; }

PHASES=(preflight packages users kernel secrets network tailscale trust hardware build libvirt audit golden tls gitea runtime gpu media idol deploy bots funnel peripherals kern backup check)
# What a trial install leaves out (--probe): what needs a tailnet, a domain, KVM or the MI50.
PROBE_SKIP=" peripherals network hardware gpu kern tailscale golden tls idol bots funnel backup "

# ------------------------------------------------------------------ phases
p_preflight() {
  . /etc/os-release
  [[ ${ID:-} == ubuntu && ${VERSION_ID:-} == 24.04 ]] || stop "Ubuntu 24.04 is required (this is ${PRETTY_NAME:-unknown})"
  [[ $(uname -m) == x86_64 ]] || stop 'x86_64 is required'
  id "$OWNER" >/dev/null 2>&1 && [[ -d $OWNER_HOME ]] || stop "the owner account '$OWNER' (MAG_OWNER in /etc/mag-stack/host.env) does not exist"
  note "owner $OWNER ($OWNER_HOME), room https://$MAG_DOMAIN, bots *.$MAG_BOTS_ZONE (/etc/mag-stack/host.env)"
  [[ $REPO == "$OWNER_HOME/mag-stack" ]] || note "WARN: the checkout is $REPO; deploys expect $OWNER_HOME/mag-stack"
  [[ -e /dev/kvm ]] || (( PROBE )) || stop '/dev/kvm is missing: enable virtualisation in the BIOS'
  if (( EPYC )); then
    python3 -I "$REPO/ops/network/ugreen/archive.py"
    unset MAG_UGREEN_ZIP MAG_UGREEN_URL
  fi
  local nodes cpus
  nodes=$(ls -d /sys/devices/system/node/node[0-9]* 2>/dev/null | wc -l)
  cpus=$(nproc --all)
  if [[ -e /etc/mag-stack/hardware.json ]]; then note "hardware plan: $(jq -r '"\(.host.cpu), model \(.model.backend) on \(.cpu.model), the rest on \(.cpu.service)"' /etc/mag-stack/hardware.json 2>/dev/null)"
  else
    (( nodes >= 2 && cpus >= 56 || PROBE )) || note "WARN: $nodes NUMA nodes, $cpus CPUs; the repository's CPU sets are for 2 nodes and 56 CPUs. The hardware phase computes placement before deployment."
  fi
  local free; free=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
  (( free >= 700 || PROBE )) || note "WARN: ${free} GB free; the models and weights need about 600 GB"
  if grep -qs 0x66a1 /sys/bus/pci/devices/*/device; then note 'MI50 found (Idol: photo to 3D, pictures, video; power cap 72 W)'
  else note 'no MI50: the Idol worker stays off; everything else works'; fi
}

p_packages() {
  local list
  list=$(grep -h -v '^#' "$REPO/ops/install/"{packages,room-ocr-packages}.txt | tr '\n' ' ')
  apt-get update
  # shellcheck disable=SC2086
  DEBIAN_FRONTEND=noninteractive apt-get install -y $list
  if (( EPYC )); then
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove \
      amd64-microcode ipmitool iputils-arping iputils-ping adb npm rustup
  fi
  # Go for the browser gateway (mag-room/webrtc), at a fixed minor release.
  snap list go >/dev/null 2>&1 || snap install go --classic --channel=1.27/stable
}

p_users() {
  getent group magbot >/dev/null || groupadd --system magbot
  id magbot >/dev/null 2>&1 || useradd --system --gid magbot --home-dir /var/lib/magbot --shell /usr/sbin/nologin magbot
  install -d -o magbot -g magbot -m 0750 /var/lib/magbot /var/lib/magbot/room
  install -d -m 0755 /etc/magbot /etc/mag-stack
  [[ -e /etc/magbot/config.json ]] || install -m 0644 "$REPO/ops/vm/config.json" /etc/magbot/config.json
  usermod -aG libvirt,kvm "$OWNER"
  if (( PROBE )); then
    install -d /etc/systemd/system.control/mag-120.service.d
    printf '[Service]\nEnvironment=MAG_ROOM_AUTO_VM=0\n' > /etc/systemd/system.control/mag-120.service.d/91-trial-vms.conf
  fi
  # A trial machine has no CPUs 28-55 and one NUMA node: the services run on
  # whatever it has (persistent control drop-ins; deploys leave them alone).
  if (( PROBE )); then
    local u
    for u in mag-120.service mag-modeld.service mag-stt.service mag-idol.service \
             mag-model@.service mag-model-fetch@.service; do
      install -d "/etc/systemd/system.control/$u.d"
      printf '[Service]\nCPUAffinity=\nAllowedCPUs=\nNUMAPolicy=default\n' > "/etc/systemd/system.control/$u.d/90-trial-cpus.conf"
    done
    systemctl daemon-reload
    note 'trial machine: services may use every CPU (/etc/systemd/system.control/*/90-trial-cpus.conf)'
  fi
}

p_kernel() {
  install -m 0644 "$REPO/ops/boot/sysctl-mag.conf" /etc/sysctl.d/60-mag.conf
  sysctl --system >/dev/null
}

# Every secret has its place; this phase checks they are there and creates
# what can be generated. Nothing secret is printed.
p_secrets() {
  python3 -I "$REPO/ops/install/inputs.py"
  if [[ -s /etc/mag-acme/acme-dns.json ]]; then
    jq -e --arg d "$MAG_DOMAIN" --arg z "$MAG_BOTS_ZONE" 'all(.[$d],.[$z]; [.username,.password,.fulldomain,.subdomain]|all(.[];type=="string" and length>0 and (contains("CHANGE_ME")|not)))' /etc/mag-acme/acme-dns.json >/dev/null || stop 'ACME configuration incomplete'
  fi
  local missing=()
  if [[ ! -e /etc/default/mag-room ]]; then
    local pem pub priv
    pem=$(openssl ecparam -name prime256v1 -genkey -noout)
    priv=$(openssl ec -outform DER 2>/dev/null <<<"$pem" | tail -c +8 | head -c 32 | basenc --base64url | tr -d '=\n')
    pub=$(openssl ec -pubout -outform DER 2>/dev/null <<<"$pem" | tail -c 65 | basenc --base64url | tr -d '=\n')
    # Keep both the PEM and its derived private key out of process arguments.
    local line generated
    generated=$(mktemp /etc/default/.mag-room.XXXXXXXX)
    while IFS= read -r line || [[ -n $line ]]; do
      case $line in
        MAG_ROOM_VAPID_PUBLIC=*) printf 'MAG_ROOM_VAPID_PUBLIC=%s\n' "$pub" ;;
        MAG_ROOM_VAPID_PRIVATE=*) printf 'MAG_ROOM_VAPID_PRIVATE=%s\n' "$priv" ;;
        *) printf '%s\n' "$line" ;;
      esac
    done < "$TPL/mag-room.env" > "$generated"
    mv "$generated" /etc/default/mag-room
    note 'wrote /etc/default/mag-room with a new VAPID key pair (web push)'
  fi
  grep -q '^MAG_ROOM_BRAVE_KEY=.\+' /etc/default/mag-room || note 'optional: MAG_ROOM_BRAVE_KEY in /etc/default/mag-room (web search for the bots)'
  if (( PROBE )) && [[ ! -s /var/lib/magbot/room/access.json ]]; then
    # A trial install has no owner on a tailnet: a placeholder nobody logs in with.
    jq '.owners = ["probe@example.invalid"]' "$TPL/access.json" > /var/lib/magbot/room/access.json
    chown magbot:magbot /var/lib/magbot/room/access.json; chmod 0640 /var/lib/magbot/room/access.json
  fi
  if [[ ! -s /var/lib/magbot/room/access.json ]]; then
    missing+=("/var/lib/magbot/room/access.json: copy $TPL/access.json and put the Tailscale login(s) of the owner in \"owners\" (chown magbot:magbot, 0640)")
  elif ! jq -e '.owners | type=="array" and length>0 and all(.[];type=="string" and length>0)' /var/lib/magbot/room/access.json >/dev/null; then
    missing+=("Invalid owner configuration in access.json")
  elif jq -e '.owners | index("owner@example.invalid")' /var/lib/magbot/room/access.json >/dev/null; then
    missing+=('Replace the template owner in access.json')
  elif jq -e --arg login "$MAG_REF_OWNER@github" '.owners | index($login)' /var/lib/magbot/room/access.json >/dev/null && [[ ${MAG_OWNER_LOGIN_OK:-0} != 1 ]]; then
    missing+=('Confirm the reference login locally with MAG_OWNER_LOGIN_OK=1 or replace it')
  fi
  [[ -s /etc/mag-acme/acme-dns.json ]] || (( PROBE || INTERIM )) || missing+=("/etc/mag-acme/acme-dns.json (root 0600): the acme-dns account of $MAG_DOMAIN and $MAG_BOTS_ZONE, see $TPL/acme-dns.json and docs/INSTALL.md (register once: curl -X POST https://auth.acme-dns.io/register, then CNAME _acme-challenge.<name> to its fulldomain)")
  [[ -s /etc/mag-stack/hf-token || $EPYC == 1 ]] || note 'optional: /etc/mag-stack/hf-token (root 0600, a Hugging Face token with access to speridlabs/idol): without it photo to 3D stays off'
  if (( ! PROBE )) && ! tailscale status >/dev/null 2>&1 && [[ ! -s /etc/credstore/tailscale.authkey ]]; then
    note 'Tailscale: /etc/credstore/tailscale.authkey (root 0600) joins without asking; without it use sudo tailscale up after package installation'
  fi
  if (( EPYC )); then
    [[ $MAG_DOMAIN != *.invalid && $MAG_CONTACT != *@example.invalid && $MAG_BOTS_ZONE != *.invalid ]] || stop 'Set the local host identity first'
    [[ -s /etc/mag-stack/printer.mac ]] || missing+=("provision /etc/mag-stack/printer.mac")
    # The teacher and Idol start with the cards: their inputs are asked for then.
    local -a needed=(/etc/credstore/mag-bambu.psk)
    if (( ! INTERIM )); then
      needed+=(/etc/mag-stack/hf-token)
      [[ -s /etc/kern-lehrer.env && ! -L /etc/kern-lehrer.env && $(stat -c '%u:%a' /etc/kern-lehrer.env) == 0:600 ]] ||
        missing+=("provision /etc/kern-lehrer.env (root 0600, reviewed environment, comment if empty)")
    fi
    for file in "${needed[@]}"; do
      [[ -f $file && -s $file && ! -L $file && $(stat -c '%u:%a' "$file") =~ ^0:(400|600)$ ]] ||
        missing+=("$file (root 0600, nonempty)")
    done
  fi
  if (( ${#missing[@]} )); then stop "secrets missing:$(printf '\n  - %s' "${missing[@]}")"; fi
  install -d -m 0755 /etc/mag-acme
  [[ -e /etc/mag-acme/lego.env ]] || { mag_render "$REPO/ops/private-access/env.conf" > /etc/mag-acme/lego.env; chmod 0644 /etc/mag-acme/lego.env; }
  [[ ! -e /etc/mag-acme/acme-dns.json ]] || chmod 0600 /etc/mag-acme/acme-dns.json
  # A trial install downloads no model (mag-modeld leaves them missing).
  if (( PROBE )); then touch /etc/mag-stack/no-model-download; fi
  chown magbot:magbot /var/lib/magbot/room/access.json
  chmod 0640 /var/lib/magbot/room/access.json
}

p_tailscale() {
  bash "$REPO/ops/tailscale/install.sh"
  tailscale status >/dev/null 2>&1 || stop 'Tailscale is not logged in yet: use sudo tailscale up, then run again'
  local ip want
  ip=$(tailscale ip -4 | head -1)
  want=$(grep -h '^MAG_TAILNET_IP=' /etc/mag-stack/host.env | tail -1 | cut -d= -f2)
  if [[ -n $want && $ip != "$want" ]]; then
    stop "Expected $want but received $ip. Adjust DNS and MAG_TAILNET_IP, or transfer the address in the admin console. No other node is modified."
  fi
  MAG_TAILNET_IP=$ip
  MAG_TS_NAME=$(tailscale status --json | jq -er '.Self.DNSName | rtrimstr(".") | select(length>0)')
  if (( INTERIM )) && ! dns_here "$ip"; then
    note "DNS of $MAG_DOMAIN and *.$MAG_BOTS_ZONE does not point to $ip yet: until then the room is reached by $MAG_TS_NAME (docs/REBUILD.md, Zwischenstand)"
    return
  fi
  local dns; dns=$(dig +short "$MAG_DOMAIN" A 2>/dev/null | tail -1)
  [[ $dns == "$ip" ]] || stop "Update DNS for $MAG_DOMAIN to $ip"
  dns=$(dig +short "mag-install-test.$MAG_BOTS_ZONE" A 2>/dev/null | tail -1)
  [[ $dns == "$ip" ]] || stop "Update wildcard DNS for *.$MAG_BOTS_ZONE to $ip"
}
p_trust() {
  bash "$REPO/ops/trust/install-trust.sh"
  [[ -x /usr/local/bin/restic ]] || bash "$REPO/ops/backup/install-restic-0181.sh"
  [[ -x /usr/local/bin/lego ]] || bash "$REPO/ops/private-access/install-lego.sh"
}

p_build() {
  chown -R "$OWNER:$OWNER" "$REPO"
  [[ -f $REPO/build/build.ninja ]] || as_owner cmake -S "$REPO" -B "$REPO/build" -G Ninja -DCMAKE_BUILD_TYPE=Release
  as_owner ninja -C "$REPO/build" -j"$JOBS"
}

p_audit() {
  bash "$REPO/ops/audit/install-audit.sh" --apply
  if (( ! PROBE )); then bash "$REPO/ops/audit/install-tailscale-egress.sh"; fi
}

p_libvirt() {
  systemctl enable --now libvirtd
  virsh net-info default >/dev/null 2>&1 || virsh net-define /usr/share/libvirt/networks/default.xml
  virsh net-autostart default
  # (no grep -q in a pipe: under pipefail its early exit fails the pipe)
  [[ $(virsh net-info default) =~ Active:[[:space:]]+yes ]] || virsh net-start default
}

p_golden() {
  [[ -s /var/lib/libvirt/images/magbot/base/golden.qcow2 ]] && { note 'golden image present'; return; }
  pinned bash "$REPO/ops/vm/build-golden.sh"
}

# nginx's own configuration, the room's certificate and the bots' wildcard.
p_tls() {
  install -m 0644 "$REPO/ops/nginx/nginx.conf" /etc/nginx/nginx.conf
  install -D -m 0644 "$REPO/ops/nginx/nginx-restart.conf" /etc/systemd/system/nginx.service.d/mag-restart.conf
  rm -f /etc/nginx/sites-enabled/default
  systemctl daemon-reload
  nginx -t
  systemctl enable --now nginx
  systemctl reload nginx
  if (( INTERIM )) && ! acme_ready; then
    note "no certificate for $MAG_DOMAIN yet: /etc/mag-acme/acme-dns.json and its two CNAMEs come first (docs/REBUILD.md, Zwischenstand)"
    return
  fi
  install -d -m 0755 /usr/local/lib/mag-acme
  install -m 0755 "$REPO/ops/private-access/issue-cert.sh" "$REPO/ops/private-access/deploy-hook.sh" /usr/local/lib/mag-acme/
  local u
  for u in mag-acme-renew.service mag-acme-renew.timer; do mag_render "$REPO/ops/private-access/$u" > "/etc/systemd/system/$u"; done
  systemctl daemon-reload
  systemctl enable --now mag-acme-renew.timer
  [[ -s /etc/mag-nginx/tls/cert.pem ]] || /usr/local/lib/mag-acme/issue-cert.sh production
  [[ -s /etc/mag-bots/tls/current/cert.pem ]] || bash "$REPO/ops/bots/issue-wildcard.sh" run
}

p_gitea() {
  bash "$REPO/ops/gitea/install.sh"
  systemctl enable --now gitea.service
}

# The model runtime (llama.cpp, pinned) and the speech recognizer:
# built or fetched once into the owner's cache.
p_runtime() {
  as_owner env MAG_BUILD_JOBS="$JOBS" bash "$REPO/ops/models/build-runtime.sh"
}
p_media() {
  as_owner env MAG_STT_JOBS="$JOBS" bash "$REPO/ops/stt/bootstrap.sh"
  # forma is built from its pinned source with the owner's Cargo (rustup):
  # without Cargo the forma plugin stays off, nothing else depends on it.
  if (( EPYC )); then
    as_owner bash "$REPO/ops/forma/bootstrap.sh"
    return
  fi
  as_owner bash "$REPO/ops/forma/bootstrap.sh" || note 'forma not built (install rustup for the owner, then: bash ops/forma/bootstrap.sh)'
}

p_idol() {
  grep -qs 0x66a1 /sys/bus/pci/devices/*/device || { note 'no MI50: Idol skipped'; return; }
  pinned bash "$REPO/ops/idol/env/setup.sh"
  if [[ -f /etc/mag-stack/owner-approved-h3 ]]; then
    for part in fetch build; do
      as_owner bash "$REPO/ops/video/h3/$part.sh"
    done
  fi
}

# The release: room, gateway, model supervisor (it downloads and checks the
# models now), speech, Idol, the bots' sites, timers, boot.
p_deploy() {
  local no_ingress=$PROBE
  # Without the domain's certificate there is no vhost to deploy; the room is
  # then reached by the node's MagicDNS name alone (phase funnel).
  if (( INTERIM )) && [[ ! -s /etc/mag-nginx/tls/cert.pem ]]; then no_ingress=1; fi
  MAG_DEPLOY_NO_INGRESS=$no_ingress MAG_BUILD_JOBS=$JOBS MAG_BUILD_CPUS=$CPUS bash "$REPO/ops/deploy.sh"
  if (( INTERIM && no_ingress )); then systemctl enable --now mag-stack-check.timer mag-bot-saves.timer; fi
  fetch_models
}

# models.json keeps the supervisor from downloading by itself
# (auto_download: false), so a machine without the weights would wait for
# them for ever. The installation fetches what is missing, once, with the
# supervisor's own unit; the supervisor checks the SHA-256 and starts.
fetch_models() {
  local conf=/usr/local/lib/mag-models/models.json status=/run/mag-models/status.json bot kind path
  if (( PROBE )) || [[ -e /etc/mag-stack/no-model-download ]]; then return; fi
  for _ in {1..30}; do [[ -s $status ]] && break; sleep 2; done
  while read -r bot kind path; do
    # A file that is there may be half of one: the supervisor says so.
    if [[ -e $path ]] && ! jq -e --arg b "$bot" '.bots[$b].state | IN("missing", "downloading")' "$status" >/dev/null 2>&1; then continue; fi
    systemctl start --no-block "mag-model-fetch@$bot-$kind.service"
  done < <(jq -r '.bots | to_entries[] | .key as $b | .value | to_entries[]
    | select(.value | type == "object" and ((.url // "") | startswith("https://")) and has("path"))
    | "\($b) \(.key) \(.value.path)"' "$conf")
}

# The room creates and binds a dedicated Golden Image guest for each bot.
p_bots() {
  local state=/var/lib/magbot/room/bots.json
  local deadline=$((SECONDS + 1200))
  until jq -e 'length > 0 and all(.[]; (.vm // "") != "")' "$state" >/dev/null 2>&1; do
    (( SECONDS < deadline )) || stop 'bot VMs are not ready (journalctl -u mag-120)'
    sleep 2
  done
}

p_funnel() {
  if (( EPYC )) && [[ ! -f /etc/mag-stack/s23-acl-reviewed ]]; then
    # Before the phone part is installed nothing answers behind its route.
    (( INTERIM )) && ! systemctl cat s23-native-udp.service >/dev/null 2>&1 ||
      stop 'Review the S23 tailnet grants before configuring HTTPS (docs/REBUILD.md)'
  fi
  bash "$REPO/ops/tailscale/apply-gitea-funnel.sh" || stop 'Check the tailnet policy for the Gitea Funnel'
}

p_backup() {
  bash "$REPO/ops/backup/install.sh"
}

p_check() {
  bash "$REPO/ops/boot/ensure-boot.sh"
  if (( PROBE )); then
    # What a trial install must show: every service of the release up and answering.
    local bad=0 u
    for u in mag-120 mag-audit-gateway mag-audit-webproxy mag-modeld mag-stt mag-browser-webrtc gitea nginx; do
      if systemctl is-active --quiet "$u"; then note "ok      $u"; else note "FAILED  $u"; bad=1; fi
    done
    for url in http://127.0.0.1:8766/readyz http://127.0.0.1:8080/audit/v1/health http://127.0.0.1:3000/api/healthz; do
      if curl --noproxy '*' -fsS --max-time 10 -o /dev/null "$url"; then note "ok      $url"; else note "FAILED  $url"; bad=1; fi
    done
    (( bad == 0 )) || stop 'a service of the trial install is not up (journalctl -u <unit>)'
    note 'PROBE OK: the release installs and runs from the repository alone'
    return
  fi
  if (( INTERIM )); then p_validate_interim; return; fi
  p_validate
  cat <<EOF

MAG is installed. https://$MAG_DOMAIN from a device of the tailnet.
 - Model ready. Status: /usr/local/lib/mag-models/mag-modeld status
 - Bot VMs: each bot's sheet shows its own VM.
 - Local snapshots are on this machine. Disk failure can destroy them.
EOF
}

# ------------------------------------------------------------------ driver
mode=all; target=
args=()
for a in "$@"; do [[ $a == --probe || $a == --epyc || $a == --interim ]] || args+=("$a"); done
set -- "${args[@]}"
case ${1:-} in
  --recheck)
    [[ $# == 1 && ${EPYC:-0} == 1 && ${INTERIM:-0} == 0 ]] || exit 2
    phase=recheck
    recheck_hardware
    exit 0 ;;
  --list) for p in "${PHASES[@]}"; do printf '%-10s %s\n' "$p" "$([[ -e $DONE/$p ]] && echo "done" || echo -)"; done; exit 0 ;;
  --only|--from|--again) mode=${1#--}; target=${2:-}; [[ " ${PHASES[*]} " == *" $target "* ]] || { echo "unknown phase '$target' (--list)" >&2; exit 2; } ;;
  '') ;;
  *) echo 'Usage: sudo ./install.sh [--probe | --epyc [--interim]] [--list | --only PHASE | --from PHASE | --recheck]' >&2; exit 2 ;;
esac
[[ $mode == again ]] && mode=only
# Invalidate the suffix before any phase can fail. The profile alone is
# insufficient when the release or the number of M10 chips has changed.
version=$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo source)
binding="$profile:${M10:-4}:$version:v2"
# The finished installation is another one: every phase runs again with the cards.
if (( ${INTERIM:-0} )); then binding+=:interim; fi
if [[ ! -f $DONE/binding || $(cat "$DONE/binding") != "$binding" ]]; then
  for p in "${PHASES[@]}"; do rm -f "$DONE/$p"; done
fi
echo "$profile" > "$DONE/profile"
echo "$binding" > "$DONE/binding.next"
mv "$DONE/binding.next" "$DONE/binding"
invalidate=0
for p in "${PHASES[@]}"; do
  if [[ $target == "$p" || ! -e $DONE/$p && $PROBE == 0 ]]; then invalidate=1; fi
  if (( invalidate )); then rm -f "$DONE/$p"; fi
done
if [[ ! -e $DONE/peripherals ]]; then rm -f "$DONE"/peripheral-*; fi
started=0
for phase in "${PHASES[@]}"; do
  case $mode in
    only) [[ $phase == "$target" ]] || continue ;;
    from) [[ $phase == "$target" ]] && started=1; (( started )) || continue ;;
    all) [[ $phase != check && -e $DONE/$phase ]] && continue ;;
  esac
  if (( PROBE )) && [[ $PROBE_SKIP == *" $phase "* ]]; then note "skipped (trial install): $phase"; continue; fi
  log "$phase"
  rm -f "$DONE/$phase"
  "p_$phase"
  touch "$DONE/$phase"
done
log 'done'
