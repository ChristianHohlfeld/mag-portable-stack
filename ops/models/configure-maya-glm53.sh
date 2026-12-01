#!/usr/bin/env bash
# Explicit owner-authorized local cutover; never called by deploy. Modeld owns stop/start.
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root, explicitly" >&2; exit 78; }
LIB=/usr/local/lib/mag-models
CONF="$LIB/models.json"
MODELD="$LIB/mag-modeld"
BACKUP="$LIB/maya-original-qwen.json"
mode=${1:-}
[[ ( $mode == enable && $# == 2 ) || ( $mode == restore && $# == 1 ) ]] || {
  echo "Usage: sudo bash $0 enable CANDIDATE.json | restore" >&2; exit 78;
}
exec 9>"$LIB/.install.lock"
flock -n 9 || { echo "Model installation busy" >&2; exit 78; }
JOURNAL="$LIB/maya-qualification.json"
[[ -f $JOURNAL && ! -L $JOURNAL ]] && jq -e --arg boot "$(</proc/sys/kernel/random/boot_id)" '.kind == "qualification" and .boot_id == $boot' "$JOURNAL" >/dev/null || {
  echo "Temporary cutover requires a live recovery journal; use the registered backend switch for permanent selection." >&2; exit 78;
}
STATE=$(jq -er '.state_dir | select(startswith("/var/lib/"))' "$CONF")
[[ -x $MODELD && -r $LIB/maya-glm53.py && -r $LIB/mi50-topology.py ]] || exit 78
tmp=$(mktemp "$LIB/.maya-config.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
if [[ $mode == enable ]]; then
  [[ ! -e $BACKUP ]] || { echo "Original Qwen backup already exists; restore first" >&2; exit 78; }
  jq -e --slurpfile candidate "$2" '
    .bots.qwen as $old | $candidate[0] as $new |
    if $old.gpu != "mi50" or ($old.gpu_runtime_variant // "") == "maya-glm53" then error("Unexpected current Qwen configuration")
    elif ($new.gpu_runtime_variant != "maya-glm53" or $new.gpu != "mi50" or
          ($new.hardware_profiles | type) != "object" or
          ($new.hardware_profiles[$new.default_hardware_profile] | type) != "object" or
          (($new.maya.numa_nodes | length) != ($new.maya.devices | length)) or
          (($new.maya.devices | length) < 1 or ($new.maya.devices | length) > 4) or
          $new.model.local != true or
          ($new.model.sha256 | test("^[a-f0-9]{64}$") | not))
      then error("Invalid Maya candidate")
    else .bots.qwen = ($new + {port: $old.port, room_name: $old.room_name, cpus: $old.cpus, threads: $old.threads}) end
  ' "$CONF" > "$tmp"
else
  [[ -f $BACKUP && ! -L $BACKUP ]] || { echo "No original Qwen backup" >&2; exit 78; }
  jq -e --slurpfile original "$BACKUP" '.bots.qwen = $original[0]' "$CONF" > "$tmp"
fi
# The owner explicitly requested this cutover. Stop only Qwen, via modeld.
"$MODELD" ctl qwen stop
for ((i=0;i<320;i++)); do
  active=$(systemctl show mag-model@qwen.service -p ActiveState --value)
  if [[ -e $STATE/qwen.stopped && ( $active == inactive || $active == failed ) ]]; then break; fi
  sleep 1
done
[[ -e $STATE/qwen.stopped && ( $active == inactive || $active == failed ) ]] || {
  echo "Model stop not confirmed; config unchanged" >&2; exit 78;
}
if [[ $mode == enable ]]; then
  jq -e '.bots.qwen' "$CONF" > "$BACKUP.next"
  chmod 0600 "$BACKUP.next"
  mv -f "$BACKUP.next" "$BACKUP"
  # Prior experimental profile IDs encode a different physical inventory.
  # Archive, never reinterpret one as a new GPU subset on explicit cutover.
  if [[ -e $STATE/qwen.hardware || -L $STATE/qwen.hardware ]]; then
    mv -T -- "$STATE/qwen.hardware" "$STATE/qwen.hardware.previous.$(date +%s%N)"
  fi
fi
# Keep the entire old configuration until the supervisor has accepted the new one.
prev=$(mktemp "$LIB/.maya-previous.XXXXXXXX")
cp "$CONF" "$prev"
chmod 0644 "$tmp"
mv -f "$tmp" "$CONF"
accepted() {
  local since=$1
  for ((j=0;j<20;j++)); do
    if "$MODELD" status | jq -e --arg mode "$mode" --argjson since "$since" '
      .updated >= $since and (.bots.qwen != null) and
      (if $mode == "enable" then .bots.qwen.backend == "maya-glm53" and
       (.bots.qwen.hardware_profile | type == "string" and length > 0)
       else (.bots.qwen.backend // "") != "maya-glm53" end)
    ' >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  return 1
}
since=$(date +%s)
if ! systemctl restart mag-modeld.service || ! accepted "$since"; then
  mv -f "$prev" "$CONF"
  systemctl restart mag-modeld.service || true
  if [[ $mode == enable ]]; then
    mv "$BACKUP" "$BACKUP.rejected.$(date +%s)"
  fi
  echo "Supervisor did not accept the configuration; old config restored; Qwen remains stopped" >&2
  exit 78
fi
rm -f -- "$prev"
if [[ $mode == restore ]]; then
  # Preserve the old config backup as evidence, never touch model files.
  mv "$BACKUP" "$BACKUP.restored.$(date +%s)"
fi
echo "Qwen remains stopped. Start it from the MAG frontend after reviewing the selected profile."
