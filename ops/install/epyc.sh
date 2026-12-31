# shellcheck shell=bash
# Sourced by run.sh. A fresh EPYC installation never needs the old machine's
# manifest or /var/lib/mag-hardware/before. Use the same tests as the move.
INTERIM=${INTERIM:-0}
fresh_memory() {
    [[ -s /etc/mag-stack/memory-passed && ! -L /etc/mag-stack/memory-passed &&
       $(stat -c '%u:%a' /etc/mag-stack/memory-passed) == 0:600 &&
       $(cat /etc/mag-stack/memory-passed) == "$(cat /proc/sys/kernel/random/boot_id)" ]] ||
      stop 'Confirm successful offline memory test first (docs/REBUILD.md)'
}

fresh_evidence() {
  local -a files=("$DONE/binding" /etc/mag-stack/hardware.json /etc/mag-stack/memory-passed "$DONE/probe-hip.jsonl")
  if (( M10 )); then files+=("$DONE/probe-cuda.jsonl"); fi
  sha256sum "${files[@]}"
}

fresh_verify() {
  fresh_memory
  [[ -f $DONE/gpu && -s $DONE/gpu.sha256 ]] && fresh_evidence | cmp -s - "$DONE/gpu.sha256" ||
    stop 'GPU proof missing or obsolete. Use --epyc --recheck after a reboot in a maintenance window.'
  python3 -I "$REPO/ops/hardware/mag_hw.py" boot
}

# --interim: the EPYC before its cards are in and before DNS points to it.
# The room's name and the bots' wildcard resolve to this node.
dns_here() {
  local name
  for name in "$MAG_DOMAIN" "mag-install-test.$MAG_BOTS_ZONE"; do
    [[ $(dig +short "$name" A 2>/dev/null | tail -1) == "$1" ]] || return 1
  done
}

# Both acme-dns accounts are there and DNS delegates the challenges to them.
acme_ready() {
  local name want
  [[ -s /etc/mag-acme/acme-dns.json ]] || return 1
  for name in "$MAG_DOMAIN" "$MAG_BOTS_ZONE"; do
    want=$(jq -er --arg n "$name" '.[$n].fulldomain' /etc/mag-acme/acme-dns.json) || return 1
    [[ $(dig +short "_acme-challenge.$name" CNAME 2>/dev/null | tail -1) == "$want." ]] || return 1
  done
}

# What the hardware phase does without cards: the monitor, the ROCm compiler
# and the teacher's build, and a plan that names no card. No memory
# confirmation is asked for: nothing here puts load on a card.
interim_hardware() {
  local hw=$1 kernel
  kernel=$(uname -r)
  [[ $(python3 -I "$hw" detect | jq '.gpus | length') == 0 ]] ||
    stop 'Cards are installed: run the installation without --interim'
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    "linux-headers-$kernel" "linux-modules-extra-$kernel" linux-firmware dkms libnuma-dev \
    libdrm-dev libelf-dev libtinfo6 libzstd-dev libxml2 libedit2 earlyoom
  usermod -aG render,video "$OWNER"
  bash "$REPO/ops/host/base.sh" fresh
  modprobe dmi_sysfs || :
  python3 -I "$hw" check --profile epyc --cores 48 --ram-gib 384 --nvme 1 --mi50 0 --m10 0
  as_owner bash "$REPO/ops/video/h3/rocm.sh"
  bash "$REPO/ops/install/kern.sh" build
  mag_job_lock
}

