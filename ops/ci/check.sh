#!/usr/bin/env bash
# Minimal static gate for CI and before a deploy: shell syntax of everything a
# deploy runs, valid model config, and the two deploy contracts that must
# never regress (no model gating, no drain).
set -euo pipefail
cd "$(dirname "$0")/../.."
scripts=(ops/maintenance.sh ops/deploy.sh ops/rollback.sh ops/health.sh ops/build-targets.sh ops/prune-releases.sh
  ops/boot/ensure-boot.sh ops/models/*.sh ops/idol/*.sh ops/video/h3/*.sh ops/stt/*.sh ops/forma/*.sh ops/promptgraph/*.sh ops/private-access/deploy-nginx.sh
  ops/magbot-guest-run ops/magbot-agent-ctl ops/ci/check.sh
  install.sh ops/install/*.sh ops/network/*.sh ops/network/ugreen/*.sh ops/host/*.sh ops/host/phone/s23ctl/*.sh ops/backup/install.sh ops/idol/env/setup.sh ops/hardware/*.sh ops/bots/*.sh ops/release-files.sh ops/gitea-ci/bot-auth.sh ops/gitea-ci/admin-session.sh)
for f in "${scripts[@]}"; do bash -n "$f"; done
python3 -m py_compile ops/host/*.py ops/host/monitor/*.py ops/host/phone/*/*.py ops/network/*.py ops/install/*.py
python3 ops/install/tests/test_rebuild.py
python3 ops/install/tests/test_review.py
python3 ops/install/tests/outputs.py
python3 ops/install/tests/test_ugreen.py
# The normal deployment gate stays offline. A hosted PR runner also tests
# the exact external supervisor. The adapter verifies its digest before exec.
if [[ -n ${MAG_TEST_SUPERVISOR:-} ]]; then
  python3 ops/install/tests/test_teacher.py "$MAG_TEST_SUPERVISOR"
elif [[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]; then
  bash ops/install/tests/phone-firewall.sh
  if ! /usr/bin/python3 -I -c "import yaml"; then sudo apt-get install -y python3-yaml; fi
  bash ops/install/tests/driver.sh
  (python3 ops/hardware/tests/test_recovery.py && python3 ops/hardware/tests/test_interruptions.py) & recovery_pid=$!
  python3 ops/hardware/tests/test_review.py
  python3 ops/hardware/tests/test_followup.py
  wait "$recovery_pid"
  (
    rev=$(sed -n 's/^rev=//p' ops/install/kern.sh)
    [[ $rev =~ ^[0-9a-f]{40}$ ]]
    d=$(mktemp -d)
    trap 'rm -rf "$d"' EXIT
    curl -fsS --proto '=https' --max-time 30 --retry 3 -o "$d/lehrer_remote.py" \
      "https://raw.githubusercontent.com/ChristianHohlfeld/kernengine.de/$rev/kern/tools/lehrer_remote.py"
    python3 ops/install/tests/test_teacher.py "$d/lehrer_remote.py"
  )
fi
bash ops/ci/test-health.sh
python3 ops/gitea-ci/tests/test_cleanup.py
python3 -m py_compile ops/idol/worker.py ops/idol/runner.py ops/idol/mesh.py ops/idol/objects.py ops/idol/director.py ops/idol/h3gen.py ops/forma/bridge.py ops/hardware/*.py ops/hardware/tests/*.py
# forma runs as a program of its own (GPL), sandboxed, on loopback only, never on the models' cores.
grep -qx 'DynamicUser=yes' ops/forma/mag-forma.service
grep -qx 'ProtectHome=true' ops/forma/mag-forma.service
grep -qx 'IPAddressDeny=any' ops/forma/mag-forma.service
grep -qx 'AllowedCPUs=28-55' ops/forma/mag-forma.service
grep -Fq 'ThreadingHTTPServer(("127.0.0.1", PORT)' ops/forma/bridge.py
read -r _ forma_commit forma_sha _ < ops/forma/forma.lock
[[ $forma_commit =~ ^[0-9a-f]{40}$ && $forma_sha =~ ^[0-9a-f]{64}$ ]]
# Promptgraph for Grok: sandboxed, loopback only, never the models' cores; the
# files pinned by SHA256; public only behind its key, without access logs.
grep -qx 'DynamicUser=yes' ops/promptgraph/mag-promptgraph-mcp.service
grep -qx 'IPAddressDeny=any' ops/promptgraph/mag-promptgraph-mcp.service
grep -qx 'AllowedCPUs=28-55' ops/promptgraph/mag-promptgraph-mcp.service
grep -Fq -- 'cli.js mcp --http 18791' ops/promptgraph/mag-promptgraph-mcp.service
grep -Eq '^# commit [0-9a-f]{40}$' ops/promptgraph/promptgraph.lock
[[ $(grep -cE '^[0-9a-f]{64}  [a-z/]+\.js$' ops/promptgraph/promptgraph.lock) == 11 ]]
grep -Fq 'proxy_pass http://127.0.0.1:18791;' ops/gitea-ci/public.nginx.in
# A restart of the Idol worker must leave a running stage alone.
grep -qx 'KillMode=process' ops/idol/mag-idol.service
# One model for all bots: the repository declares exactly one CPU llama.cpp
# server with a pinned GGUF and no catalog of alternatives; each bot has a slot
# of its own on it. The installer, the audit gateway and the room follow it.
jq -e '(.bots | length) == 1 and (has("catalog") | not)' ops/models/models.json >/dev/null ||
  { echo 'models.json: one model server (no second one, no catalog)' >&2; exit 1; }
jq -e '.bots[] | .port and .cpus and .threads and (.numa == 0 or .numa == 1) and
       (.model | .path and (.url | startswith("https://")) and (.sha256 | test("^[0-9a-f]{64}$"))) and
       (has("gpu") or has("gpu_runtime_variant") or has("hardware_profiles") or has("maya") | not)' \
  ops/models/models.json >/dev/null || { echo 'models.json: the model is one CPU server with a pinned GGUF' >&2; exit 1; }
only=$(jq -r '.bots | keys[0]' ops/models/models.json); port=$(jq -r '.bots[].port' ops/models/models.json)
grep -qx "Environment=MAG_ROOM_MODEL_PORTS=$port:0" ops/audit/systemd/mag-audit-gateway.service
grep -qx "Environment=MAG_ROOM_MODEL_ID_0=$only" ops/audit/systemd/mag-audit-gateway.service
grep -qx "Environment=MAG_ROOM_MODEL_SLOTS=$(jq -r '.bots[].slots // 1' ops/models/models.json)" ops/audit/systemd/mag-audit-gateway.service
! grep -q 'MAG_ROOM_MODEL_ID_1' ops/audit/systemd/mag-audit-gateway.service
[[ -f ops/models/mag-model-$only.conf ]]
# No launcher, unit, script or supervisor path of a second or a GPU model.
if ls ops/models ops/models/tests | grep -Ei 'maya|glm|qwen|noah|mi50|gfx906|gpu|hip' ||
   grep -rIilE 'maya|glm|qwen|noah|gfx906|hardware_profile' ops/models mag-room/native/mag_modeld.cpp; then
  echo 'ops/models: something that does not belong to the one CPU model' >&2; exit 1
fi
# Device placement is fixed by the launcher: no GPU.
if jq -r '.bots[] | (.args + (.draft.args // []))[]' ops/models/models.json | grep -Eq '^(--device|-ngl|--n-gpu-layers|--gpu-layers)'; then
  echo 'models.json: the model runs on the CPU; no device flags' >&2; exit 1
fi
grep -Fq -- '--device none --n-gpu-layers 0' ops/models/run.sh
# Another place for it is a matter of the host (its hardware plan, ops/hardware),
# never of the repository; its four slots stay, and a card that is missing
# never means the CPU.
jq -e '[.bots[] | has("placement") or has("ctx_per_slot")] | any | not' ops/models/models.json >/dev/null &&
  jq -e '.bots.lena.slots == 4' ops/models/models.json >/dev/null ||
  { echo 'models.json: no placement, no per-slot share, four slots' >&2; exit 1; }
grep -Fq -- '--parallel "$slots" --kv-unified' ops/models/run.sh
grep -Fq -- '--n-gpu-layers all --split-mode layer --fit off' ops/models/run.sh
# The bots' sites stay inside the tailnet and are read-only.
grep -Fq 'deny all;' ops/bots/mag-bots.nginx.in
grep -Fq 'limit_except GET { deny all; }' ops/bots/mag-bots.nginx.in
! grep -Eq '^[[:space:]]*listen[[:space:]]+(0\.0\.0\.0|\[::\]|100\.)' ops/bots/mag-bots.nginx.in
# The vision projector stays on the CPU as well.
grep -Fq -- '--mmproj "$mmproj" --no-mmproj-offload' ops/models/run.sh
# A deploy never probes, starts, stops or waits for a model, and never drains.
if grep -nE '819[12]|mag-model@|drain_room|/api/state' ops/deploy.sh; then
  echo 'deploy.sh must not depend on model or room-busy state' >&2; exit 1
fi
# Package updates never restart the stack: the needrestart rule parses and
# names the models, the room and the Idol worker.
if command -v perl >/dev/null; then
  perl -e 'our %nrconf; do "./ops/boot/needrestart-mag.conf" or die "needrestart rule: $@$!";
           for my $unit ("mag-model\@lena.service", "mag-120.service", "mag-idol.service", "mag-stt.service") {
             grep { $unit =~ $_ } @{$nrconf{blacklist_rc}} or die "needrestart rule misses $unit\n" }'
fi
# The MI50 power cap may only ever be lowered, and the clock helper never
# opens that file (or any other clock file than the sclk mask).
grep -Fq 'if (( now > LIMIT )); then' ops/idol/power-cap.sh
if grep -nE 'power1_cap|pp_dpm_mclk|pp_od_clk' ops/idol/gpu-clock.sh ops/idol/worker.py; then
  echo 'clock throttle must not touch the power cap' >&2
  exit 1
fi
grep -Fq 'printf '"'"'auto\n'"'"' > "$level"' ops/idol/gpu-clock.sh
grep -Fq 'printf '"'"'0 1 2\n'"'"' > "$sclk"' ops/idol/gpu-clock.sh
# The page loads nothing from outside the release, and every script parses.
# The one exception is the reading-aloud worker: it runs in the client alone
# and fetches its runtime and voices from jsDelivr and Hugging Face, every
# file pinned by its SHA256.
if grep -rnE --exclude=tts-worker.js 'https?://[a-z0-9.-]+\.[a-z]{2,}' mag-room/web/index.html mag-room/web/app; then
  echo 'web: external URL in the page or its scripts' >&2; exit 1
fi
if grep -oE 'https?://[a-z0-9.-]+' mag-room/web/app/tts-worker.js | grep -vqxE 'https://(cdn\.jsdelivr\.net|huggingface\.co)'; then
  echo 'web: the reading-aloud worker fetches from somewhere else' >&2; exit 1
fi
if command -v node >/dev/null; then
  for f in mag-room/web/app/*.js mag-room/web/sw.js; do node --check "$f"; done
fi
# The VM panel stays on the realtime link: the browser picture over WebRTC/UDP
# and xterm.js on the PTY. Pictures over HTTPS and single commands are only
# its fallback; xterm.js stays the published 5.5.0, byte for byte.
for word in '/api/browser-live/offer' "createDataChannel('control'" 'terminal_input' 'new Terminal('; do
  grep -Fq -- "$word" mag-room/web/app/live.js || { echo "live.js: the realtime VM view is gone ($word)" >&2; exit 1; }
done
sha256sum --quiet -c <<'SUMS'
1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495  mag-room/web/static/xterm.js
ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6  mag-room/web/static/xterm.css
bdaefa370b1bfc42ee88d46fe6072400902a4d4b2d45cd93438dda9b23c97089  mag-room/web/static/xterm-addon-fit.js
SUMS
# CI names single tests of the room; each has to exist.
for name in $(grep -oE 'RoomContract\.test_\w+' .github/workflows/ci.yml | cut -d. -f2); do
  grep -q "def $name(" mag-room/tests/test_native.py || { echo "ci.yml names a test that is gone: $name" >&2; exit 1; }
done
echo 'static checks ok'
