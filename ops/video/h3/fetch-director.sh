#!/bin/bash
# The model that suggests what happens in a video (ops/idol/director.py):
# Gemma 4 26B-A4B-it (Apache-2.0), Google's own GGUF trained for its four bits
# (QAT Q4_0), with its eyes (mmproj), at a fixed revision, 15.6 GB. A mixture of
# experts: four billion weights work per word, so the CPU (cores 28-55) writes a
# suggestion in about a minute (2026-12-26, in place of Qwen3-VL-4B). One writer
# (a lock), checked against its SHA256. Deletes nothing.
set -e
OUT=${MAG_IDOL_BASE:-$HOME/idol-mi50}/weights/director-gemma4
mkdir -p "$OUT"; cd "$OUT"
exec 9>"$OUT/.fetch.lock"
flock -n 9 || { echo 'another fetch is running' >&2; exit 1; }
FROM=https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-gguf/resolve/d1c082be9cf3c8a514acf63b8761f4b41935842e
get() { # file, remote name, sha256
  [ -s "$1" ] || { curl -fsSL --retry 20 --retry-delay 10 -C - -o "$1.part" "$FROM/$2" && mv "$1.part" "$1"; }
  echo "$3  $1" | sha256sum --quiet -c - || { echo "WRONG $1" >&2; exit 2; }
}
get model.gguf gemma-4-26B_q4_0-it.gguf 3eca3b8f6d7baf218a7dd6bba5fb59a56ee25fe2d567b6f5f589b4f697eca51d
get mmproj.gguf gemma-4-26B-it-mmproj.gguf a359953a076b877db30c31dbbb4c6d93b4a6e017ee5db5784247e4d4c0dd4f3b
touch .complete
echo done
