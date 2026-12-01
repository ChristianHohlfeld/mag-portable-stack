#!/usr/bin/env bash
# Explicit end-to-end MAG candidate qualification. Run from a reviewed checkout
# as the MAG owner. No kernel/BIOS/ROCm or power-cap change. Never runs at deploy.
set -Eeuo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
source "$ROOT/ops/host.sh"
[[ $(id -un) == "$MAG_OWNER" ]] || { echo "Run as MAG owner, not root" >&2; exit 78; }
CONTEXT=128
case "${1:-}" in
  --context=128|--context=256) CONTEXT=${1#*=}; shift ;;
  --*) echo "Usage: bash $0 [--context=128|--context=256] [LONG_CODING_PROMPT.txt]" >&2; exit 64 ;;
esac
[[ $# -le 1 ]] || { echo "Usage: bash $0 [--context=128|--context=256] [LONG_CODING_PROMPT.txt]" >&2; exit 64; }
MIN_PROMPT=$((CONTEXT * 1024))
WINDOW=$((CONTEXT * 2))
PROFILE_ON="g7-i-$WINDOW-m"
PROFILE_OFF="g7-i-$WINDOW-n"
PROMPT=""
if [[ $# == 1 ]]; then
  [[ -r $1 && -f $1 ]] || exit 64
  PROMPT=$(realpath "$1")
fi
REV=38f1b77fdf4230abe6cffd8d6ea2a4b59ec01dda
RUNTIME="$(mag_render "$ROOT/ops/models/models.json" | jq -er '.runtime.dir')/$REV/maya-gfx906"
MODEL="$MAG_OWNER_HOME/models/glm53-full-iq2"
CANDIDATE="$MODEL/mag-candidate.json"
REPORT="$MAG_OWNER_HOME/.local/state/mag-maya-qualification/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$REPORT"
chmod 0700 "$REPORT"
exec > >(tee "$REPORT/qualification.log") 2>&1
exec 8>"$MAG_OWNER_HOME/.local/state/mag-maya-qualification/.lock"
flock -n 8 || { echo "Qualification already running"; exit 78; }
LIB=/usr/local/lib/mag-models
MODELD="$LIB/mag-modeld"
CONFIGURE="$ROOT/ops/models/configure-maya-glm53.sh"
PORT=$(jq -er '.bots.qwen.port' "$LIB/models.json")
# Do not test by stopping unrelated bots or jobs. Require the existing stack
# and explicitly verify that sudo is available BEFORE downloading weights.
sudo -n true
jq -e '.bots.qwen.gpu == "mi50" and (.bots.qwen.gpu_runtime_variant // "") != "maya-glm53"' "$LIB/models.json" >/dev/null
[[ ! -e $LIB/maya-original-qwen.json ]] || { echo "Restore prior candidate first"; exit 78; }
SOURCE_COMMIT=$(git -C "$ROOT" rev-parse HEAD)
git -C "$ROOT" diff --quiet HEAD -- || { echo "Qualification requires an unchanged tracked checkout" >&2; exit 78; }
printf '%s\n' "$SOURCE_COMMIT" > "$REPORT/source-commit"
# Source and topology first: do not download 238 GB on a failed build or
# unsuitable native peer topology.
bash "$ROOT/ops/models/build-maya-gfx906.sh"
ROCM=$(<"$RUNTIME/rocm-path")
mapfile -t BDFS < <(env -u HIP_VISIBLE_DEVICES -u ROCR_VISIBLE_DEVICES -u CUDA_VISIBLE_DEVICES -u HSA_OVERRIDE_GFX_VERSION LD_LIBRARY_PATH="$ROCM/lib" "$RUNTIME/hip-inventory" | awk '$3 ~ /^gfx906(:|$)/ { print tolower($2) }' | sort -u)
[[ ${#BDFS[@]} == 3 ]] || { echo "Need exactly three visible gfx906 devices"; exit 78; }
python3 "$ROOT/ops/models/mi50-topology.py" --require-ready "${BDFS[@]}" | tee "$REPORT/topology.txt"
# Build selected upstream parity executables without relinking the ready engine.
bash "$ROOT/ops/models/build-maya-gfx906.sh" --parity
# Use the pinned upstream installer dependency list, restricted to the
# isolated Python venv; do not invoke its auto-setup or install its ROCm.
if [[ ! -x $RUNTIME/venv/bin/python ]]; then
  python3 -m venv "$RUNTIME/venv"
fi
PY="$RUNTIME/venv/bin/python"
"$PY" -m pip install --disable-pip-version-check numpy jinja2 regex pyyaml tqdm requests pillow psutil 'jsonschema>=4.18,<5'
"$PY" -m pip freeze > "$REPORT/python-packages.txt"
"$PY" -m pip check
python3 "$ROOT/ops/models/maya-glm53.py" download --model-dir "$MODEL"
if [[ ! -f $CANDIDATE ]]; then
  python3 "$ROOT/ops/models/maya-glm53.py" prepare --runtime "$RUNTIME" --model-dir "$MODEL" \
    --python "$PY" --bdfs "${BDFS[@]}" --cpus 28-55 --output "$CANDIDATE"
fi
# Re-check the reusable candidate and its physical inventory before cutover.
python3 - "$ROOT" "$CANDIDATE" "$RUNTIME" "$PY" "${BDFS[@]}" <<'PY'
import importlib.util, json, pathlib, sys
root, candidate, runtime, python, *bdfs = sys.argv[1:]
spec = importlib.util.spec_from_file_location("maya", pathlib.Path(root)/"ops/models/maya-glm53.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
c = json.loads(pathlib.Path(candidate).read_text())
m.require(c["maya"]["devices"] == bdfs and c["maya"]["runtime"] == runtime and c["maya"]["python"] == python,
          "Candidate device or runtime identity changed")
m.require(c["hardware_profiles"] == m.profiles(bdfs), "Candidate profile schema changed")
m.validate_manifest(c["maya"])
PY
# Recheck the reviewed source immediately before deployment; provisioning may
# have taken hours. Capture the user's current model state at cutover, not at
# the beginning of a large download.
[[ $(git -C "$ROOT" rev-parse HEAD) == "$SOURCE_COMMIT" ]] &&
  git -C "$ROOT" diff --quiet HEAD -- || { echo "Checkout changed during preparation" >&2; exit 78; }
sudo -n bash "$ROOT/ops/deploy.sh"
jq -e '.bots.qwen | .gpu == "mi50" and (.gpu_runtime_variant // "") != "maya-glm53"' "$LIB/models.json" >/dev/null
[[ ! -e $LIB/maya-original-qwen.json ]] || { echo "Restore prior candidate first" >&2; exit 78; }
ORIGINAL_STATE=$("$MODELD" status | jq -er '.bots.qwen.state')
jq -e '.bots.qwen' "$LIB/models.json" > "$REPORT/original-qwen.json"
cutover=0
restore_original() {
  if sudo -n test -f "$LIB/maya-original-qwen.json"; then
    sudo -n bash "$CONFIGURE" restore || return 79
  fi
  jq -e --slurpfile original "$REPORT/original-qwen.json" '.bots.qwen == $original[0]' "$LIB/models.json" >/dev/null || return 79
  # Restore the original selection before attempting to resume its process.
  cutover=0
  if [[ $ORIGINAL_STATE != stopped ]]; then
    sudo -n "$MODELD" ctl qwen start || return 79
    for ((j=0;j<30;j++)); do
      if "$MODELD" status | jq -e '.bots.qwen | (.backend // "") != "maya-glm53" and .state != "stopped" and .state != "failed" and .state != "corrupt"' >/dev/null; then
        return 0
      fi
      sleep 1
    done
    echo "Original configuration restored, but original bot resume not confirmed" >&2
    return 79
  fi
  "$MODELD" status | jq -e '.bots.qwen | (.backend // "") != "maya-glm53" and .state == "stopped"' >/dev/null || return 79
}
rollback() {
  local rc=$?
  trap - EXIT INT TERM
  if (( cutover )); then
    echo "Restoring original Qwen configuration."
    if ! restore_original; then
      echo "ROLLBACK OR RESUME FAILED: inspect saved configuration and modeld; operator recovery required." >&2
      rc=79
    fi
  fi
  echo "Evidence: $REPORT"
  exit "$rc"
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cutover=1
sudo -n bash "$CONFIGURE" enable "$CANDIDATE"
# Qwen is now confirmed stopped by the supervisor. No tests run outside the
# shared GPU lock; pending Idol demand aborts and restores the original bot.
python3 "$ROOT/ops/models/maya-glm53.py" parity --runtime "$RUNTIME" --bdfs "${BDFS[@]}" | tee "$REPORT/gfx906-parity.log"
wait_ready() {
  local profile=$1 deadline=$((SECONDS+1800)) status
  while (( SECONDS < deadline )); do
    status=$("$MODELD" status)
    if jq -e --arg p "$profile" '.bots.qwen | .state=="ready" and .hardware_active==$p and .hardware_profile==$p' <<<"$status" >/dev/null; then
      printf '%s\n' "$status" > "$REPORT/status-$profile.json"
      return 0
    fi
    if jq -e '.bots.qwen.state | .=="failed" or .=="corrupt"' <<<"$status" >/dev/null; then
      jq '.bots.qwen | {state,detail,hardware_profile,hardware_active}' <<<"$status"
      return 78
    fi
    sleep 2
  done
  echo "Readiness not confirmed for $profile"
  return 78
}
# Exercise the exact supervisor control path used by the frontend. A stopped
# bot must stay stopped after applying a profile.
sudo -n "$MODELD" ctl qwen "hw:$PROFILE_ON"
for ((i=0;i<30;i++)); do
  if "$MODELD" status | jq -e --arg p "$PROFILE_ON" '.bots.qwen | .state=="stopped" and .hardware_profile==$p' >/dev/null; then break; fi
  sleep 1
done
"$MODELD" status | jq -e --arg p "$PROFILE_ON" '.bots.qwen | .state=="stopped" and .hardware_profile==$p' >/dev/null
sudo -n "$MODELD" ctl qwen start
wait_ready "$PROFILE_ON"
if [[ -z $PROMPT ]]; then
  PROMPT="$REPORT/coding-prompt.txt"
  python3 "$ROOT/ops/models/make-maya-coding-prompt.py" --repo "$ROOT" --port "$PORT" --out "$PROMPT" --minimum "$MIN_PROMPT"
fi
# Match MAG's default agentic coding sampling, not just greedy decode.
# Complete both profiles before applying the speed threshold. Store only
# timing/usage, including actual context occupancy and actual draft counters
# when the engine reports them. Repeated inputs expose warm-prefix behavior.
measure_profile() {
  python3 "$ROOT/ops/models/bench-maya-glm53.py" --port "$PORT" --prompt "$PROMPT" \
    --min-prompt-tokens "$MIN_PROMPT" --max-new 512 --min-completion-tokens 256 \
    --temperature 0.3 --top-p 0.9 --repeat 2 | tee "$REPORT/$1.jsonl"
}
measure_profile "$PROFILE_ON"
sudo -n "$MODELD" ctl qwen "hw:$PROFILE_OFF"
wait_ready "$PROFILE_OFF"
measure_profile "$PROFILE_OFF"
# Select by the slower repetition, not the best single number. Never assume
# requested MTP means drafting actually ran; the report preserves counters.
jq -en --arg on "$PROFILE_ON" --arg off "$PROFILE_OFF" --argjson target 25 \
  --argjson minimum "$MIN_PROMPT" --slurpfile a "$REPORT/$PROFILE_ON.jsonl" --slurpfile b "$REPORT/$PROFILE_OFF.jsonl" '
  def row($profile; $runs):
    if ($runs|length)!=2 or (all($runs[]; .passed and .actual_prompt_tokens >= $minimum and .completion_tokens >= 256)|not)
    then error("Missing or invalid repetition") else
    {profile: $profile, minimum_decode_tps: ($runs|map(.decode_tps)|min),
     mean_decode_tps: ($runs|map(.decode_tps)|add/length),
     runs: $runs} end;
  [row($on; $a), row($off; $b)] as $profiles |
  ($profiles | sort_by([.minimum_decode_tps, (.profile == $off)]) | last) as $winner |
  {target_tps: $target, minimum_prompt_tokens: $minimum, winner: $winner.profile,
   minimum_decode_tps: $winner.minimum_decode_tps, met_target: ($winner.minimum_decode_tps >= $target),
   profiles: $profiles}' | tee "$REPORT/comparison.json"
# Qualification always restores the original selection, even if the speed
# target is missed. Passing is not numerical parity or coding certification.
restore_original || { echo "Original model restoration/resume failed" >&2; exit 79; }
jq -e '.met_target == true' "$REPORT/comparison.json" >/dev/null || { echo "25 t/s target not met on either profile" >&2; exit 78; }
echo "Both profile measurements completed; at least one met 25 t/s on both repetitions. Original model configuration restored. Selected per-card kernel parity passed. Review full-model numerical parity, coding quality, cancellation and GPU handoff separately."
