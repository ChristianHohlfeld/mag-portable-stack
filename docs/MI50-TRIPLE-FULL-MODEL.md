# MAG: same-NUMA triple MI50 and full-model candidate (draft)

## Scope and invariants

Target: Intel S2600CWR, dual Xeon E5-2680 v4 (AVX2), 512 GiB DDR4, three MI50 32 GiB on one PCIe Gen3 NUMA node. The GPU node is discovered, not assumed to be NUMA0. Host memory for a large model may span both sockets; GPU placement and CPU memory policy are separate decisions. Do not bind a >256 GiB hybrid allocation to one socket. Keep existing production models and runtime unchanged.

This draft implements the PCI topology and peer correctness gate plus an explicit opt-in Maya GLM-5.3 Full backend and hardware controls in the existing bot frontend. The normal single/dual MI50 llama.cpp paths and committed models.json remain unchanged. No deployment, runtime upgrade, model replacement or model download happens automatically. The candidate is not host-qualified.

## Hardware gate

With all three cards installed, record actual slot/BDF mapping, negotiated PCIe link width/speed, BARs, NUMA, IOMMU/ACS topology, temperatures, power and available host memory. No assumption of x16 or of hardware P2P from same NUMA alone.

```sh
lspci -Dnn | grep -Ei 'VGA|Display|3D controller'
numactl --hardware
# Substitute actual full PCI addresses, not HIP ordinals:
bash ops/models/check-mi50-p2p.sh inspect BDF_A BDF_B BDF_C
```

See [MI50-P2P-MAG.md](MI50-P2P-MAG.md) for BIOS/kernel evidence. A native test requires full framebuffer visibility, both relevant BARs below the exclusive 44-bit DMA limit and all three GPUs on one known NUMA node. Inspect is read-only and reports NOT MET without treating it as proof of hardware failure. Do not force 48-bit DMA, change ACS globally, write firmware, or change ROCm/kernel from a deploy.

After releasing the GPU bot via its existing supervisor and ensuring Idol is idle, run as MAG owner in a maintenance window:

```sh
bash ops/models/check-mi50-p2p.sh test BDF_A BDF_B BDF_C
```

The test acquires the shared GPU lock once, checks Idol demand before each pair, and tests AB, AC and BC, with reads and writes in both directions. Each pair is bounded in userspace; a hardware hang may still require host recovery. Native test failure is not proof that host-staged inference cannot run. A pairwise pass is not collective validation; multi-GPU inference/collective correctness must still be verified. No automatic native-P2P attestation is written.

## Full-model backend candidate

First candidate: Project Maya v1.1.86, source commit
`38f1b77fdf4230abe6cffd8d6ea2a4b59ec01dda`:
https://github.com/mw00/project-maya/releases/tag/v1.1.86

Primary model: GLM-5.3 Full UD-IQ2_M (238.6 GB upstream weight size). Maya-XS (170 GB) is a speed/quality comparison, not the default production choice. No Flash model as the target and no route-affinity Turbo that changes output. Both model packs, including all shards and any derived expert artifacts, require a pinned revision and complete hash manifest before launch. The model is text-only; explicitly reject unsupported vision requests rather than silently dropping them.

Sources:
- https://github.com/mw00/project-maya/blob/main/docs/GLM53.md
- https://github.com/mw00/project-maya/blob/main/docs/MI50_VALIDATION.md

The published MI50 source-build parity work used ROCm 7.2.0 and four MI50 on dual EPYC, with Flash models. The full-model long-context results were on NVIDIA V100S. Neither validates three MI50 on MAG's ROCm 6.3.4, and AMD KV streaming remains unqualified. Inkling 2 Small is a secondary candidate only after its gfx906 multi-GPU route is verified; the release's two-GPU Inkling improvement specifically describes NVIDIA.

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

After the reviewed integration is installed by the normal MAG release path, and only in a maintenance window, explicitly select the candidate:

```sh
sudo bash ops/models/configure-maya-glm53.sh enable "$HOME/maya-glm53-candidate.json"
```

This saves the original Qwen configuration, stops only that bot through modeld and changes its local specification. It remains stopped until the owner presses Start in the existing frontend. To restore its original backend:

```sh
sudo bash ops/models/configure-maya-glm53.sh restore
```

## Frontend controls

The owner can select any configured subset of the three physical PCI devices, GPU-local NUMA memory binding or both-socket interleaving, CPU expert lanes (auto, 0, 8, 14 and, for interleave, 28), context capacity (8K, 32K, 128K, 256K and an experimental three-GPU 512K option), and MTP off/on. Single-GPU context is limited to 32K. All selected settings are validated against the host-generated whitelist. One Apply requests one model restart; it does not start a stopped bot. Desired and actual active hardware are separate status values. No hot GPU reassignment, free-form flags, firmware changes, clocks or power-cap adjustment. Actual fit is checked at launch; the 512K option is not a validated capacity claim.

