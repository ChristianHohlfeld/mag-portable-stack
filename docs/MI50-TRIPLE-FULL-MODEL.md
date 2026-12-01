# MAG: fixed 1–4 MI50, NUMA-aware full-model candidate (draft)

## Scope and invariants

Target: Intel S2600CWR, dual Xeon E5-2680 v4 (AVX2), up to 512 GiB DDR4, one to four MI50 32 GiB. Prefer a single PCIe Gen3 NUMA island where possible; mixed islands use either verified native peer transfers or an explicitly selected and separately verified pinned-host transfer path. The GPU node is discovered, not assumed to be NUMA0. Host memory for a large model may span both sockets; GPU placement and CPU memory policy are separate decisions. Do not bind a >256 GiB hybrid allocation to one socket. Keep existing production models and runtime unchanged.

This draft implements the PCI topology and peer correctness gate plus an explicit opt-in Maya GLM-5.3 Full backend and hardware controls in the existing bot frontend. The normal single/dual MI50 llama.cpp paths and committed models.json remain unchanged. No deployment, runtime upgrade, model replacement or model download happens automatically. The candidate is not host-qualified.

## Hardware gate

With the selected one to four cards installed, record actual slot/BDF mapping, negotiated PCIe link width/speed, BARs, NUMA, IOMMU/ACS topology, temperatures, power and available host memory. No assumption of x16 or of hardware P2P from same NUMA alone.

```sh
lspci -Dnn | grep -Ei 'VGA|Display|3D controller'
numactl --hardware
# Substitute actual full PCI addresses, not HIP ordinals:
bash ops/models/check-mi50-p2p.sh inspect BDF_A BDF_B BDF_C
```

See [MI50-P2P-MAG.md](MI50-P2P-MAG.md) for BIOS/kernel evidence. A native test requires full framebuffer visibility, both relevant BARs below the exclusive 44-bit DMA limit and known NUMA placement for every selected GPU. Cross-NUMA native transfers must pass the same pairwise correctness tests; a single card needs no native peer BAR gate. Explicit host-staged mode does not require full peer BAR visibility but must still pass its own data checks. Inspect is read-only and reports NOT MET without treating it as proof of hardware failure. Do not force 48-bit DMA, change ACS globally, write firmware, or change ROCm/kernel from a deploy.

After releasing the GPU bot via its existing supervisor and ensuring Idol is idle, run as MAG owner in a maintenance window:

```sh
bash ops/models/check-mi50-p2p.sh test BDF_A BDF_B BDF_C
```

The test acquires the shared GPU lock once, checks Idol demand before each pair, and tests all selected pairs (zero, one, three or six), with reads and writes in both directions. Each pair is bounded in userspace; a hardware hang may still require host recovery. Native test failure is not proof that host-staged inference cannot run. A pairwise pass is not collective validation; multi-GPU inference/collective correctness must still be verified. No automatic native-P2P attestation is written.

## Full-model backend candidate

First candidate: Project Maya v1.1.86, source commit
`38f1b77fdf4230abe6cffd8d6ea2a4b59ec01dda`:
https://github.com/mw00/project-maya/releases/tag/v1.1.86

Primary model: GLM-5.3 Full UD-IQ2_M (238.6 GB upstream weight size). Maya-XS (170 GB) is a speed/quality comparison, not the default production choice. No Flash model as the target and no route-affinity Turbo that changes output. Both model packs, including all shards and any derived expert artifacts, require a pinned revision and complete hash manifest before launch. The model is text-only; explicitly reject unsupported vision requests rather than silently dropping them.

Sources:
- https://github.com/mw00/project-maya/blob/main/docs/GLM53.md
- https://github.com/mw00/project-maya/blob/main/docs/MI50_VALIDATION.md

The published MI50 source-build parity work used ROCm 7.2.0 and four MI50 on dual EPYC, with Flash models. The full-model long-context results were on NVIDIA V100S. Neither validates the 1–4 MI50 configurations on MAG's ROCm 6.3.4, and AMD KV streaming remains unqualified. Inkling 2 Small is a secondary candidate only after its gfx906 multi-GPU route is verified; the release's two-GPU Inkling improvement specifically describes NVIDIA.

## Build and explicit provisioning

Run from the reviewed checkout as the MAG owner. The build reuses the existing ROCm 6.3.4 installation; failure is a blocker, not permission to change ROCm, kernel, BIOS or Idol. The source and ggml revisions are pinned. The upstream Python HTTP adapter runs inside the existing model process group, not as a separate MAG web application.

```sh
bash ops/models/build-maya-gfx906.sh
# Set RUNTIME to the directory printed by the build.
# Provision a separate reviewed Python environment for Maya's pinned source.
# Use that environment's python executable as MAYA_PYTHON.
MODEL_DIR="$HOME/models/glm53-full-iq2"
python3 ops/models/maya-glm53.py download --model-dir "$MODEL_DIR"
python3 ops/models/maya-glm53.py prepare \
  --runtime "$RUNTIME" --model-dir "$MODEL_DIR" --python "$MAYA_PYTHON" \
  --bdfs BDF_A BDF_B BDF_C --cpus 28-55 \
  --output "$HOME/maya-glm53-candidate.json"
```

