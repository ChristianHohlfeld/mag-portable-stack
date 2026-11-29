#!/usr/bin/env python3
"""Materialize the pinned upstream DGL example without changing its sampler."""
import json
import re
import sys
from pathlib import Path


def prepare(source, lab, old):
    lab = lab.resolve()
    old = old.resolve()
    text = source.read_text(encoding="utf-8")
    fields = {
        "model_path": lab / "weights/pruned.gguf",
        "adapter_path": lab / "weights/adapter.safetensors",
        "text_path": old / "text_encoder.gguf",
        "vae_path": old / "video_vae.safetensors",
        "audio_vae_path": old / "audio_vae.safetensors",
        "output_path": lab / "pi-h3-output.avi",
    }
    # Upstream example is a fixed text-to-AV smoke test (56 frames at 24 fps).
    # Fail if the template schema drifts; never rewrite sampler math.
    for field, path in fields.items():
        pattern = rf'(?m)^([ \t]*{field}[ \t]*=[ \t]*)"[^"\n]*"[ \t]*$'
        text, count = re.subn(pattern, lambda m: m[1] + json.dumps(str(path), ensure_ascii=False), text)
        if count != 1:
            raise ValueError(f"Expected exactly one {field}, got {count}")
    target = lab / "pi-h3.dgl"
    tmp = target.with_suffix(".dgl.part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    return target


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("usage: pi-h3-prepare.py UPSTREAM_DGL LAB_DIR EXISTING_H3_WEIGHTS")
    print(prepare(*(Path(arg) for arg in sys.argv[1:])))