p_hardware() {
  local hw=$REPO/ops/hardware/mag_hw.py manifest=$DONE/initial-models.json
  if (( EPYC )); then
    [[ $OWNER == chris ]] || stop 'The pinned upstream teacher uses User=chris. Supply that account for the EPYC installation.'
  fi
  if (( INTERIM )); then
    interim_hardware "$hw"
  elif (( EPYC )); then
    # A plan made without cards (--interim) is not the plan of this machine.
    if jq -e '.expect.mi50 == 0' /etc/mag-stack/hardware.json >/dev/null 2>&1; then
      rm -f /etc/mag-stack/hardware.json /etc/mag-stack/hardware.env
    fi
    fresh_memory
    local kernel
    kernel=$(uname -r)
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      "linux-headers-$kernel" "linux-modules-extra-$kernel" linux-firmware dkms libnuma-dev \
      libdrm-dev libelf-dev libtinfo6 libzstd-dev libxml2 libedit2 earlyoom
    usermod -aG render,video "$OWNER"
    bash "$REPO/ops/host/base.sh" fresh
    modprobe amdgpu
    udevadm settle
    bash "$REPO/ops/idol/power-cap.sh"
    # Preserve access to the board even if the M10 is unusable.
    if (( M10 )); then
      DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove \
        nvidia-headless-no-dkms-580 nvidia-utils-580 "linux-modules-nvidia-580-$kernel" nvidia-modprobe
      modprobe nvidia_uvm || stop 'Check Secure Boot and NVIDIA 580, reboot and resume the installer'
      DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove nvidia-cuda-toolkit g++-12
    fi
    modprobe dmi_sysfs || :
    python3 -I "$hw" check --profile epyc --cores 48 --ram-gib 384 --nvme 1 --mi50 3 --m10 "$M10"
    python3 -I "$hw" detect | jq -e --argjson m "$M10" \
      '([.gpus[]|select(.kind=="mi50" and .power_cap_w>0 and .power_cap_w<=72)]|length)==3 and ([.gpus[]|select(.kind=="m10")]|length)==$m' >/dev/null ||
      stop 'Check GPU counts and all three MI50 power limits before applying load.'
    as_owner bash "$REPO/ops/video/h3/rocm.sh"
    # The planner reads the teacher unit even before its binary is ready.
    bash "$REPO/ops/install/kern.sh" build
    mag_job_lock
  fi
  if [[ ! -e /etc/mag-stack/hardware.json ]]; then
    mag_render "$REPO/ops/models/models.json" > "$manifest"
    python3 -I "$hw" plan --models "$manifest" --backend cpu --write >/dev/null
  fi
  if (( EPYC && ! INTERIM )); then
    jq -e '.kern | length == 2' /etc/mag-stack/hardware.json >/dev/null || stop 'Expected two MI50 reserved for Kern'
  fi
  # Idol can start before the model installer on the first deploy.
  install -D -m 0755 "$hw" /usr/local/lib/mag-models/mag_hw.py
  install -D -m 0755 "$REPO/ops/idol/power-cap.sh" /usr/local/lib/mag-idol/power-cap.sh
  unset MAG_BUILD_CPUS  # Reload placement after writing the first hardware plan.
  source "$REPO/ops/host.sh"
  CPUS=$MAG_BUILD_CPUS
}

p_gpu() {
  (( EPYC )) || return 0
  if (( INTERIM )); then note 'skipped (no cards yet): gpu'; return 0; fi
  rm -f "$DONE/gpu.sha256"
  fresh_memory
  [[ -e $DONE/hardware ]] || stop 'Complete hardware setup first'
  python3 -I "$REPO/ops/hardware/mag_hw.py" boot
  local backend count devices env_lines log
  local -a settings
  for backend in hip cuda; do
    if [[ $backend == hip ]]; then count=3; else count=$M10; fi
    (( count > 0 )) || continue
    if [[ ${1:-} != existing ]]; then as_owner bash "$REPO/ops/hardware/build-gpu-runtime.sh" "$backend"; fi
    local hw=$REPO/ops/hardware/mag_hw.py
    devices=$(python3 -I "$hw" detect | jq -er --arg b "$backend" \
      '[.gpus[]|select(.ready and .kind==(if $b=="hip" then "mi50" else "m10" end))|.pci]|join(",")')
    env_lines=$(python3 -I "$hw" resolve --backend "$backend" --devices "$devices")
    mapfile -t settings <<< "$env_lines"
    log="$DONE/probe-$backend.jsonl"
    as_owner env "${settings[@]}" "$(mag_render "$REPO/ops/models/models.json" | jq -r '.runtime | .dir+"/"+.rev')/$backend/bin/gpu-probe" 0 | tee "$log"
    python3 -I "$REPO/ops/hardware/probe-proof.py" "$devices" "$log"
    jq -se --argjson n "$count" 'length==$n and all(.[];.ok==true)' "$log" >/dev/null
  done
  fresh_evidence > "$DONE/gpu.sha256.next"
  mv -T "$DONE/gpu.sha256.next" "$DONE/gpu.sha256"
}

