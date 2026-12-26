#!/bin/bash
# The small model that suggests what happens in a video (ops/idol/director.py):
# Qwen3-VL-4B-Instruct (Apache-2.0) as GGUF Q4_K_M with its eyes (mmproj), at a
# fixed revision, 3.4 GB. It runs on the CPU (cores 28-55) for the seconds a
# suggestion takes. One writer (a lock), checked against its SHA256. Deletes
# nothing.
set -e
OUT=${MAG_IDOL_BASE:-$HOME/idol-mi50}/weights/director
mkdir -p "$OUT"; cd "$OUT"
exec 9>"$OUT/.fetch.lock"
flock -n 9 || { echo 'another fetch is running' >&2; exit 1; }
FROM=https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF/resolve/1cd86afb9a95c410a6038ab3b40d8b578c892266
get() { # file, remote name, sha256
  [ -s "$1" ] || { curl -fsSL --retry 20 --retry-delay 10 -C - -o "$1.part" "$FROM/$2" && mv "$1.part" "$1"; }
  echo "$3  $1" | sha256sum --quiet -c - || { echo "WRONG $1" >&2; exit 2; }
}
get model.gguf Qwen3VL-4B-Instruct-Q4_K_M.gguf 66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a
get mmproj.gguf mmproj-Qwen3VL-4B-Instruct-F16.gguf 256f3a43bd4205ffef48d6b92715e1e70b5b0e9aef06522584967513a9985331
touch .complete
echo done
