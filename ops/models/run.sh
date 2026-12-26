#!/usr/bin/env bash
# Launcher of one CPU-only llama.cpp model server (mag-model@<bot>.service).
# Everything comes from models.json; mag-modeld starts this unit only after
# it verified the GGUF (size against Hugging Face, SHA256 once) and wrote the
# <bot>.model.ok stamp. No GPU: the pinned runtime is built without a GPU
# backend and the MI50 belongs to MAG Idol alone.
set -euo pipefail
bot=${1:?usage: run.sh <bot>}
CONF=${MAG_MODELS_CONF:-/usr/local/lib/mag-models/models.json}
[[ $bot =~ ^[a-z][a-z0-9]{1,15}$ ]] || { echo "model $bot: invalid bot name" >&2; exit 78; }
spec=$(jq -ce --arg b "$bot" '.bots[$b] // empty' "$CONF") || { echo "model $bot: not in $CONF" >&2; exit 78; }
q() { jq -r "$1" <<<"$spec"; }
STATE=$(jq -r '.state_dir' "$CONF")
REV=$(jq -r '.runtime.rev' "$CONF")
BIN="$(jq -r '.runtime.dir' "$CONF")/$REV/bin/llama-server"
[[ $REV =~ ^[a-f0-9]{40}$ && -x $BIN ]] || { echo "model $bot: runtime $REV missing (ops/models/build-runtime.sh)" >&2; exit 78; }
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

SLOTS="$STATE/slots/$bot"
mkdir -p "$SLOTS"
# What this process was started with; mag-modeld compares it to the installed
# spec ("restart pending") and reports whether the drafter and the vision
# projector are in use.
printf '%s draft=%s mmproj=%s\n' "$("$(dirname "$CONF")/mag-modeld" --config "$CONF" spec-hash "$bot")" "${#draft_args[@]}" "${#vision_args[@]}" > "$SLOTS/.spec" 2>/dev/null || :

# Physical cores of one socket only; the hyperthread siblings 28-55 stay free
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
exec numactl --physcpubind="$cpus" --membind="$node" "$BIN" \
  --model "$model" --alias "$bot" --host 127.0.0.1 --port "$port" \
  --ctx-size "$ctx" --parallel "$slots" --kv-unified --threads "$threads" --threads-batch "$threads" --numa numactl \
  --load-mode mlock --lazy-mode off --device none --n-gpu-layers 0 \
  --jinja --reasoning-format auto \
  --cache-ram 0 \
  --batch-size 512 --ubatch-size 512 \
  "${extra[@]}" "${draft_args[@]}" "${vision_args[@]}" \
  --slots --slot-save-path "$SLOTS" --no-ui
