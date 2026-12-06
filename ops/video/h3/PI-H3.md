# pi-H3 native experiment (not a production backend)

The production HyperFlow H3 Flash service and its jobs are untouched. This
experiment is deliberately not installed, deployed, or selected by the room.
It uses the native upstream four-step non-DWD DGL example, not a HyperFlow
adapter swap. The pruned FL2VA transformer and full-weight overrides/LoRA are
different from our existing 14B HyperFlow Q8_0. The video and audio VAEs and
32B encoder are reused read-only. No ComfyUI, Docker, or system ROCm install.

## Owner-run preparation

From a checkout of this branch, as the MAG owner:

    bash ops/video/h3/pi-h3-experiment.sh source
    bash ops/video/h3/pi-h3-experiment.sh patch-check
    bash ops/video/h3/pi-h3-experiment.sh build

Patch-check is diagnostic and intentionally exits nonzero for mismatches.
It does not port patches or assert equivalence. Build is the **stock** upstream
HIP candidate, not an upgraded production runtime. It is pinned to
b3319c02f7a7cd724fb17aa4463f03ce981aa886 and lives in
`$MAG_IDOL_BASE/pi-h3-experiment` (default: ~/idol-mi50). It does not run a
GPU benchmark or stop any service. Compilation uses the existing CPU lock
and cores 28–55.

Only after verifying the owner's personal H3 authorization also covers these
derivative weights (pi-H3 uses the MiniMax H3 Community License):

    MAG_PI_H3_LICENSE_CONFIRMED=yes bash ops/video/h3/pi-h3-experiment.sh fetch
    bash ops/video/h3/pi-h3-experiment.sh prepare
    bash ops/video/h3/pi-h3-experiment.sh check

The two new artifacts total about 12 GB; hashes are pinned and existing
assets are verified, not copied. The upstream DGL example remains a 56-frame
480p/24 fps text-to-video smoke test with stereo audio, seed 42. Preparation
only substitutes local paths. Check uses upstream --check without loading
weights and hides GPU devices. Keep all weights and outputs on the owner host,
out of backups that leave it, and label any future generated output as AI.

## Promotion gates (not yet implemented or passed)

1. Rebase MAG's gfx906 attention/fused kernels, ggml Conv3d, special tokenizer
   and per-step state patches against upstream; verify each using the existing
   kernel tests and token checks. Do not silently drop resume.
2. Run an experimental job through the existing thermal-aware Idol queue
   and its demand/exclusive locks, never bypass them or change power limits.
   Unload the production H3 cache only under the queue's ownership.
3. Compare 124-frame 864x480 / 24 fps clips with the same prompt and seed:
   cold/warm latency, text encode, sampler, decode, audio, peak VRAM, GPU
   temperature and energy. Check MP4/AVI streams, duration, motion, dialogue,
   cancel/restart/resume, and first-frame/ref/continuation parity.
4. Evaluate the matching 4B encoder and projection separately; do not combine
   several experimental changes into a single claimed speedup.
5. The official pi-H3 upstream example supports four steps without DWD.
   Two-step sigma handling and DWD pixel head need native implementation and
   tests. DWD must beat the existing TAEH3 path, not just the full VAE.
6. Keep the existing single-GPU queue until multi-GPU scheduling,
   peer access, thermal control and arbitration with Qwen are proven.
7. Only then change the production recipe with rollback and a complete
   installer/deploy path. No automatic fallback across sampler state formats.

References:
- https://github.com/leejet/stable-diffusion.cpp/blob/b3319c02f7a7cd724fb17aa4463f03ce981aa886/docs/dgl/minimax_h3/pi-h3-text-to-av.dgl
- https://huggingface.co/Lakonik/pi-H3
- https://huggingface.co/leejet/MiniMax-H3-GGUF