The explicit downloader uses six revision-pinned GGUF URLs and SHA256 checks, resumes partial downloads, and does not replace existing artifacts. Preparation verifies every shard, builds a separate derived pack, verifies the entire pack and writes an identity-bound manifest. The model revision is `346b3591c7f28d1a23716f97a065ecf12ec14771`. The current upstream Python dependencies must be provisioned separately after review; no automatic pip installs or dependency upgrades are included.

Do not directly enable a candidate by replacing installed configuration. The temporary cutover helper now requires the fsynced qualification journal. Use the full qualification command after the reviewed integration has been installed through the normal MAG release path.

## Persistent backend selector

After reviewing actual host results (including coding quality, tool/reasoning compatibility, numerical parity, GPU handoff and thermal behavior), explicitly register the report's measured winner as root:

```sh
REPORT="$HOME/.local/state/mag-maya-qualification/REPLACE_WITH_REVIEWED_REPORT"
sudo /usr/bin/python3 -I /usr/local/lib/mag-models/maya-recovery.py register \
  --candidate "$REPORT/mag-candidate.json" --comparison "$REPORT/comparison.json"
```

Registration binds the report to the candidate hash and installed release, rechecks RAM, GPU/NUMA identity and the manifest, and exposes only the measured fixed-count winner. It does not change the active model. A baseline below 25 t/s can be explicitly reviewed and registered but is not a performance acceptance. Register again after adding/removing GPUs or qualifying another fixed-count layout; the same verified model pack is reused.

The owner sees a Qwen / Maya GLM-5.3 Full switch in the existing bot detail panel. No registered candidate means Maya is unavailable. On selection, the root-owned fixed systemd switch service checks capacity and topology before stopping the GPU bot, saves the previous config and stop/start intent, stops only Qwen through modeld, writes the selected model config durably and waits for the selected backend's ready state (or confirmed stopped state). Failed switches roll back. Returning to Qwen restores the original config. Other bots, weights, Idol locks, ROCm and room data are not replaced. Pending and failed transactions are reported through modeld, not inferred from a button click. A successful explicit selection persists across reboot; an incomplete transaction is rolled back before modeld launches Qwen. Recovery uses a boot-ID-bound, fsynced journal and restores only Qwen config and flags; a failed recovery blocks only Qwen, not the other CPU bots. Ordinary deploys retain the selected backend; a pending transaction temporarily rejects a competing deploy. This is implemented with crash fixtures, not a claimed physical power-cut acceptance.

## Frontend controls

During qualification the owner can explicitly choose a physical subset of the configured one to four MI50s through the supervisor. For permanent frontend use registration exposes only the measured winning fixed-count profile. Changing RAM binding, context, CPU expert lanes or MTP cannot silently change the GPU set. Each profile carries the exact PCI BDFs and NUMA nodes; a changed slot/node mapping requires regenerating the candidate, not reinterpreting a stale profile ID. Context capacities: 8K, 32K, 128K, 256K and experimental 512K with three or four cards; one GPU is limited to 32K capacity. The same pinned weights/pack are reused after hardware expansion. One Apply requests one model restart, never starts a stopped bot, and leaves other bots untouched.

Prefer a single GPU NUMA island when selecting a fixed count. For local RAM binding, require a single island, available local RAM and CPUs within the existing MAG reservation; interleave retains the existing CPU mask. For mixed GPU NUMA nodes only interleave profiles are offered. At launch check available RAM, actual free GPU memory, fixed BDF/node mapping and every selected peer pair. The conservative capacity floor reserves 32 GiB host RAM, 8 GiB additional weight overhead, 6 GiB per GPU for workspace and the INT8 KV cache (64,352 bytes/token); it is a preflight, not a fit guarantee. No automatic SSD expert spill, smaller model or silent CPU inference fallback. Local binding also adjusts the upstream RAM-headroom budget so remote-node memory is not counted as usable local capacity. The actual engine must still prove fit. Single GPU uses no P2P; multi-GPU requests native P2P only after each pair passes. If cross-socket P2P fails, the selected native profile is rejected; no automatic fallback. To evaluate the same count with pinned-host staging, select `--transfer=staged` explicitly. The pinned upstream `src/core/glm_window.cu` uses portable host buffers and cross-device events when its `MAYA_GLM_P2P` opt-in is off. MAG also keeps the separate `MAYA_GLM_DUAL_PREFILL` peer optimization disabled. Each selected pair must pass the staged asynchronous D2H/event/H2D data-integrity test in both directions. These are candidate checks, not proof of end-to-end inference correctness. No route-skipping Turbo or unqualified HIP KV streaming.

