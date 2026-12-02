#!/usr/bin/env bash
# Explicit end-to-end MAG candidate qualification. Run from a reviewed checkout
# as the MAG owner. No kernel/BIOS/ROCm or power-cap change. Never runs at deploy.
set -Eeuo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
source "$ROOT/ops/host.sh"
[[ $(id -un) == "$MAG_OWNER" ]] || { echo "Run as MAG owner, not root" >&2; exit 78; }
CONTEXT=auto
GPUS=auto
QUANT=iq2
NUMA=auto
TRANSFER=native
HARDWARE_ONLY=0
PREPARE_ONLY=0
DEPLOY_REVIEWED=0
TUNE_CPU=0
PROMPT=""
usage() {
  echo "Usage: bash $0 [--gpus=auto|1|2|3|4] [--quant=iq2|xs] [--numa=auto|local|interleave] [--transfer=native|staged] [--context=auto|8|32|128|256] [--hardware-only|--prepare-only] [--deploy-reviewed] [--tune-cpu] [LONG_CODING_PROMPT.txt]" >&2
  exit 64
}
while (( $# )); do
  case "$1" in
    --gpus=auto|--gpus=1|--gpus=2|--gpus=3|--gpus=4) GPUS=${1#*=} ;;
    --quant=iq2|--quant=xs) QUANT=${1#*=} ;;
    --numa=auto|--numa=local|--numa=interleave) NUMA=${1#*=} ;;
    --context=auto|--context=8|--context=32|--context=128|--context=256) CONTEXT=${1#*=} ;;
    --transfer=native|--transfer=staged) TRANSFER=${1#*=} ;;
    --hardware-only) HARDWARE_ONLY=1 ;;
    --prepare-only) PREPARE_ONLY=1 ;;
    --deploy-reviewed) DEPLOY_REVIEWED=1 ;;
    --tune-cpu) TUNE_CPU=1 ;;
    --*) usage ;;
    *) [[ -z $PROMPT && -r $1 && -f $1 ]] || usage; PROMPT=$(realpath "$1") ;;
  esac
  shift
done
if (( HARDWARE_ONLY && (DEPLOY_REVIEWED || PREPARE_ONLY) )); then usage; fi
REV=38f1b77fdf4230abe6cffd8d6ea2a4b59ec01dda
RUNTIME="$(mag_render "$ROOT/ops/models/models.json" | jq -er '.runtime.dir')/$REV/maya-gfx906"
MODEL="$MAG_OWNER_HOME/models/glm53-full-$QUANT"
REPORT="$MAG_OWNER_HOME/.local/state/mag-maya-qualification/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$REPORT"
chmod 0700 "$REPORT"
CANDIDATE="$REPORT/mag-candidate.json"
exec > >(tee "$REPORT/qualification.log") 2>&1
exec 8>"$MAG_OWNER_HOME/.local/state/mag-maya-qualification/.lock"
flock -n 8 || { echo "Qualification already running"; exit 78; }
LIB=/usr/local/lib/mag-models
MODELD="$LIB/mag-modeld"
CONFIGURE="$ROOT/ops/models/configure-maya-glm53.sh"
RECOVERY="$LIB/maya-recovery.py"
JOURNAL="$LIB/maya-qualification.json"
SOURCE_COMMIT=$(git -C "$ROOT" rev-parse HEAD)
git -C "$ROOT" diff --quiet HEAD -- || { echo "Qualification requires an unchanged tracked checkout" >&2; exit 78; }
printf '%s\n' "$SOURCE_COMMIT" > "$REPORT/source-commit"
# Source and topology first: do not download 238 GB on a failed build or
# unsuitable native peer topology.
bash "$ROOT/ops/models/build-maya-gfx906.sh"
python3 "$ROOT/ops/models/maya-glm53.py" discover --runtime "$RUNTIME" --gpus "$GPUS" --transfer "$TRANSFER" > "$REPORT/inventory.json"
jq -e '.gpu_count >= 1 and .gpu_count <= 4 and (.devices|length) == .gpu_count' "$REPORT/inventory.json" >/dev/null
mapfile -t BDFS < <(jq -r '.devices[]' "$REPORT/inventory.json")
COUNT=${#BDFS[@]}
echo "Selected fixed GPU count: $COUNT"
cat "$REPORT/inventory.json"
TOPO_ARGS=()
if [[ $TRANSFER == staged ]]; then TOPO_ARGS+=(--staged); fi
python3 "$ROOT/ops/models/mi50-topology.py" --require-ready "${TOPO_ARGS[@]}" "${BDFS[@]}" | tee "$REPORT/topology.txt"
if [[ $NUMA == local ]]; then
  jq -e '(.numa_nodes | unique | length) == 1' "$REPORT/inventory.json" >/dev/null || {
    echo "Local NUMA policy requires one GPU island; no fallback" >&2; exit 78;
  }
fi
# Build the selected upstream parity executables without relinking the ready engine.
if (( ! PREPARE_ONLY )); then bash "$ROOT/ops/models/build-maya-gfx906.sh" --parity; fi
if (( HARDWARE_ONLY )); then
  echo "Hardware-only qualification: no downloads, deploy, model switch or service stop."
  python3 "$ROOT/ops/models/maya-glm53.py" parity --runtime "$RUNTIME" --transfer "$TRANSFER" --bdfs "${BDFS[@]}" | tee "$REPORT/gfx906-parity.log"
  echo "Selected kernel/peer checks passed; no inference throughput claim. Evidence: $REPORT"
  exit 0
fi
if [[ $CONTEXT == auto ]]; then
  case "$COUNT" in 1) CONTEXT=8 ;; 2) CONTEXT=32 ;; *) CONTEXT=128 ;; esac