verify_installed_teacher() {
  # Require the adapter that actually honours the jobs directory lease.
  bash "$REPO/ops/install/verify-teacher.sh"
  systemctl is-active --quiet mag-lehrer.service || stop 'Teacher not running'
}

recheck_hardware() {
  local version
  version=$(git -C "$REPO" rev-parse HEAD)
  [[ $(cat "$DONE/binding") == "epyc:$M10:$version:v2" && -e $DONE/kern && -e $DONE/hardware ]] ||
    stop 'Require the installed revision and chip profile'
  mag_job_lock
  rm -f "$DONE/check" "$DONE/gpu" "$DONE/gpu.sha256"
  fresh_memory
  if grep -lqE '"state": *"(running|queued)"' /var/lib/mag-idol/jobs/*/status.json 2>/dev/null; then
    stop 'Idol busy'
  fi
  verify_installed_teacher
  p_gpu existing
  touch "$DONE/gpu"
  p_validate
  touch "$DONE/check"
  echo 'Hardware and live services verified'
}

p_peripherals() {
  (( EPYC )) || return 0
  local part
  for part in gateway phone video vision; do
    rm -f "$DONE/peripheral-$part"
    if (( INTERIM )); then
      # The phone needs its profile and the reviewed grants, vision a card.
      case $part in
        phone|video)
          [[ -s /etc/mag-stack/s23.env && -f /etc/mag-stack/s23-acl-reviewed ]] ||
            { note "skipped (S23 profile and ACL review missing): $part"; continue; } ;;
        vision) note 'skipped (no cards yet): vision'; continue ;;
      esac
    fi
    bash "$REPO/ops/host/install.sh" "$part"
    touch "$DONE/peripheral-$part"
  done
}

p_kern() {
  (( EPYC )) || return 0
  if (( INTERIM )); then
    # Slice, watchdogs, hook and the pinned unit; the teacher stays held.
    bash "$REPO/ops/install/kern.sh" prepare
    return 0
  fi
  [[ -f /etc/mag-stack/teacher-acl-reviewed ]] || stop 'Review teacher ACLs first (docs/REBUILD.md)'
  fresh_verify
  bash "$REPO/ops/install/live.sh" epyc
  bash "$REPO/ops/install/kern.sh" start
  python3 -I "$REPO/ops/install/teacher-serve.py"
}
p_network() {
  (( EPYC )) || return 0
  bash "$REPO/ops/network/install.sh"
}

p_validate() {
  bash "$REPO/ops/health.sh"
  if (( EPYC )); then fresh_verify; fi
  local u vm deadline=$((SECONDS+7200))
  for u in mag-120 mag-audit-gateway mag-audit-webproxy mag-modeld mag-stt mag-browser-webrtc gitea nginx tailscaled mag-hw; do
    systemctl is-active --quiet "$u.service" || stop "$u is not running"
  done
  jq -e '.ok' /run/mag-hw/status.json >/dev/null || stop 'Hardware plan mismatch'
  local bots=/var/lib/magbot/room/bots.json
  jq -e 'length>0 and all(.[];.vm|test("^agent[0-9]+$"))' "$bots" >/dev/null || stop 'Incomplete VM allocation'
  for vm in $(jq -r '.[].vm' "$bots"); do
    virsh dominfo "magbot-$vm" >/dev/null || stop "Missing VM: $vm"
  done
  if (( EPYC )); then
    for u in mag-bambu mag-bambu-dhcp mag-idol mag-lehrer; do systemctl is-active --quiet "$u.service" || stop "$u inactive"; done
    bash "$REPO/ops/host/install.sh" check
    bash "$REPO/ops/network/install.sh" check
    bash "$REPO/ops/install/kern.sh" check
    python3 -I "$REPO/ops/install/teacher-serve.py" --check
  fi
  until jq -e '.bots.lena | .state=="ready" and .restart_pending==false and .slots==4' /run/mag-models/status.json >/dev/null 2>&1; do
    if jq -e '.bots.lena.state|IN("failed","corrupt","stopped","paused")' /run/mag-models/status.json >/dev/null 2>&1; then
      stop 'Model unavailable. Inspect mag-modeld. An intentional stop is preserved.'
    fi
    (( SECONDS < deadline )) || stop 'Model is still unavailable. Check download and resume.'
    sleep 10
  done
  bash "$REPO/ops/install/live.sh" "${profile:?}"
  local port
  port=$(jq -er '.bots.lena.port' /run/mag-models/status.json)
  curl --noproxy '*' -fsS --max-time 10 "http://127.0.0.1:$port/slots" | jq -e 'length==4' >/dev/null
}

# What has to run before the cards are in. Not the acceptance of p_validate.
p_validate_interim() {
  bash "$REPO/ops/health.sh"
  local u vm deadline=$((SECONDS+7200))
  for u in mag-120 mag-audit-gateway mag-audit-webproxy mag-modeld mag-stt mag-browser-webrtc gitea nginx tailscaled mag-hw \
           mag-bambu mag-bambu-dhcp; do
    systemctl is-active --quiet "$u.service" || stop "$u is not running"
  done
  for u in mag-hw-wacht mag-absturz-bericht mag-oom-schutz mag-rtnl-wacht mag-stack-check mag-bot-saves mag-backup-daily; do
    systemctl is-active --quiet "$u.timer" || stop "$u.timer is not running"
  done
  jq -e '.ok' /run/mag-hw/status.json >/dev/null || stop 'Hardware plan mismatch'
  local bots=/var/lib/magbot/room/bots.json
  jq -e 'length>0 and all(.[];.vm|test("^agent[0-9]+$"))' "$bots" >/dev/null || stop 'Incomplete VM allocation'
  for vm in $(jq -r '.[].vm' "$bots"); do
    [[ $(virsh domstate "magbot-$vm") == running ]] || stop "VM not running: $vm"
  done
  bash "$REPO/ops/network/install.sh" check
  bash "$REPO/ops/host/firewall.sh" check
  curl --noproxy '*' -fsS --max-time 10 -o /dev/null http://127.0.0.1:4844/api/health
  [[ ! -e /etc/mag-stack/teacher-install-hold ]] || ! systemctl is-active --quiet mag-lehrer.service || stop 'Teacher runs although held'
  until jq -e '.bots.lena | .state=="ready" and .restart_pending==false and .slots==4' /run/mag-models/status.json >/dev/null 2>&1; do
    if jq -e '.bots.lena.state|IN("failed","corrupt","stopped","paused")' /run/mag-models/status.json >/dev/null 2>&1; then
      stop 'Model unavailable. Inspect mag-modeld. An intentional stop is preserved.'
    fi
    (( SECONDS < deadline )) || stop 'Model is still unavailable. Check download and resume.'
    sleep 10
  done
  local room="https://$MAG_TS_NAME:$MAG_TS_ROOM_PORT" dns="DNS and certificates for $MAG_DOMAIN, "
  if [[ -s /etc/mag-nginx/tls/cert.pem && -L /etc/nginx/sites-enabled/mag-room.conf ]]; then room="https://$MAG_DOMAIN" dns=; fi
  cat <<EOF

MAG runs without its cards. $room from a device of the tailnet.
Still to come (docs/REBUILD.md, Zwischenstand): the cards with the memory
test, ${dns}the reviewed tailnet grants, the phone.
Then: sudo ./install.sh --epyc
EOF
}