Initial profile: all three cards, interleaved host RAM, 128K capacity, automatic CPU expert lanes, MTP requested. Existing CPU masks are preserved by default. Local memory binding is deliberately rejected without conservative free-RAM headroom. Launch verifies HIP ordinals against actual BDFs and runs peer correctness for each selected pair inside the shared GPU lock. Only after every selected pair passes does it explicitly request the pinned Maya direct PCIe path (`MAYA_GLM_P2P=1`); the upstream default is off. A single GPU explicitly leaves it disabled. A passed pair test and a requested native path are not proof that every engine transfer uses P2P. Expert placement and prefill are automatic; the RAM-resident mode fails rather than enabling SSD expert offload. GPU-resident INT8 KV is used; unqualified HIP KV streaming remains off. No route-skipping Turbo.

Maya exposes its own API and in-process context, not llama.cpp snapshot files. The room does not claim persistent slot support; erase requires a real model restart. Existing auxiliary operations that need llama.cpp save/restore are not yet qualified for this text-only backend.

## Automated host qualification

Run the following on MAG as its owner, from the reviewed checkout. The command discovers the three gfx906 PCI devices, builds the isolated runtime, checks topology, provisions the upstream Python dependencies in a dedicated venv (versions recorded), downloads/verifies the weights, deploys the reviewed software, and temporarily activates the candidate. Before starting the candidate, it builds eight selected upstream gfx906 parity targets in a separate build directory, then runs every target on each of the three PCI-identified MI50s (24 microchecks). The existing GPU lock is held, each test is bounded, and pending Idol demand aborts qualification and restores the original bot. Missing explicit PASS markers, nonzero exits, incorrect device isolation, or incomplete checks block the run. This is kernel-level evidence, not full-model numerical parity. It measures two runs per requested MTP-on and MTP-off profile at 128K actual prompt tokens in a 256K window, with MAG's default goal sampling (temperature 0.3, top-p 0.9, seed 1), a 512-token generation cap and at least 256 completion tokens. Both profiles must produce valid complete streams. Selection uses the slower repetition of each profile; at least one profile must reach 25 decoded t/s on both runs. Ties prefer MTP off. The comparison records cached tokens, TTFT, wall time, end-to-end rate and available draft counters; a requested MTP profile is not proof of actual drafting. It restores the original Qwen configuration after success or failure; model files remain. Existing CPU bots and Idol keep their own lifecycle. By default it builds a reproducible 131072+ token coding prompt from tracked MAG source using the live tokenizer and records the exact source ranges. Alternatively pass an actual UTF-8 coding prompt file fitting the window. No synthetic padding or fake result.

```sh
bash ops/models/qualify-maya-glm53.sh
# Optional, experimental: actually occupy at least 256K in a 512K window.
bash ops/models/qualify-maya-glm53.sh --context=256
```

This explicit maintenance command is not part of automated deployment. Its logs and package/commit/topology evidence are saved under the owner's `.local/state/mag-maya-qualification/`. A throughput pass alone does not establish coding quality, numerical parity, tool compatibility, or safe operation at other profiles. The script has not run on MAG yet. A throughput winner is evidence, not an automatic production profile change. Native tuned IQ2_S dispatch and HIP KV streaming remain unqualified; do not enable either blindly.

## Acceptance

Record exact commit, model hash/quant, ROCm, kernel, BDFs, memory policy, clocks, power, prompt/seed and context. Run fixed prompt/decode cases at 8K, 32K, 128K and 256K actually occupied tokens, not merely configured ctx; distinguish cold/warm prefill, TTFT, decode and accepted MTP tokens. For the large model target compare 25–30 t/s decode at 128K against actual measurements and coding test outcomes on identical repository tasks. No speed or quality guarantee. Require zero P2P data mismatches, successful cancellation/Idol preemption and restoration of the prior model before considering deployment.

For 128K occupied prompt tokens choose a 256K configured capacity; for 256K occupied choose the experimental 512K triple profile and verify fit. Use ops/models/bench-maya-glm53.py with an actual coding prompt file and minimum occupied-token gate. A passing fixture or native P2P test is not a full-model numerical parity test. Host build, GPU isolation, actual inference, tool-call/reasoning compatibility, restart/Idol handoff, power/thermal behavior, RAM residency, benchmark and rollback are required before promotion. No merge or deploy is performed by this draft.
