#!/usr/bin/env bash
# Install the model layer (run as root, from deploy.sh or by hand):
#   mag-modeld            supervisor: download watch, verify, start
#   mag-model@<bot>       the CPU-only llama.cpp server
#   mag-model-fetch@<bot> resumable download
# One model: ops/models/models.json declares the one bot there is (Nemotron 3.5 Lightning,
# internal id lena).
# Never waits for a model, never restarts a running one and never deletes a
# model file.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'run as root' >&2; exit 1; }
SOURCE="$(cd -- "$(dirname -- "$0")/../.." && pwd)"
if [[ ${1:-} != --units-installed ]]; then
  bash "$SOURCE/ops/models/install-units.sh"
fi
BIN="${MAG_MODELD_BIN:-$SOURCE/build/mag-modeld}"
[[ -x $BIN ]] || BIN=/opt/mag-stack/current/bin/mag-modeld
[[ -x $BIN ]] || { echo 'mag-modeld binary missing (build first)' >&2; exit 1; }
LIB=/usr/local/lib/mag-models
# shellcheck source=../host.sh
source "$SOURCE/ops/host.sh"
STATE=$(jq -r '.state_dir' "$SOURCE/ops/models/models.json")
[[ $STATE == /var/lib/* ]] || { echo 'models.json: state_dir must be under /var/lib' >&2; exit 1; }
jq -e '.bots | length > 0' "$SOURCE/ops/models/models.json" >/dev/null
# The repository's manifest for this host: its owner's paths, and where the
# hardware plan puts the server (cores, memory, cards, context). Without a plan
# (the reference host) it is the repository's, byte for byte.
manifest() {
  if [[ ! -e ${MAG_HARDWARE_PLAN:-/etc/mag-stack/hardware.json} ]]; then mag_render "$SOURCE/ops/models/models.json"; return; fi
  local spec
  spec=$(mag_render "$SOURCE/ops/models/models.json" | jq -c '.bots.lena' | python3 -I "$SOURCE/ops/hardware/mag_hw.py" overlay) || return 1
  mag_render "$SOURCE/ops/models/models.json" | jq --argjson spec "$spec" '.bots.lena = $spec'
}

# --- files ---------------------------------------------------------------
install -d -m 0755 "$LIB"
exec 9>"$LIB/.install.lock"
flock 9
install -d -m 0755 "$STATE"
install -d -m 0755 -o "$MAG_OWNER" -g "$MAG_OWNER" "$STATE/slots"
# The room (magbot) drops control verbs here; it cannot list or read others.
if getent group magbot >/dev/null; then
  install -d -m 0730 -o root -g magbot "$STATE/control"
else
  install -d -m 0700 "$STATE/control"
fi
pending="$LIB/.supervisor-restart"
install_if_changed() {
  local src=$1 dest=$2 mode=$3
  if cmp -s "$src" "$dest"; then return; fi
  install -m "$mode" "$src" "$dest.next"
  touch "$pending"
  mv -f "$dest.next" "$dest"
}
for f in run.sh fetch.sh; do
  install_if_changed "$SOURCE/ops/models/$f" "$LIB/$f" 0755
done
# Paths and the unit's user follow this host's owner (ops/host.env).
# A software deploy must not silently change local model selection: the
# manifest is written on a new host or on explicit operator request only.
replace=${MAG_REPLACE_MODEL_CONFIG:-0}
if [[ $replace == placement ]]; then
  # Only change the hardware fields. Keep the installed weights, drafter and paths.
  spec=$(jq -ce '.bots.lena' "$LIB/models.json" | python3 -I "$SOURCE/ops/hardware/mag_hw.py" overlay)
  jq --argjson spec "$spec" '.bots.lena = $spec' "$LIB/models.json" > "$LIB/models.json.merge"
  install_if_changed "$LIB/models.json.merge" "$LIB/models.json" 0644
  rm -f "$LIB/models.json.merge"
elif [[ $replace != 0 && $replace != 1 ]]; then
  # Merge only the selected bot into the installed manifest.
  candidate="$LIB/models.json.merge"
  if ! manifest |
    jq -e --arg bot "$replace" --slurpfile installed "$LIB/models.json" '
      .bots[$bot] as $spec | $installed[0] |
      if $spec != null and (.bots | has($bot)) then .bots[$bot] = $spec
      else error("unknown model: " + $bot) end
    ' > "$candidate"; then
    rm -f "$candidate"
    exit 1
  fi
  install_if_changed "$candidate" "$LIB/models.json" 0644
  rm -f "$candidate"
elif [[ ! -f "$LIB/models.json" || $replace == 1 ]]; then
  manifest > "$LIB/models.json.next"
  chmod 0644 "$LIB/models.json.next"
  if ! cmp -s "$LIB/models.json.next" "$LIB/models.json"; then
    touch "$pending"
    mv -f "$LIB/models.json.next" "$LIB/models.json"
  fi
  rm -f "$LIB/models.json.next"
fi
# One model: an installed manifest keeps the spec of the declared bot and
# nothing else (no second bot, no catalog of alternatives).
mag_render "$SOURCE/ops/models/models.json" |
  jq --slurpfile installed "$LIB/models.json" '(.bots | keys) as $declared | $installed[0] |
    .bots |= with_entries(select(.key as $id | $declared | index($id))) | del(.catalog) |
    select(. != $installed[0])' > "$LIB/models.json.only"
if [[ -s $LIB/models.json.only ]]; then
  jq -e '.bots | length > 0' "$LIB/models.json.only" >/dev/null
  install_if_changed "$LIB/models.json.only" "$LIB/models.json" 0644
fi
rm -f "$LIB/models.json.only"
install_if_changed "$BIN" "$LIB/mag-modeld" 0755
# The launcher asks it for the cards of a server that is placed on some.
cmp -s "$SOURCE/ops/hardware/mag_hw.py" "$LIB/mag_hw.py" || install -m 0755 "$SOURCE/ops/hardware/mag_hw.py" "$LIB/mag_hw.py"
systemctl enable mag-modeld.service >/dev/null
# Only the supervisor needs to reread changed launch inputs. Model instances
# remain under its management with the same process and slot.
if [[ -e $pending ]]; then
  systemctl restart mag-modeld.service
  rm -f "$pending"
else
  systemctl start mag-modeld.service
fi
if [[ $replace == 0 || $replace == 1 ]]; then
  systemctl start --no-block mag-model-cpu-build.service
fi
echo "Model layer installed: mag-modeld supervises $(jq -r '[.bots | to_entries[] | "\(.key) (:\(.value.port), \(.value.label))"] | join(", ")' "$LIB/models.json")"
