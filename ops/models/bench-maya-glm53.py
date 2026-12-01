#!/usr/bin/env python3
"""Measure the live guarded Maya instance with real coding prompts; no second engine."""
import argparse
import json
import math
from pathlib import Path
import time
import urllib.request


def nonnegative_int(value):
    return type(value) is int and value >= 0


def positive_number(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def measure_stream(response, start, minimum, min_completion, max_new, min_tps, clock=time.monotonic):
    """Fail closed on an incomplete or inconsistent stream, even if it reports a high rate."""
    first = None
    final = None
    done = False
    stream_id = None
    for raw in response:
        line = raw.decode("utf-8").strip()
        if not line.startswith("data: "):
            continue
        if line == "data: [DONE]":
            done = True
            break
        chunk = json.loads(line[6:])
        if chunk.get("error"):
            raise RuntimeError("Maya reported a streaming error")
        if final is not None:
            raise RuntimeError("Unexpected data after terminal completion")
        if not isinstance(chunk.get("id"), str) or not chunk["id"]:
            raise RuntimeError("Missing completion identity")
        if stream_id is None:
            stream_id = chunk["id"]
        elif stream_id != chunk["id"]:
            raise RuntimeError("Completion identity changed during stream")
        choices = chunk.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise RuntimeError("Expected exactly one completion choice")
        choice = choices[0]
        if choice.get("index") != 0:
            raise RuntimeError("Unexpected completion choice")
        delta = choice.get("delta", {})
        if delta.get("tool_calls"):
            raise RuntimeError("Unexpected tool call in text-only throughput benchmark")
        if first is None and (delta.get("content") or delta.get("reasoning_content")):
            first = clock()
        finish = choice.get("finish_reason")
        if finish is not None:
            if finish not in ("stop", "length"):
                raise RuntimeError("Unexpected completion finish reason")
            final = chunk
    end = clock()
    if not done or final is None or first is None:
        raise RuntimeError("Incomplete completion: missing output, terminal record or SSE DONE")
    usage = final.get("usage")
    timings = final.get("timings")
    if not isinstance(usage, dict) or not isinstance(timings, dict):
        raise RuntimeError("Missing final usage or engine timing")
    actual, generated = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not nonnegative_int(actual) or actual < minimum:
        raise RuntimeError("Insufficient occupied prompt context")
    if not nonnegative_int(generated) or not min_completion <= generated <= max_new:
        raise RuntimeError("Insufficient or invalid completion token count")
    if usage.get("total_tokens") != actual + generated:
        raise RuntimeError("Inconsistent total token count")
    cached = usage.get("prompt_tokens_details", {}).get("cached_tokens")
    if not nonnegative_int(cached) or cached > actual:
        raise RuntimeError("Invalid cached token count")
    if timings.get("cache_n") != cached or timings.get("prompt_n") != actual - cached:
        raise RuntimeError("Inconsistent engine prompt timing")
    if timings.get("predicted_n") != generated:
        raise RuntimeError("Inconsistent engine completion count")
    decode = timings.get("predicted_per_second")
    if not positive_number(decode) or not positive_number(timings.get("predicted_ms")):
        raise RuntimeError("Missing or non-finite decode timing")
    # Independent client measurements include transport and scheduling overhead.
    # This is not a token-by-token client timer: SSE chunks can carry many tokens.
    wall = end - start
    ttft = first - start
    if not positive_number(wall) or not 0 <= ttft <= wall:
        raise RuntimeError("Invalid monotonic wall-clock measurement")
    return {"actual_prompt_tokens": actual, "cached_tokens": cached,
            "completion_tokens": generated, "ttft_s": ttft, "wall_s": wall,
            "end_to_end_tps": generated / wall, "decode_tps": decode,
            "finish_reason": final["choices"][0]["finish_reason"],
            "server_timings": timings, "passed": decode >= min_tps}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8193)
    ap.add_argument("--prompt", type=Path, required=True, help="Local UTF-8 repository task/context")
    ap.add_argument("--min-prompt-tokens", type=int, required=True)
    ap.add_argument("--max-new", type=int, default=256)
    ap.add_argument("--min-completion-tokens", type=int, default=128)
    ap.add_argument("--repeat", type=int, default=2)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--top-p", type=float, default=0.9)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--min-decode-tps", type=float, default=0,
                    help="Fail acceptance if reported decode throughput is below this threshold")
    a = ap.parse_args()
    if (not 1024 <= a.port <= 65535 or a.min_prompt_tokens < 1 or a.repeat < 1
            or not 1 <= a.min_completion_tokens <= a.max_new
            or not math.isfinite(a.min_decode_tps) or a.min_decode_tps < 0
            or not 0 <= a.temperature <= 2 or not 0 < a.top_p <= 1 or a.seed < 0):
        ap.error("Invalid benchmark bounds")
    base = f"http://127.0.0.1:{a.port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(base + "/health", timeout=10) as res:
        health = json.load(res)
    if health.get("status") != "ok" or health.get("max_context", 0) < a.min_prompt_tokens + a.max_new:
        raise SystemExit("Selected model is not ready or configured context is too small")
    body = {"model": health["model"], "messages": [
        {"role": "user", "content": a.prompt.read_text(encoding="utf-8")}],
        "max_tokens": a.max_new, "temperature": a.temperature, "top_p": a.top_p,
        "seed": a.seed, "stream": True,
        "stream_options": {"include_usage": True}, "return_progress": True,
        "chat_template_kwargs": {"enable_thinking": True}}
    failed = False
    for run in range(a.repeat):
        req = urllib.request.Request(base + "/v1/chat/completions",
                data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        start = time.monotonic()
        with opener.open(req, timeout=1800) as response:
            result = measure_stream(response, start, a.min_prompt_tokens,
                                    a.min_completion_tokens, a.max_new, a.min_decode_tps)
        failed |= not result["passed"]
        print(json.dumps({"run": run + 1, "temperature": a.temperature, "top_p": a.top_p,
                          "seed": a.seed, **result}, sort_keys=True, allow_nan=False), flush=True)

    if failed:
        raise SystemExit("Required decode throughput not reached")


if __name__ == "__main__":
    main()
