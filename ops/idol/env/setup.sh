#!/usr/bin/env bash
# The Idol worker's environment on a new host, from pins in this repository:
# ~/idol-mi50 with the ROCm torch venv, idol-sdk at its commit with the MI50
# patch (Apache-2.0, speridlabs), TripoSG at its commit (MIT, VAST-AI) and the
# weights. Run as root; the files belong to the owner (ops/host.env). Leaves
# what is already there alone. The gated Idol weights need a Hugging Face
# token in /etc/mag-stack/hf-token (template: ops/install/secrets.md).
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'root required' >&2; exit 1; }
here=$(cd -- "$(dirname -- "$(readlink -f "$0")")" && pwd)
# shellcheck source=../../host.sh
source "$here/../../host.sh"
user=$MAG_OWNER
BASE=$MAG_IDOL_BASE
as() { sudo -u "$user" -H "$@"; }
IDOL_SDK_COMMIT=4702a7f00850e34b6e83a2170cc123c3e9570744
TRIPOSG_COMMIT=fc5c409
install -d -o "$user" -g "$user" "$BASE" "$BASE/weights"
# 1. The venv: torch 2.7.1 for ROCm 6.3 (gfx906 works with it) from the
#    wheelhouse (fetched once, each wheel checked against torch.lock), then
#    the rest exactly and hash-checked (requirements.lock).
WH=$BASE/wheelhouse
as install -d "$WH"
wheels=()
while read -r url sum; do
  [[ $url == https://* ]] || continue
  file=$WH/$(basename "${url//%2B/+}")
  if ! { [[ -s $file ]] && printf '%s  %s\n' "$sum" "$file" | sha256sum -c --quiet - >/dev/null 2>&1; }; then
    as curl -fL --retry 10 --retry-delay 5 -C - -o "$file.part" "$url"
    printf '%s  %s\n' "$sum" "$file.part" | sha256sum -c --quiet - || { rm -f "$file.part"; echo "idol: $(basename "$file") SHA256 mismatch" >&2; exit 1; }
    as mv "$file.part" "$file"
  fi
  wheels+=("$file")
done < "$here/torch.lock"
# pip is idempotent. A python binary is not a completion receipt.
as python3 -m venv "$BASE/venv"
as "$BASE/venv/bin/pip" install -q --no-deps "${wheels[@]}"
as "$BASE/venv/bin/pip" install -q --no-deps --require-hashes -r "$here/requirements.lock"
checkout() {
  local where=$1 repo=$2 pin=$3
  if [[ ! -d $where/.git ]]; then as git clone -q "https://github.com/$repo.git" "$where"; fi
  if [[ $(as git -C "$where" rev-parse HEAD) != "$(as git -C "$where" rev-parse "$pin^{commit}")" ]]; then
    as git -C "$where" diff --quiet HEAD --
    as git -C "$where" checkout -q --detach "$pin"
  fi
}
sdk=$BASE/idol-sdk
checkout "$sdk" speridlabs/idol-sdk "$IDOL_SDK_COMMIT"
if ! as git -C "$sdk" apply -R --check "$here/idol-sdk-mi50.patch" 2>/dev/null; then
  as git -C "$sdk" diff --quiet HEAD --
  as git -C "$sdk" apply "$here/idol-sdk-mi50.patch"
fi
as git -C "$sdk" apply -R --check "$here/idol-sdk-mi50.patch"
as "$BASE/venv/bin/pip" install -q --no-deps -e "$sdk"
install -d -o "$user" -g "$user" "$BASE/triposg"
checkout "$BASE/triposg/src" VAST-AI-Research/TripoSG "$TRIPOSG_COMMIT"
as git -C "$BASE/triposg/src" diff --quiet HEAD --
# 4. Weights, each set fetched once and resumable (curl -C -).
get() { # url file [token]
  [[ -s $2 && ! -e $2.part ]] && return 0
  as install -d "$(dirname "$2")"
  if [[ -n ${3:-} ]]; then
    [[ $3 =~ ^[[:alnum:]_-]+$ ]] || exit 2
    printf 'Authorization: Bearer %s\n' "$3" | as curl -fL --retry 10 --retry-delay 5 -C - -H @- -o "$2.part" "$1"
  else
    as curl -fL --retry 10 --retry-delay 5 -C - -o "$2.part" "$1"
  fi
  as mv "$2.part" "$2"
}
W=$BASE/weights
token=$(cat /etc/mag-stack/hf-token 2>/dev/null || true)
if [[ -n $token ]]; then
  for f in config.json denoiser.safetensors decoder.safetensors decoder_gs.safetensors birefnet.safetensors; do
    get "https://huggingface.co/speridlabs/idol/resolve/main/$f" "$W/idol/$f" "$token"
  done
else
  echo 'idol: /etc/mag-stack/hf-token missing; the gated Idol weights are not fetched (photo to 3D stays off)' >&2
fi
for f in config.json diffusion_pytorch_model.safetensors; do
  get "https://huggingface.co/black-forest-labs/FLUX.2-klein-4B/resolve/main/vae/$f" "$W/flux2vae/vae/$f"
done
for f in config.json model.safetensors LICENSE.md; do
  get "https://huggingface.co/timm/vit_huge_plus_patch16_dinov3.lvd1689m/resolve/main/$f" "$W/dinov3-timm/$f"
done
R=https://huggingface.co/VAST-AI/TripoSG/resolve/2c1c516d22d58db486a058d98d31bb6177344e06
for f in transformer/diffusion_pytorch_model.safetensors vae/diffusion_pytorch_model.safetensors image_encoder_dinov2/model.safetensors \
         transformer/config.json vae/config.json image_encoder_dinov2/config.json feature_extractor_dinov2/preprocessor_config.json \
         scheduler/scheduler_config.json model_index.json; do
  get "$R/$f" "$W/triposg/$f"
done
# Pictures (FLUX.2 klein) and the paint stage (SDXL with MV-Adapter, about
# 8 GB) have fetch scripts of their own. Videos (HyperFlow H3 Flash) are
# licensed to the owner personally: he runs ops/video/h3/fetch.sh and
# ops/video/h3/build.sh himself.
as bash "$here/../../imagegen/fetch.sh"
as env MAG_IDOL_BASE="$BASE" bash "$here/../paint/fetch.sh"
echo 'idol: videos need ops/video/h3/fetch.sh and build.sh, run by the owner (licence)' >&2
echo "idol: environment in $BASE"