Maya exposes its own API and in-process context, not llama.cpp snapshot files. The room does not claim persistent slot support; erase requires a real model restart. Existing auxiliary operations that need llama.cpp save/restore are not yet qualified for this text-only backend.

## Automated host qualification

Run as the MAG owner from a reviewed checkout. The hardware-only mode builds the pinned runtime and parity targets, discovers the selected devices, and checks all selected peer pairs plus eight kernel microchecks per card under the existing GPU lock. It does not download the model, deploy or stop services. If GPUs are busy it refuses the test; use the existing supervisor to release the GPU in a maintenance window.

```sh
# Today: one MI50, even with insufficient RAM for GLM Full.
bash ops/models/qualify-maya-glm53.sh --gpus=1 --hardware-only
# Later: fixed count, actual inference only if RAM/VRAM checks pass.
bash ops/models/qualify-maya-glm53.sh --gpus=2
bash ops/models/qualify-maya-glm53.sh --gpus=3 --context=128
bash ops/models/qualify-maya-glm53.sh --gpus=4 --context=256
# Same GPU count, explicit alternative when native peer transfers are unavailable:
bash ops/models/qualify-maya-glm53.sh --gpus=4 --numa=interleave --transfer=staged --hardware-only
bash ops/models/qualify-maya-glm53.sh --gpus=4 --numa=interleave --transfer=staged --context=128
# Explicitly restrict NUMA policy or extend the lane comparison:
bash ops/models/qualify-maya-glm53.sh --gpus=4 --numa=interleave --context=128 --tune-cpu
```

With no count specified, detect all visible gfx906 cards (one to four); explicit counts never silently decrease. Prefer the fewest NUMA islands. Automatic occupied contexts: 8K for one, 32K for two, 128K for three/four. Explicit 256K occupied context uses an experimental 512K window and needs three or four cards. The full qualification refuses insufficient available RAM before weight download or cutover. It provisions the dedicated venv (versions recorded), validates/reuses the model pack and generates a new hardware-specific candidate in the report directory. Only then does the explicit maintenance command temporarily stop/switch the GPU bot and test it. The reviewed source commit and installed integration must already match; no implicit full stack deployment. An explicit `--deploy-reviewed` is available only in a maintenance window. The original CPU masks and other services are preserved. No production model change persists after qualification.

The native and staged arms are separate explicit runs. Compare their reported device BDFs, source revision, exact prompts, actual occupied context and sampling before comparing rates. Each run records the chosen transfer policy. The fixed-count benchmark compares feasible local/interleave placements and requested MTP off/on with two repetitions each; optional CPU-lane tuning compares auto, 0, 8, 14 and 28 where feasible. Every planned profile must complete both runs. The slower repetition determines the winner, with ties preferring MTP off, then local. MAG goal sampling, actual occupied context, 512-token generation cap, at least 256 completion tokens, TTFT, cache and draft counters are recorded. The unchanged target is 25 t/s; below-target baseline results remain in the report. An unavailable local policy is reported rather than silently selected. MTP requested is not proof of actual drafting. Hardware-only evidence and the throughput winner are not production certification. The original Qwen configuration is restored after success/failure.

This explicit maintenance command is not part of automated deployment. Its journal is written before the first stop/config mutation; normal exit restores the original intent and removes the journal only after durable restoration. A power cut preserves the journal for recovery at boot. Its logs and package/commit/topology evidence are saved under the owner's `.local/state/mag-maya-qualification/`. A throughput pass alone does not establish coding quality, numerical parity, tool compatibility, or safe operation at other profiles. The script has not run on MAG yet. A throughput winner is evidence, not an automatic production profile change. Native tuned IQ2_S dispatch and HIP KV streaming remain unqualified; do not enable either blindly.

## Acceptance

Record exact commit, model hash/quant, ROCm, kernel, BDFs, memory policy, clocks, power, prompt/seed and context. Run fixed prompt/decode cases at 8K, 32K, 128K and 256K actually occupied tokens, not merely configured ctx; distinguish cold/warm prefill, TTFT, decode and accepted MTP tokens. For the large model target compare 25–30 t/s decode at 128K against actual measurements and coding test outcomes on identical repository tasks. No speed or quality guarantee. Require zero P2P data mismatches, successful cancellation/Idol preemption and restoration of the prior model before considering deployment.

For 128K occupied prompt tokens choose a 256K configured capacity; for 256K occupied choose the experimental 512K three- or four-GPU profile and verify fit. Use ops/models/bench-maya-glm53.py with an actual coding prompt file and minimum occupied-token gate. A passing fixture or native P2P test is not a full-model numerical parity test. Host build, GPU isolation, actual inference, tool-call/reasoning compatibility, restart/Idol handoff, power/thermal behavior, RAM residency, benchmark and rollback are required before promotion. No merge or deploy is performed by this draft.
