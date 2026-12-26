#!/usr/bin/env bash
# Launcher of the one llama.cpp model server (mag-model@<bot>.service).
# Everything comes from models.json; mag-modeld starts this unit only after
# it verified the GGUF (size against Hugging Face, SHA256 once) and wrote the
# <bot>.model.ok stamp. It runs on the CPU. Only a host whose hardware plan
# says so (ops/hardware: "placement" in the installed models.json, never in
# the repository's) runs it on the graphics cards named there by PCI address.
# Such a server starts on exactly these cards or not at all: there is no way
# from a missing card back to the CPU.
set -euo pipefail
bot=${1:?usage: run.sh <bot>}
CONF=${MAG_MODELS_CONF:-/usr/local/lib/mag-models/models.json}
[[ $bot =~ ^[a-z][a-z0-9]{1,15}$ ]] || { echo "model $bot: invalid bot name" >&2; exit 78; }
spec=$(jq -ce --arg b "$bot" '.bots[$b] // empty' "$CONF") || { echo "model $bot: not in $CONF" >&2; exit 78; }
q() { jq -r "$1" <<<"$spec"; }
STATE=$(jq -r '.state_dir' "$CONF")
SLOTS="$STATE/slots/$bot"
mkdir -p "$SLOTS"
# Why it did not start, in words for Chris: mag-modeld shows this line.
rm -f "$SLOTS/.reason"
refuse() {
  echo "model $bot: $1" >&2
  printf '%s\n' "$1" > "$SLOTS/.reason" 2>/dev/null || :
  exit 78
}
REV=$(jq -r '.runtime.rev' "$CONF")
backend=$(q '.placement.backend // "cpu"')
case $backend in
  cpu) BIN="$(jq -r '.runtime.dir' "$CONF")/$REV/bin/llama-server" ;;
  hip|cuda) BIN="$(jq -r '.runtime.dir' "$CONF")/$REV/$backend/bin/llama-server" ;;
  *) refuse "unbekanntes Backend $backend" ;;
esac
[[ $REV =~ ^[a-f0-9]{40}$ && -x $BIN ]] || refuse "Laufzeit $REV ($backend) fehlt"
node=$(q .numa); cpus=$(q .cpus); threads=$(q .threads); port=$(q .port); ctx=$(q .ctx); slots=$(q '.slots // 1')
model=$(q .model.path)

# stamp: "<size> <mtime> <sha256>" written by mag-modeld after verification.
verified() {
  local file=$1 stamp=$2 size mtime
  [[ -f $file && ! -L $file && -r $stamp ]] || return 1
  size=$(stat -c %s "$file"); mtime=$(stat -c %Y "$file")
  read -r s m _ < "$stamp" || return 1
  [[ $s == "$size" && $m == "$mtime" ]]
}
verified "$model" "$STATE/$bot.model.ok" || { echo "model $bot: GGUF not verified yet (mag-modeld)" >&2; exit 78; }

draft_args=()
draft=$(q '.draft.path // empty')
if [[ -n $draft && ! -e $STATE/$bot.draft.off ]] && verified "$draft" "$STATE/$bot.draft.ok"; then
  mapfile -t draft_args < <(q '.draft.args[]')
  draft_args+=(--spec-draft-model "$draft")
fi
# Optional vision projector (images in the chat). It runs on the CPU like the
# model: this runtime has no GPU backend and the MI50 is Idol's.
vision_args=()
mmproj=$(q '.mmproj.path // empty')
if [[ -n $mmproj && ! -e $STATE/$bot.mmproj.off ]] && verified "$mmproj" "$STATE/$bot.mmproj.ok"; then
  vision_args=(--mmproj "$mmproj" --no-mmproj-offload)
fi
mapfile -t extra < <(q '.args[]')