fi
case "$CONTEXT" in
  8) WINDOW=32 ;;
  32) WINDOW=128 ;;
  128) WINDOW=256 ;;
  256) WINDOW=512 ;;
esac
if (( (COUNT == 1 && WINDOW > 32) || (COUNT < 3 && WINDOW == 512) )); then
  echo "Requested occupied context exceeds the configured profile envelope for $COUNT GPU(s)" >&2; exit 78
fi
MIN_PROMPT=$((CONTEXT * 1024))
# Refuse insufficient RAM before downloading weights or changing services.
python3 "$ROOT/ops/models/maya-glm53.py" capacity --quant "$QUANT" --ctx "$((WINDOW * 1024))" --transfer "$TRANSFER" --bdfs "${BDFS[@]}" | tee "$REPORT/capacity.txt"
PORT=$(jq -er '.bots.qwen.port' "$LIB/models.json")
CPU_MASK=$(jq -er '.bots.qwen.cpus' "$LIB/models.json")
sudo -n true
if sudo -n test -e "$JOURNAL"; then
  echo "Unfinished Maya qualification; recover before continuing." >&2; exit 78
fi
# Default: never deploy the entire MAG stack from a benchmark command.
installed_reviewed() {
  [[ -r /opt/mag-stack/current/SOURCE_COMMIT && $(</opt/mag-stack/current/SOURCE_COMMIT) == "$SOURCE_COMMIT" ]] &&
    cmp -s "$ROOT/ops/models/maya-recovery.py" "$RECOVERY" &&
    cmp -s "$ROOT/ops/models/maya-glm53.py" "$LIB/maya-glm53.py" &&
    cmp -s "$ROOT/ops/models/mi50-topology.py" "$LIB/mi50-topology.py"
}
if (( ! DEPLOY_REVIEWED )) && ! installed_reviewed; then
  echo "Reviewed model integration not installed. Use normal reviewed deployment separately, or explicitly pass --deploy-reviewed in a maintenance window." >&2; exit 78
fi
jq -e '.bots.qwen.gpu == "mi50" and (.bots.qwen.gpu_runtime_variant // "") != "maya-glm53"' "$LIB/models.json" >/dev/null
[[ ! -e $LIB/maya-original-qwen.json ]] || { echo "Restore prior candidate first"; exit 78; }
# Use the pinned upstream installer dependency list, restricted to the
# isolated Python venv; do not invoke its auto-setup or install its ROCm.
if [[ ! -x $RUNTIME/venv/bin/python ]]; then
  python3 -m venv "$RUNTIME/venv"
fi
PY="$RUNTIME/venv/bin/python"
"$PY" -m pip install --disable-pip-version-check numpy jinja2 regex pyyaml tqdm requests pillow psutil 'jsonschema>=4.18,<5'
"$PY" -m pip freeze > "$REPORT/python-packages.txt"
"$PY" -m pip check
python3 "$ROOT/ops/models/maya-glm53.py" download --quant "$QUANT" --model-dir "$MODEL"
python3 "$ROOT/ops/models/maya-glm53.py" prepare --quant "$QUANT" --runtime "$RUNTIME" --model-dir "$MODEL" \
    --python "$PY" --transfer "$TRANSFER" --bdfs "${BDFS[@]}" --cpus "$CPU_MASK" --output "$CANDIDATE"
