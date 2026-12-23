#!/usr/bin/env bash
# Install the model layer (run as root, from deploy.sh or by hand):
#   mag-modeld            supervisor: download watch, verify, start
#   mag-model@<bot>       Dedicated llama.cpp server per bot
#   mag-model-fetch@<bot> resumable download
# One model: ops/models/models.json declares the bots there are (today one,
# Gemma 4, internal id lena). A bot the repository no longer declares is
# retired here: taken out of the installed manifest, its server stopped. Its
# weights stay on the disk.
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
for f in run.sh fetch.sh build-draft.sh; do
  install_if_changed "$SOURCE/ops/models/$f" "$LIB/$f" 0755
done
# Paths and the unit's user follow this host's owner (ops/host.env).
# A software deploy must not silently change local model selection: the
# manifest is written on a new host or on explicit operator request only.
replace=${MAG_REPLACE_MODEL_CONFIG:-0}
if [[ $replace != 0 && $replace != 1 ]]; then
  # Merge only the selected bot into the installed manifest.
  candidate="$LIB/models.json.merge"
  if ! mag_render "$SOURCE/ops/models/models.json" |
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
  mag_render "$SOURCE/ops/models/models.json" > "$LIB/models.json.next"
  chmod 0644 "$LIB/models.json.next"
  if ! cmp -s "$LIB/models.json.next" "$LIB/models.json"; then
    touch "$pending"
    mv -f "$LIB/models.json.next" "$LIB/models.json"
  fi
  rm -f "$LIB/models.json.next"
fi
# One model: the installed manifest keeps the spec of every bot the repository
# declares (above) and loses every other bot and the catalog of alternatives.
# The supervisor is restarted without them below; then their servers end.
mapfile -t retired < <(mag_render "$SOURCE/ops/models/models.json" |
  jq -r --slurpfile installed "$LIB/models.json" '
    (.bots | keys) as $declared | $installed[0].bots | keys[] | select(. as $id | $declared | index($id) | not)')
for bot in "${retired[@]}"; do
  [[ $bot =~ ^[a-z][a-z0-9]{1,15}$ ]] || { echo "models.json: unexpected bot id $bot" >&2; exit 1; }
done
mag_render "$SOURCE/ops/models/models.json" |
  jq --slurpfile installed "$LIB/models.json" '
    (.bots | keys) as $declared | $installed[0] |
    .bots |= with_entries(select(.key as $id | $declared | index($id))) | del(.catalog) |
    select(. != $installed[0])
  ' > "$LIB/models.json.next"
if [[ -s $LIB/models.json.next ]]; then
  jq -e '.bots | length > 0' "$LIB/models.json.next" >/dev/null
  cp -p "$LIB/models.json" "$LIB/models.json.before-one-model.$(date -u +%Y%m%dT%H%M%SZ)"
  chmod 0644 "$LIB/models.json.next"
  touch "$pending"
  mv -f "$LIB/models.json.next" "$LIB/models.json"
else
  rm -f "$LIB/models.json.next"
fi
install_if_changed "$BIN" "$LIB/mag-modeld" 0755
systemctl enable mag-modeld.service >/dev/null
# Only the supervisor needs to reread changed launch inputs. Model instances
# remain under its management with the same process and slot.
if [[ -e $pending ]]; then
  systemctl restart mag-modeld.service
  rm -f "$pending"
else
  systemctl start mag-modeld.service
fi
# The supervisor no longer knows a retired bot, so nothing starts its server
# again: end it (a locked 20 GB mapping takes a while to release) and take its
# drop-in and its control verbs away. Its slot directory and weights stay.
UNITS=${MAG_MODEL_UNITS:-/etc/systemd/system}
retired_dir="$LIB/retired"
aside() { # path: moved to $LIB/retired, never deleted (an earlier copy there stays too)
  [[ -e $1 || -L $1 ]] || return 0
  install -d -m 0755 "$retired_dir"
  local target
  target="$retired_dir/$(basename "$1")"
  [[ ! -e $target && ! -L $target ]] || target+=".$(date -u +%Y%m%dT%H%M%SZ).$$"
  mv -f "$1" "$target"
}
for bot in "${retired[@]}"; do
  systemctl stop "mag-model@$bot.service" "mag-model-fetch@$bot.service" 2>/dev/null || :
  systemctl reset-failed "mag-model@$bot.service" 2>/dev/null || :
  rm -f "$STATE/control/$bot" "$STATE/control/$bot.background"
  # Its verification stamps and flags (<bot>.model.ok, <bot>.stopped, ...).
  for f in "$STATE/$bot".*; do aside "$f"; done
  echo "Retired model server: $bot (weights and slot kept)"
done
# What earlier model layouts installed and no declared bot uses: drop-ins of
# bots that are gone, the MI50 launcher of the Qwen bot, the GLM/Maya switch
# with its units and journals. Moved aside once nothing runs from them.
reload=0
for dropin in "$UNITS"/mag-model@*.service.d; do
  [[ -d $dropin ]] || continue
  bot=${dropin##*/mag-model@}; bot=${bot%.service.d}
  jq -e --arg bot "$bot" '.bots | has($bot)' "$LIB/models.json" >/dev/null && continue
  systemctl is-active --quiet "mag-model@$bot.service" && continue
  aside "$dropin"; reload=1
done
if ! jq -e '[.bots[] | select(.gpu == "mi50")] | length > 0' "$LIB/models.json" >/dev/null; then
  for unit in mag-maya-recovery.service mag-maya-orphan-recovery.service mag-maya-switch@.service; do
    [[ -e $UNITS/$unit ]] || continue
    systemctl disable --now "$unit" >/dev/null 2>&1 || :
    aside "$UNITS/$unit"; reload=1
  done
  for f in run-mi50.sh gpu-guard.py mi50-mtp.py mi50-topology.py maya-glm53.py maya-recovery.py \
           maya-registered.json maya-qualification.json; do
    aside "$LIB/$f"
  done
fi
(( ! reload )) || systemctl daemon-reload
if [[ $replace == 0 || $replace == 1 ]]; then
  systemctl start --no-block mag-model-cpu-build.service
fi
echo "Model layer installed: mag-modeld supervises $(jq -r '[.bots | to_entries[] | "\(.key) (:\(.value.port), \(.value.label))"] | join(", ")' "$LIB/models.json")"
