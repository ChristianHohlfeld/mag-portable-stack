# MAG: same-NUMA triple MI50 and full-model candidate (draft)

## Scope and invariants

Target: Intel S2600CWR, dual Xeon E5-2680 v4 (AVX2), 512 GiB DDR4, three MI50 32 GiB on one PCIe Gen3 NUMA node. The GPU node is discovered, not assumed to be NUMA0. Host memory for a large model may span both sockets; GPU placement and CPU memory policy are separate decisions. Do not bind a >256 GiB hybrid allocation to one socket. Keep existing production models and runtime unchanged.

This PR implements PCI topology and all-pairs peer correctness preflight, not a production three-GPU server. The existing run-mi50.sh remains limited to one/two GPUs and full offload. Do not extend its ordinal regex or add unsupported split flags to circumvent that limit. The current modeld local_dir selection rejects multiple GGUF files; a sharded/full-model backend must validate the entire manifest instead.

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

## Build and integration gates (not implemented by this preflight PR)

1. Fetch the exact source commit into an isolated user-owned checkout. Inspect that revision's build options and dependency pins. Build HIP gfx906 only against a compatible, explicitly approved ROCm; do not run the upstream auto-setup or change MAG's existing ROCm 6.3.4/Idol stack. If incompatible, stop with the specific compiler/library error. A new ROCm runtime or shared upgrade is a separate reviewed change. Do not claim a successful build from a source inspection.
2. Run the upstream gfx906 parity suite on each selected card. Prove mapping from physical BDFs to runtime logical ordinals, not presumed [0,1,2]. Test selected-device isolation and P2P on/off (if upstream supports an explicit switch). Verify identical-reference logits or deterministic decode within appropriate tolerances; no silent data corruption.
3. Build a separate opt-in backend adapter rather than grafting Maya flags onto llama-server. The adapter must keep MAG's model supervisor, shared GPU lock, process group termination, Idol priority, model status, cancellation, API/reasoning/tool-call semantics and rollback. Validate loopback-only binding, health/readiness and streaming; no standalone dashboard or public API exposure by default. Keep slot/cache formats separate; never claim compatibility with llama.cpp slot snapshots. Existing bots, CPU affinity, and deployment defaults remain unchanged until explicitly switched.
4. Benchmark one, two, then three MI50 on the same NUMA node; compare local vs both-socket CPU/host-memory policy for hybrid experts. Keep CPU allocations disjoint from other running workloads or explicitly release those workloads using the supervisor in a maintenance window. No NVMe expert reads in the steady-state target; distinguish mmap-backed resident RAM from actual device reads and page faults.
5. For the primary model, compare MTP off/on with unchanged model routing; start with GPU-resident KV, then independently qualify streaming. Measure resident expert fraction, cache hit/miss bytes, CPU expert time, PCIe traffic, memory high-water marks, power, and errors. Stop on OOM, swap pressure, correctness regressions or thermal issues. Never label speculative acceptance rate as total throughput.

## Acceptance

Record exact commit, model hash/quant, ROCm, kernel, BDFs, memory policy, clocks, power, prompt/seed and context. Run fixed prompt/decode cases at 8K, 32K, 128K and 256K actually occupied tokens, not merely configured ctx; distinguish cold/warm prefill, TTFT, decode and accepted MTP tokens. For the large model target compare 25–30 t/s decode at 128K against actual measurements and coding test outcomes on identical repository tasks. No speed or quality guarantee. Require zero P2P data mismatches, successful cancellation/Idol preemption and restoration of the prior model before considering deployment.

Rollback for this PR: no deployment changes; simply stop the diagnostic and return to existing supervisor workflow. No automatic downloads, model replacement, service stop, kernel/BIOS changes or merge.