# Re-check the reusable candidate and its physical inventory before cutover.
python3 - "$ROOT" "$CANDIDATE" "$RUNTIME" "$PY" "${BDFS[@]}" <<'PY'
import importlib.util, json, pathlib, sys
root, candidate, runtime, python, *bdfs = sys.argv[1:]
spec = importlib.util.spec_from_file_location("maya", pathlib.Path(root)/"ops/models/maya-glm53.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
c = json.loads(pathlib.Path(candidate).read_text())
m.require(c["maya"]["devices"] == bdfs and c["maya"]["runtime"] == runtime and c["maya"]["python"] == python,
          "Candidate device or runtime identity changed")
nodes = m.check_devices(bdfs, c["maya"]["transfer"])
m.require(c["maya"]["numa_nodes"] == list(nodes), "Candidate NUMA topology changed")
m.require(c["hardware_profiles"] == m.profiles(bdfs, nodes), "Candidate profile schema changed")
m.validate_manifest(c["maya"])
PY
# Recheck the reviewed source immediately before deployment; provisioning may
# have taken hours. Capture the user's current model state at cutover, not at
# the beginning of a large download.
[[ $(git -C "$ROOT" rev-parse HEAD) == "$SOURCE_COMMIT" ]] &&
  git -C "$ROOT" diff --quiet HEAD -- || { echo "Checkout changed during preparation" >&2; exit 78; }
if (( DEPLOY_REVIEWED )); then
  echo "Explicit --deploy-reviewed: running normal MAG release deployment before qualification."
  sudo -n bash "$ROOT/ops/deploy.sh"
fi
installed_reviewed || { echo "Reviewed integration not installed" >&2; exit 78; }
jq -e '.bots.qwen | .gpu == "mi50" and (.gpu_runtime_variant // "") != "maya-glm53"' "$LIB/models.json" >/dev/null
[[ ! -e $LIB/maya-original-qwen.json ]] || { echo "Restore prior candidate first" >&2; exit 78; }
if (( PREPARE_ONLY )); then
  POLICY=i
  if [[ $NUMA == local ]]; then POLICY=l; fi
  PROFILE="g$(((1 << COUNT)-1))-$POLICY-$WINDOW-n"
  sudo -n /usr/bin/python3 -I "$RECOVERY" register --candidate "$CANDIDATE" --profile "$PROFILE"
  echo "Maya prepared. Select GLM-5.3 Full in the frontend. No benchmark or model restart performed."
  exit 0
fi
ORIGINAL_STATE=""
jq -e '.bots.qwen' "$LIB/models.json" > "$REPORT/original-qwen.json"
cutover=0
restore_original() {
  if sudo -n test -f "$LIB/maya-original-qwen.json"; then
    sudo -n bash "$CONFIGURE" restore || return 79
  fi
  jq -e --slurpfile original "$REPORT/original-qwen.json" '.bots.qwen == $original[0]' "$LIB/models.json" >/dev/null || return 79
  # Restore the original selection before attempting to resume its process.
  if [[ $ORIGINAL_STATE != stopped ]]; then
    sudo -n "$MODELD" ctl qwen start || return 79
    for ((j=0;j<30;j++)); do
      if "$MODELD" status | jq -e '.bots.qwen | (.backend // "") != "maya-glm53" and .state != "stopped" and .state != "failed" and .state != "corrupt"' >/dev/null; then
        sudo -n /usr/bin/python3 -I "$RECOVERY" finish || return 79
        cutover=0
        return 0
      fi
      sleep 1
    done
    echo "Original configuration restored, but original bot resume not confirmed" >&2
    return 79
  fi
  "$MODELD" status | jq -e '.bots.qwen | (.backend // "") != "maya-glm53" and .state == "stopped"' >/dev/null || return 79
  sudo -n /usr/bin/python3 -I "$RECOVERY" finish || return 79
  cutover=0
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
ORIGINAL_STATE=$(sudo -n /usr/bin/python3 -I "$RECOVERY" begin --owner-pid "$" --expected "$REPORT/original-qwen.json")
cutover=1
sudo -n bash "$CONFIGURE" enable "$CANDIDATE"
# Qwen is now confirmed stopped by the supervisor. No tests run outside the
# shared GPU lock; pending Idol demand aborts and restores the original bot.
python3 "$ROOT/ops/models/maya-glm53.py" parity --runtime "$RUNTIME" --transfer "$TRANSFER" --bdfs "${BDFS[@]}" | tee "$REPORT/gfx906-parity.log"
PLAN_ARGS=()
if (( TUNE_CPU )); then PLAN_ARGS+=(--tune-cpu); fi
python3 "$ROOT/ops/models/maya-glm53.py" plan --config "$LIB/models.json" --ctx "$((WINDOW * 1024))" --numa "$NUMA" "${PLAN_ARGS[@]}" > "$REPORT/plan.json"
jq -e '.profiles | type == "array" and length > 0' "$REPORT/plan.json" >/dev/null
mapfile -t PROFILES < <(jq -r '.profiles[]' "$REPORT/plan.json")
echo "Fixed-count qualification plan:"
cat "$REPORT/plan.json"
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
# Select exactly the planned physical GPU count; each profile is activated
# through the ordinary supervisor. A stopped bot must remain stopped on Apply.
PROFILE_FIRST=${PROFILES[0]}
sudo -n "$MODELD" ctl qwen "hw:$PROFILE_FIRST"
for ((i=0;i<30;i++)); do
  if "$MODELD" status | jq -e --arg p "$PROFILE_FIRST" '.bots.qwen | .state=="stopped" and .hardware_profile==$p' >/dev/null; then break; fi
  sleep 1
done
"$MODELD" status | jq -e --arg p "$PROFILE_FIRST" '.bots.qwen | .state=="stopped" and .hardware_profile==$p' >/dev/null
sudo -n "$MODELD" ctl qwen start
wait_ready "$PROFILE_FIRST"
if [[ -z $PROMPT ]]; then
  PROMPT="$REPORT/coding-prompt.txt"
  sudo -n /usr/bin/env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$ROOT" /usr/bin/python3 -I "$ROOT/ops/models/make-maya-coding-prompt.py" --repo "$ROOT" --port "$PORT" --out "$PROMPT" --minimum "$MIN_PROMPT"
fi
measure_profile() {
  sudo -n /usr/bin/python3 -I "$ROOT/ops/models/bench-maya-glm53.py" --port "$PORT" --prompt "$PROMPT" \
    --min-prompt-tokens "$MIN_PROMPT" --max-new 512 --min-completion-tokens 256 \
    --temperature 0.3 --top-p 0.9 --repeat 2 | jq -c --arg profile "$1" '. + {profile: $profile}' | tee "$REPORT/$1.jsonl"
}
: > "$REPORT/measurements.jsonl"
for profile in "${PROFILES[@]}"; do
  if [[ $profile != "$PROFILE_FIRST" ]]; then
    sudo -n "$MODELD" ctl qwen "hw:$profile"
    wait_ready "$profile"
  fi
  measure_profile "$profile"
  cat "$REPORT/$profile.jsonl" >> "$REPORT/measurements.jsonl"
done
# Every planned profile must complete both repetitions. Choose by the
# slower run; tie-break toward no MTP, then local NUMA. No automatic promotion.
jq -en --argjson target 25 --argjson minimum "$MIN_PROMPT" \
  --arg candidate_sha256 "$(sha256sum "$CANDIDATE" | cut -d" " -f1)" --arg source_commit "$SOURCE_COMMIT" \
  --slurpfile plan "$REPORT/plan.json" --slurpfile runs "$REPORT/measurements.jsonl" '
  ($plan[0].profiles | sort) as $expected |
  ($runs | group_by(.profile) | map(
    if length != 2 or (all(.[]; .passed and .actual_prompt_tokens >= $minimum and .completion_tokens >= 256)|not)
    then error("Missing or invalid repetition") else
    {profile: .[0].profile, minimum_decode_tps: (map(.decode_tps)|min),
     mean_decode_tps: (map(.decode_tps)|add/length), runs: .} end)) as $profiles |
  if ($profiles | map(.profile) | sort) != $expected then error("Incomplete profile comparison") else
    ($profiles | sort_by([.minimum_decode_tps, (.profile | test("-n($|-c)")), (.profile | test("-l-"))]) | last) as $winner |
    {target_tps: $target, minimum_prompt_tokens: $minimum, winner: $winner.profile,
     candidate_sha256: $candidate_sha256, source_commit: $source_commit,
     devices: $plan[0].devices, numa_nodes: $plan[0].numa_nodes, transfer: $plan[0].transfer,
     rejected_profiles: $plan[0].rejected, minimum_decode_tps: $winner.minimum_decode_tps,
     met_target: ($winner.minimum_decode_tps >= $target), profiles: $profiles}
  end' | tee "$REPORT/comparison.json"
# Qualification always restores the original selection, even if the speed
# target is missed. Passing is not numerical parity or coding certification.
restore_original || { echo "Original model restoration/resume failed" >&2; exit 79; }
jq -e '.met_target == true' "$REPORT/comparison.json" >/dev/null || { echo "25 t/s target not met on any qualified profile; baseline evidence retained" >&2; exit 78; }
echo "Fixed-count profile measurements completed; at least one met 25 t/s on both repetitions. Original model configuration restored. Selected per-card kernel parity passed. Review full-model numerical parity, coding quality, cancellation and GPU handoff separately."
