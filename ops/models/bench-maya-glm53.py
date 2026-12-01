#!/usr/bin/env python3
"""Measure the live guarded Maya instance with real coding prompts; no second engine."""
import argparse
import json
from pathlib import Path
import time
import urllib.request


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8193)
    ap.add_argument("--prompt", type=Path, required=True, help="Local UTF-8 repository task/context")
    ap.add_argument("--min-prompt-tokens", type=int, required=True)
    ap.add_argument("--max-new", type=int, default=256)
    ap.add_argument("--repeat", type=int, default=2)
    ap.add_argument("--min-decode-tps", type=float, default=0,
                    help="Fail acceptance if reported decode throughput is below this threshold")
    a = ap.parse_args()
    if not 1024 <= a.port <= 65535 or a.min_prompt_tokens < 1 or a.max_new < 1 or a.repeat < 1:
        ap.error("Invalid benchmark bounds")
    base = f"http://127.0.0.1:{a.port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(base + "/health", timeout=10) as res:
        health = json.load(res)
    if health.get("status") != "ok" or health.get("max_context", 0) < a.min_prompt_tokens + a.max_new:
        raise SystemExit("Selected model is not ready or configured context is too small")
    body = {"model": health["model"], "messages": [
        {"role": "user", "content": a.prompt.read_text(encoding="utf-8")}],
        "max_tokens": a.max_new, "temperature": 0.0, "seed": 1, "stream": True,
        "stream_options": {"include_usage": True}, "return_progress": True,
        "chat_template_kwargs": {"enable_thinking": True}}
    failed = False
    for run in range(a.repeat):
        req = urllib.request.Request(base + "/v1/chat/completions",
                data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        start = time.monotonic()
        first = None
        usage, timings = {}, {}
        with opener.open(req, timeout=1800) as response:
            for raw in response:
                line = raw.decode("utf-8").strip()
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[6:])
                if chunk.get("error"):
                    raise RuntimeError(chunk["error"])
                delta = (chunk.get("choices") or [{}])[0].get("delta", {})
                if first is None and (delta.get("content") or delta.get("reasoning_content") or delta.get("tool_calls")):
                    first = time.monotonic()
                usage = chunk.get("usage") or usage
                timings = chunk.get("timings") or timings
        end = time.monotonic()
        actual = usage.get("prompt_tokens", 0)
        if actual < a.min_prompt_tokens or not usage.get("completion_tokens") or first is None:
            raise SystemExit(f"Insufficient actual occupied context/output: {usage}")
        # The server reports its own prefill/decode timings separately from
        # wall-clock TTFT; do not infer cold speed from a warmed request.
        decode = timings.get("predicted_per_second")
        if a.min_decode_tps and (not isinstance(decode, (int, float)) or decode < a.min_decode_tps):
            failed = True
        print(json.dumps({"run": run + 1, "actual_prompt_tokens": actual,
            "cached_tokens": usage.get("prompt_tokens_details", {}).get("cached_tokens"),
            "completion_tokens": usage["completion_tokens"], "ttft_s": first - start,
            "wall_s": end - start, "decode_tps": decode, "server_timings": timings}, sort_keys=True), flush=True)

    if failed:
        raise SystemExit("Required decode throughput not reached")


if __name__ == "__main__":
    main()
