#!/usr/bin/env bash
# Explicit end-to-end MAG candidate qualification. Run from a reviewed checkout
# as the MAG owner. No kernel/BIOS/ROCm or power-cap change. Never runs at deploy.
set -Eeuo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
source "$ROOT/ops/host.sh"
[[ $(id -un) == "$MAG_OWNER" ]] || { echo "Run as MAG owner, not root" >&2; exit 78; }
[[ $# -le 1 ]] || { echo "Usage: bash $0 [LONG_CODING_PROMPT.txt]" >&2; exit 64; }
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
ORIGINAL_STATE=$("$MODELD" status | jq -er '.bots.qwen.state')
git -C "$ROOT" rev-parse HEAD > "$REPORT/source-commit"
# Source and topology first: do not download 238 GB on a failed build or
# unsuitable native peer topology.
bash "$ROOT/ops/models/build-maya-gfx906.sh"
ROCM=$(<"$RUNTIME/rocm-path")
mapfile -t BDFS < <(env -u HIP_VISIBLE_DEVICES -u ROCR_VISIBLE_DEVICES -u CUDA_VISIBLE_DEVICES -u HSA_OVERRIDE_GFX_VERSION LD_LIBRARY_PATH="$ROCM/lib" "$RUNTIME/hip-inventory" | awk '$3 ~ /^gfx906(:|$)/ { print tolower($2) }' | sort -u)
[[ ${#BDFS[@]} == 3 ]] || { echo "Need exactly three visible gfx906 devices"; exit 78; }
python3 "$ROOT/ops/models/mi50-topology.py" --require-ready "${BDFS[@]}" | tee "$REPORT/topology.txt"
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
assert c["maya"]["devices"] == bdfs and c["maya"]["runtime"] == runtime and c["maya"]["python"] == python
assert c["hardware_profiles"] == m.profiles(bdfs), "Candidate profile schema changed"
m.validate_manifest(c["maya"])
PY
# Normal deployment preserves model selections. The explicit local cutover
# is the only step that changes the GPU bot's model. Never merge from here.
sudo -n bash "$ROOT/ops/deploy.sh"
# If cutover or qualification fails after stopping Qwen, restore its saved
# model config; only resume a bot that was not intentionally switched off.
cutover=0
rollback() {
  local rc=$?
  trap - EXIT INT TERM
  if (( rc != 0 && cutover )); then
    echo "Qualification failed; restoring original Qwen configuration."
    if sudo -n test -f "$LIB/maya-original-qwen.json"; then
      if ! sudo -n bash "$CONFIGURE" restore; then
        echo "ROLLBACK FAILED: original configuration backup retained; Qwen needs operator recovery."
        exit 79
      fi
    fi
    if [[ $ORIGINAL_STATE != stopped ]]; then sudo -n "$MODELD" ctl qwen start || true; fi
  fi
  echo "Evidence: $REPORT"
  exit "$rc"
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cutover=1
sudo -n bash "$CONFIGURE" enable "$CANDIDATE"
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
sudo -n "$MODELD" ctl qwen hw:g7-i-256-m
for ((i=0;i<30;i++)); do
  if "$MODELD" status | jq -e '.bots.qwen | .state=="stopped" and .hardware_profile=="g7-i-256-m"' >/dev/null; then break; fi
  sleep 1
done
"$MODELD" status | jq -e '.bots.qwen | .state=="stopped" and .hardware_profile=="g7-i-256-m"' >/dev/null
sudo -n "$MODELD" ctl qwen start
wait_ready g7-i-256-m
if [[ -z $PROMPT ]]; then
  PROMPT="$REPORT/coding-prompt.txt"
  python3 "$ROOT/ops/models/make-maya-coding-prompt.py" --repo "$ROOT" --port "$PORT" --out "$PROMPT"
fi
# Run a real coding prompt, not synthetic token padding. A 128K
# occupied context is not a 128K configured window. Store only timing/usage.
python3 "$ROOT/ops/models/bench-maya-glm53.py" --port "$PORT" --prompt "$PROMPT" \
  --min-prompt-tokens 131072 --max-new 256 --repeat 2 --min-decode-tps 25 | tee "$REPORT/long-context.jsonl"
# Exercise a real hardware change and verify the new process/profile.
sudo -n "$MODELD" ctl qwen hw:g7-i-256-n
wait_ready g7-i-256-n
python3 "$ROOT/ops/models/bench-maya-glm53.py" --port "$PORT" --prompt "$PROMPT" \
  --min-prompt-tokens 131072 --max-new 256 --repeat 2 | tee "$REPORT/long-context-no-mtp.jsonl"
# Return to the original candidate choice. This is not a quality or parity
# certification: the owner still reviews numerical and coding acceptance.
sudo -n "$MODELD" ctl qwen hw:g7-i-128-m
wait_ready g7-i-128-m
# Candidate is deliberately restored even on successful qualification.
# Activation for normal use remains a separate explicit choice.
sudo -n bash "$CONFIGURE" restore
cutover=0
if [[ $ORIGINAL_STATE != stopped ]]; then sudo -n "$MODELD" ctl qwen start; fi
echo "Host smoke/long-context runs passed the 25 t/s MTP threshold. Review numerical correctness, coding quality and remaining acceptance checks; original model configuration restored."