# Where the model computes. On cards: the runtime sees only the planned ones
# (by UUID, looked up from the PCI address at every start) and has to name
# every one of them, because an entry it does not know makes it drop the rest
# without a word. All layers go there, and nothing is made to fit (--fit off):
# a context that has no room fails instead of shrinking.
place=(--load-mode mlock --lazy-mode off --device none --n-gpu-layers 0)
if [[ $backend != cpu ]]; then
  devices=$(q '.placement.devices | join(",")')
  hw=$(python3 -I "$(dirname "$CONF")/mag_hw.py" resolve --backend "$backend" --devices "$devices" 2>"$SLOTS/.reason") || {
    why=$(tail -n 1 "$SLOTS/.reason")
    refuse "${why#mag_hw: }"
  }
  rm -f "$SLOTS/.reason"
  names=
  while IFS='=' read -r key value; do
    if [[ $key == MAG_DEVICES ]]; then names=$value; else export "$key=$value"; fi
  done <<<"$hw"
  unset HIP_VISIBLE_DEVICES
  seen=$("$BIN" --list-devices 2>/dev/null) || refuse "die Laufzeit $backend startet nicht"
  for name in ${names//,/ }; do
    grep -Eq "^[[:space:]]*$name:" <<<"$seen" || refuse "die Laufzeit sieht $name nicht (geplant: $devices)"
  done
  place=(--load-mode mmap --lazy-mode off --device "$names" --n-gpu-layers all --split-mode layer --fit off)
  if (( ${#draft_args[@]} )); then draft_args+=(--spec-draft-ngl all); fi
fi
# A bot's own share of the pool, when the plan names one: no slot may grow into
# what another is sure of.
share=()
per_slot=$(q '.ctx_per_slot // 0')
if (( per_slot > 0 )); then
  (( per_slot * slots <= ctx )) || refuse "Kontext: $slots Plätze zu $per_slot Token passen nicht in $ctx"
  share=(--kv-unified-per-slot "$per_slot")
fi
# Memory: one node is bound, several (one socket in NPS2/4) are interleaved.
memory=(--membind="$node")
[[ $node =~ ^[0-9]+$ ]] || memory=(--interleave="$node")
# What this process was started with; mag-modeld compares it to the installed
# spec ("restart pending") and reports whether the drafter and the vision
# projector are in use.
printf '%s draft=%s mmproj=%s\n' "$("$(dirname "$CONF")/mag-modeld" --config "$CONF" spec-hash "$bot")" "${#draft_args[@]}" "${#vision_args[@]}" > "$SLOTS/.spec" 2>/dev/null || :

# The reference host (two Xeons; another host's cores come from its plan):
# physical cores of one socket only; the hyperthread siblings 28-55 stay free
# for builds, VMs and Idol. Memory is bound to the same node before the
# weights are read (load-mode mlock: private, node-local, never swapped).
# The socket is the second one (node 1, cores 14-27): all four of its memory
# channels hold DIMMs, the first socket has two (A and B), and generation is
# bound by memory bandwidth (measured 2026-12-24: about 1.5 times as fast).
# One slot per bot (the spec's "slots"), no host prompt cache: a slot holds
# exactly that bot's prompt log. The slots share one pool (--kv-unified) that is
# large enough for all of them ("ctx" is the pool, a bot plans with its share);
# only the few attention layers need it, about 2 GB for the whole.
# The model is a hybrid (state-space layers beside attention): its state
# cannot be cut back token by token, so the server keeps context checkpoints
# (its default) and goes back to one when the log's tail changed. No
# --cache-reuse: shifting a kept tail is not possible with such a state, and
# the server then went on from a checkpoint of the old log. Batch 512 keeps
# Stop responsive during a long prompt evaluation.
exec numactl --physcpubind="$cpus" "${memory[@]}" "$BIN" \
  --model "$model" --alias "$bot" --host 127.0.0.1 --port "$port" \
  --ctx-size "$ctx" --parallel "$slots" --kv-unified "${share[@]}" --threads "$threads" --threads-batch "$threads" --numa numactl \
  "${place[@]}" \
  --jinja --reasoning-format auto \
  --cache-ram 0 \
  --batch-size 512 --ubatch-size 512 \
  "${extra[@]}" "${draft_args[@]}" "${vision_args[@]}" \
  --slots --slot-save-path "$SLOTS" --no-ui
