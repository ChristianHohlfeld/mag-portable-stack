#!/usr/bin/env python3
"""What the model server really does on this hardware. Two separate things:

  bench.py smoke --config cpu [--config hip:1 ...]      minutes: does it work
  bench.py long  --config hip:1 --context 128k          hours on a CPU: a full context
  bench.py compare DIR                                  the results as one table

--config   cpu | hip:N (N MI50) | cuda:N (N chips of the M10, whole cards)
--context  what one bot may use: KEEP, 128k, 256k or a number of tokens
--gguf     another model than the installed one (a full GLM or Kimi), with
           --slots and --moe-in-ram (experts in RAM, said so in the result)
--with-kern-cards  also the cards the Kern trainer uses (only without a training)

It starts a server of its own with the production launcher (ops/models/run.sh)
on a port and in a directory of its own, and never touches the live one: while
that runs on the same cores or a card is in use it refuses. Every number comes
from the server's own timings and from this host's counters. With MAG_HW_ROOT
(tests) the result says "fixture" and is no measurement.
Exit: 0 done, 1 a check failed, 75 busy, 78 the configuration cannot run here.
"""
import argparse
import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mag_hw  # noqa: E402

TARGET = (25, 30)          # tokens a second Chris wants, at 128K and more
TARGET_CONTEXT = 131072
HOT = {"mi50": 88, "m10": 88}
NEEDLE = "KRANICH-7391"
SOURCE = {"measured": "gemessen", "fixture": "FIXTURE", "mechanics": "Mechanikprobe (Zufallsmodell)"}
FTYPE = {0: "F32", 1: "F16", 2: "Q4_0", 7: "Q8_0", 12: "Q3_K_M", 14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K",
         10: "Q2_K", 19: "IQ2_XXS", 20: "IQ2_XS", 24: "IQ1_S", 28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16"}


class Refused(Exception):
    def __init__(self, text, code=78):
        super().__init__(text)
        self.code = code


def call(port, method, path, body=None, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        if r.status != 200:
            raise RuntimeError(f"{path}: HTTP {r.status} {data[:300].decode('utf-8', 'replace')}")
        return json.loads(data)
    finally:
        c.close()


class Server:
    """The production launcher with a manifest of its own."""

    def __init__(self, spec, manifest, args, work, plan):
        self.spec, self.args, self.work, self.plan = spec, args, Path(work), plan
        self.port, self.proc, self.hot, self.peak = spec["port"], None, "", {}
        state = self.work / "state"
        (state / "slots").mkdir(parents=True)
        conf = {"schema": 1, "runtime": dict(manifest["runtime"]), "state_dir": str(state), "bots": {"lena": spec}}
        if args.runtime:
            conf["runtime"]["dir"] = args.runtime
        (self.work / "models.json").write_text(json.dumps(conf, indent=1))
        (self.work / "mag_hw.py").symlink_to(HERE / "mag_hw.py")
        # The installed files are checked by mag-modeld (SHA256); here size and time are enough to start.
        for kind in ("model", "draft"):
            path = Path((spec.get(kind) or {}).get("path", ""))
            if path.is_file():
                st = path.stat()
                (state / f"lena.{kind}.ok").write_text(f"{st.st_size} {int(st.st_mtime)} bench\n")
        self.log = self.work / "server.log"

    def start(self, timeout):
        env = dict(os.environ, MAG_MODELS_CONF=str(self.work / "models.json"))
        self.proc = subprocess.Popen(["bash", str(HERE.parent / "models/run.sh"), "lena"], env=env, stdin=subprocess.DEVNULL,
                                     stdout=self.log.open("wb"), stderr=subprocess.STDOUT, start_new_session=True)
        threading.Thread(target=self.watch, daemon=True).start()
        began = time.monotonic()
        while time.monotonic() - began < timeout:
            if self.proc.poll() is not None:
                reason = mag_hw.read(self.work / "state/slots/lena/.reason")
                raise Refused(reason or f"Server endet mit {self.proc.returncode}: " + " | ".join(self.text().splitlines()[-3:]))
            try:
                call(self.port, "GET", "/health", timeout=5)
                return time.monotonic() - began
            except (OSError, RuntimeError, http.client.HTTPException):
                time.sleep(0.3)
        raise Refused(f"Server nach {timeout} s nicht bereit")

    def watch(self):
        """Memory and heat while it runs; a card that gets too hot ends the run."""
        while self.proc.poll() is None:
            for g in mag_hw.read_gpus()[0]:
                if g["pci"] not in self.plan["model"]["devices"]:
                    continue
                self.peak["vram"] = {**self.peak.get("vram", {}), g["pci"]: max(self.peak.get("vram", {}).get(g["pci"], 0), g["used"] or 0)}
                self.peak["temp"] = max(self.peak.get("temp", 0), g["temp"] or 0)
                if (g["temp"] or 0) >= HOT[g["kind"]]:
                    self.hot = f"{g['pci']} bei {g['temp']} °C"
                    self.stop()
                    return
            self.peak["ram"] = max(self.peak.get("ram", 0), self.ram())
            time.sleep(3)

    def ram(self):
        for line in mag_hw.read(f"/proc/{self.proc.pid}/status").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
        return 0

    def text(self):
        return self.log.read_text(errors="replace") if self.log.exists() else ""

    def stop(self):
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(120)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()


# ----------------------------------------------------------------- requests
def generate(port, slot, prompt, n, timeout, **more):
    body = {"prompt": prompt, "n_predict": n, "id_slot": slot, "cache_prompt": True, "temperature": 0.0, "ignore_eos": True, **more}
    r = call(port, "POST", "/completion", body, timeout)
    t = r["timings"]
    if r.get("truncated"):
        raise RuntimeError("der Server hat den Prompt gekürzt")
    return {"text": r["content"], "read": t["prompt_n"], "cached": t.get("cache_n", 0), "wrote": t["predicted_n"],
            "read_ms": t["prompt_ms"], "read_tps": t["prompt_per_second"], "write_tps": t["predicted_per_second"],
            "drafted": t.get("draft_n", 0), "accepted": t.get("draft_n_accepted", 0)}


def slot(port, number):
    return next(s for s in call(port, "GET", "/slots") if s["id"] == number)


def stop_latency(port, number, prompt, timeout):
    """Seconds from hanging up (what the room does on Stop) until the slot is free."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    c.request("POST", "/completion", json.dumps({"prompt": prompt, "n_predict": 4096, "id_slot": number, "cache_prompt": True,
                                                 "ignore_eos": True, "stream": True}), {"Content-Type": "application/json"})
    r, seen = c.getresponse(), 0
    while seen < 3:
        line = r.readline()
        if not line:
            raise RuntimeError("Antwort endete vor dem Abbruch")
        seen += line.startswith(b"data: ")
    r.close()
    c.close()
    began = time.monotonic()
    while slot(port, number)["is_processing"]:
        if time.monotonic() - began > 120:
            raise RuntimeError("Stop nach 120 s nicht wirksam")
        time.sleep(0.01)
    return time.monotonic() - began


def filled(port, tokens, seed=0):
    """A prompt of exactly this many tokens: a list of different entries with
    one fact near its start, which the last words ask for."""
    def tok(text, special=False):
        return call(port, "POST", "/tokenize", {"content": text, "add_special": special}, 300)["tokens"]
    head = tok(f"Prüfliste {seed}. Das Kennwort der Prüfung lautet {NEEDLE}.\n", True)
    tail = tok("\nEnde der Liste. Das Kennwort der Prüfung lautet")
    room, body, i = tokens - len(head) - len(tail), [], 0
    if room < 0:
        raise ValueError(f"{tokens} Token sind zu wenig")
    while len(body) < room:
        lines = (f"Eintrag {seed}-{n}: Kiste {n * 7919 % 9973} steht in Reihe {n * 31 % 97}, Gewicht {n * 104729 % 7001} Gramm.\n"
                 for n in range(i, i + 400))
        body += tok("".join(lines))
        i += 400
    return head + body[:room] + tail


# -------------------------------------------------------------------- runs
def offload(log, plan):
    """What the server says about where the layers went."""
    import re
    layers = re.findall(r"offloaded (\d+)/(\d+) layers", log)
    splits = re.findall(r"graph splits = (\d+)", log)
    out = {"layers": f"{layers[-1][0]}/{layers[-1][1]}" if layers else None, "graph_splits": int(splits[0]) if splits else None}
    if plan["model"]["backend"] != "cpu":
        out["complete"] = bool(layers) and all(a == b for a, b in layers)
    return out


def smoke(server, args, result, check):
    """Short: four bots at once, each with its own memory; Stop of one leaves the others alone."""
    port, slots = server.port, server.spec["slots"]
    info = call(port, "GET", "/slots")
    check("Plätze", len(info) == slots, f"{len(info)} von {slots}")
    want = server.plan["model"]["ctx_per_slot"] or server.spec["ctx"] // slots
    check("Kontext je Platz", all(s["n_ctx"] >= want for s in info), f"{info[0]['n_ctx']} Token, geplant {want}")
    prompts = [filled(port, args.smoke_tokens, seed) for seed in range(slots)]
    answers, errors = [None] * slots, []

    def ask(i, prompt, n):
        try:
            answers[i] = generate(port, i, prompt, n, args.timeout)
        except Exception as e:  # noqa: BLE001 - shown as the failed check
            errors.append(f"Platz {i}: {e}")

    def together(prompts, n):
        threads = [threading.Thread(target=ask, args=(i, p, n)) for i, p in enumerate(prompts)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    together(prompts, args.smoke_write)
    check("Vier Bots zugleich", not errors, "; ".join(errors) or f"je {args.smoke_tokens} Token gelesen, {args.smoke_write} geschrieben")
    if errors:
        return
    result["together_tps"] = [round(a["write_tps"], 2) for a in answers]
    tail = [prompt + call(port, "POST", "/tokenize", {"content": a["text"] + "\nWeiter:"})["tokens"] for prompt, a in zip(prompts, answers)]
    if slots > 1:
        hung = threading.Thread(target=lambda: result.update(stop_s=round(stop_latency(port, 1, tail[1], args.timeout), 3)))
        hung.start()
        ask(0, tail[0], args.smoke_write)
        hung.join()
        check("Stop trifft nur einen", not errors and answers[0]["wrote"] == args.smoke_write and "stop_s" in result,
              "; ".join(errors) or f"Platz 1 nach {result.get('stop_s')} s frei, Platz 0 schrieb weiter")
        together([t + call(port, "POST", "/tokenize", {"content": " ja"})["tokens"] for t in tail], 4)
    else:
        result["stop_s"] = round(stop_latency(port, 0, tail[0], args.timeout), 3)
        ask(0, tail[0], 4)
    check("Jeder behält sein Gedächtnis", not errors and all(a["cached"] >= args.smoke_tokens * 0.5 for a in answers),
          "; ".join(errors) or f"aus dem Zwischenspeicher {[a['cached'] for a in answers]} Token, neu gelesen {[a['read'] for a in answers]}")


def long(server, args, result, check):
    """One bot's context really full: reading it, writing with it, stopping."""
    port, usable = server.port, server.plan["model"]["usable_per_bot"]
    want = int(usable * args.fill)
    prompt = filled(port, want)
    print(f"  lese {want} Token (ein Bot, voller Kontext) ...", flush=True)
    cold = generate(port, 0, prompt, 32, args.timeout)
    occupied = cold["read"] + cold["cached"]
    result.update(prompt_tokens=want, occupied_tokens=occupied + cold["wrote"], prefill_tps=round(cold["read_tps"], 2),
                  prefill_s=round(cold["read_ms"] / 1000, 1), key_found=NEEDLE in cold["text"])
    check("Kontext wirklich belegt", cold["read"] == want, f"{cold['read']} von {want} Token gelesen, nichts gekürzt")
    if not args.random_model:
        check("Findet den Anfang wieder", result["key_found"], "Kennwort vom Anfang genannt" if result["key_found"] else "Kennwort nicht genannt")
    go_on = prompt + call(port, "POST", "/tokenize", {"content": cold["text"] + "\nZusammenfassung der Liste:"})["tokens"]
    warm = generate(port, 0, go_on, args.tokens, args.timeout)
    result.update(warm_read_tokens=warm["read"], warm_cached_tokens=warm["cached"], warm_decode_tps=round(warm["write_tps"], 2),
                  generated_tokens=warm["wrote"], first_token_s=round(warm["read_ms"] / 1000, 2),
                  draft_accepted=f"{warm['accepted']}/{warm['drafted']}")
    result["occupied_tokens"] = warm["read"] + warm["cached"] + warm["wrote"]
    check("Zwischenspeicher trägt", warm["cached"] >= want * 0.9, f"{warm['cached']} Token übernommen, {warm['read']} neu gelesen")
    result["stop_s"] = round(stop_latency(port, 0, go_on, args.timeout), 3)
    check("Stop", result["stop_s"] < 10, f"nach {result['stop_s']} s frei")


def verdict(result):
    speed, size = result.get("warm_decode_tps"), result.get("occupied_tokens", 0)
    if speed is None or size < TARGET_CONTEXT or result["source"] != "measured":
        return "nicht gemessen"
    return "erreicht" if speed >= TARGET[0] else "nicht erreicht"


def refuse_busy(hw, plan, args):
    if mag_hw.at(mag_hw.MARKER).exists():
        raise Refused("ein Kern-Training hält die Maschine", 75)
    ours = [g for g in hw["gpus"] if g["pci"] in plan["model"]["devices"]]
    for g in ours:
        if (g["used"] or 0) > mag_hw.GIB:
            raise Refused(f"{g['pci']} ist belegt ({g['used'] / mag_hw.GIB:.1f} GiB); mag-idol, mag-h3d oder s23-vision-model vorher anhalten", 75)
        if g["kind"] == "mi50" and (g.get("power_cap_w") or 0) > 72:
            raise Refused(f"{g['pci']}: Leistungsgrenze {g['power_cap_w']} W; erst ops/idol/power-cap.sh (senkt nur)", 75)
    if hw["source"] == "hardware" and not args.beside:
        r = subprocess.run(["systemctl", "is-active", "mag-model@lena.service"], capture_output=True, text=True)
        if r.stdout.strip() == "active":
            raise Refused("der Modellserver des Betriebs läuft auf denselben Kernen (vorher: mag-modeld ctl lena stop)", 75)


def run(kind, config, args, manifest):
    backend, _, count = config.partition(":")
    hw = mag_hw.detect()
    result = {"kind": kind, "config": config, "context": args.context, "source": "fixture" if hw["source"] != "hardware" else "mechanics" if args.random_model else "measured",
              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "host": {"board": hw["board"], "cpu": hw["cpu"]["name"], "kernel": hw["kernel"]},
              "checks": []}

    def check(name, ok, text):
        result["checks"].append({"name": name, "ok": bool(ok), "text": text})
        print(f"  {'ok  ' if ok else 'FAIL'} {name}: {text}", flush=True)
    print(f"{config}, Kontext {args.context}, {kind}{'' if result['source'] == 'measured' else f' ({SOURCE[result["source"]]}, keine Messung)'}", flush=True)
    server = None
    try:
        if backend not in ("cpu", "hip", "cuda") or (count and not count.isdigit()):
            raise Refused(f"unbekannte Konfiguration {config}")
        spec = json.loads(json.dumps(manifest["bots"]["lena"]))
        for key in ("placement", "ctx_per_slot"):
            spec.pop(key, None)
        if args.gguf:
            spec.update(label=args.name or Path(args.gguf).stem, model={"path": args.gguf}, args=[])
            spec.pop("draft", None)
        if args.slots:
            spec["ctx"] = spec["ctx"] // spec.get("slots", 1) * args.slots
            spec["slots"] = args.slots
        spec["port"] = args.port
        facts = mag_hw.model_facts(spec["model"]["path"], (spec.get("draft") or {}).get("path", ""))
        on_cards = dict(facts, bytes=0) if args.moe_in_ram and backend != "cpu" else facts
        plan = mag_hw.make_plan(hw, spec, backend, int(count or 0), args.context, facts=on_cards, kern=[] if args.with_kern_cards else None)
        if on_cards is not facts:
            need = facts["bytes"] + mag_hw.RAM_RESERVE
            if hw["mem"] < need:
                raise Refused(f"Modell braucht {need / mag_hw.GIB:.0f} GiB RAM, vorhanden {hw['mem'] / mag_hw.GIB:.0f}")
            spec["args"] = spec["args"] + ["--cpu-moe"]
            result["moe_in_ram"] = True
        refuse_busy(hw, plan, args)
        spec = mag_hw.overlay(spec, plan)
        if args.cpus:
            spec.update(cpus=args.cpus, threads=len(mag_hw.cpulist(args.cpus)))
        result.update(model=spec["label"], arch=facts["arch"], quantisation=FTYPE.get(facts["file_type"], f"Typ {facts['file_type']}"),
                      model_bytes=facts["bytes"], devices=plan["model"]["devices"], cpus=spec["cpus"], slots=spec["slots"],
                      pool_tokens=spec["ctx"], usable_per_bot=plan["model"]["usable_per_bot"], runtime=manifest["runtime"]["rev"][:12])
        with tempfile.TemporaryDirectory(prefix="mag-bench-") as work:
            server = Server(spec, manifest, args, work, plan)
            try:
                result["load_s"] = round(server.start(args.load_timeout), 1)
                (smoke if kind == "smoke" else long)(server, args, result, check)
                result["offload"] = offload(server.text(), plan)
                if backend != "cpu":
                    check("Alles auf den Karten", result["offload"]["complete"], f"{result['offload']['layers']} Schichten"
                          + (", Experten im RAM (so verlangt)" if args.moe_in_ram else ""))
                result["ram_bytes"] = max(server.peak.get("ram", 0), server.ram())
            finally:
                server.stop()
                result["peak"] = {"vram": server.peak.get("vram", {}), "temp": server.peak.get("temp")}
                if args.keep_log:
                    (Path(args.out) / f"{kind}-{config.replace(':', '')}-{args.context}.log").write_text(server.text())
    except (Refused, ValueError, KeyError, RuntimeError, OSError, http.client.HTTPException) as e:
        text = server.hot + ": zu heiß, abgebrochen" if server and server.hot else str(e)
        result["refused" if isinstance(e, (Refused, ValueError)) else "error"] = text
        result["code"] = getattr(e, "code", 78 if isinstance(e, ValueError) else 1)
        print(f"  {text}", flush=True)
    result["target"] = verdict(result)
    return result


def table(results):
    def show(r, key, form="{}"):
        return "–" if r.get(key) in (None, "") else form.format(r[key])
    out = ["| Quelle | Lauf | Konfiguration | Modell | Quant. | belegter Kontext | Lesen t/s | Schreiben warm t/s | erzeugt | Stop s | RAM GiB | VRAM GiB | 25–30 t/s ab 128K | Ergebnis |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        bad = [c["name"] for c in r["checks"] if not c["ok"]]
        state = r.get("refused") or r.get("error") or ("FAIL: " + ", ".join(bad) if bad else "ok")
        vram = sum(r.get("peak", {}).get("vram", {}).values())
        out.append("| " + " | ".join([
            SOURCE[r["source"]], r["kind"], f"{r['config']} / {r['context']}", show(r, "model"), show(r, "quantisation"),
            show(r, "occupied_tokens"), show(r, "prefill_tps"), show(r, "warm_decode_tps"), show(r, "generated_tokens"), show(r, "stop_s"),
            f"{r['ram_bytes'] / mag_hw.GIB:.1f}" if r.get("ram_bytes") else "–", f"{vram / mag_hw.GIB:.1f}" if vram else "–", r["target"], state]) + " |")
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("kind", choices=("smoke", "long", "compare"))
    p.add_argument("dir", nargs="?")
    p.add_argument("--config", action="append")
    p.add_argument("--context", default="KEEP")
    p.add_argument("--fill", type=float, default=1.0, help="how much of a bot's context the prompt fills (long)")
    p.add_argument("--tokens", type=int, default=256, help="tokens to write with the full context (long)")
    p.add_argument("--gguf")
    p.add_argument("--name")
    p.add_argument("--slots", type=int, default=0)
    p.add_argument("--moe-in-ram", action="store_true")
    p.add_argument("--with-kern-cards", action="store_true")
    p.add_argument("--beside", action="store_true", help="the live server may run (its numbers and these suffer)")
    p.add_argument("--cpus", help="other cores than the plan's, for a trial beside the live server")
    p.add_argument("--models", default="/usr/local/lib/mag-models/models.json")
    p.add_argument("--runtime", help="another runtime directory than the manifest's")
    p.add_argument("--port", type=int, default=8291)
    p.add_argument("--out", default="/var/tmp/mag-bench")
    p.add_argument("--timeout", type=int, default=6 * 3600)
    p.add_argument("--load-timeout", type=int, default=1800)
    p.add_argument("--smoke-tokens", type=int, default=1024)
    p.add_argument("--smoke-write", type=int, default=48)
    p.add_argument("--random-model", action="store_true", help="a random test model: checks the mechanics, never counts as a measurement")
    p.add_argument("--keep-log", action="store_true")
    args = p.parse_args()
    if args.kind == "compare":
        files = sorted(Path(args.dir or args.out).glob("*.json"))
        print(table([json.loads(f.read_text()) for f in files]))
        return 0
    if not 0 < args.fill <= 1:
        raise SystemExit("--fill: 0 bis 1")
    manifest = json.loads(mag_hw.at(args.models).read_text())
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    codes, results = [], []
    for config in args.config or ["cpu"]:
        r = run(args.kind, config, args, manifest)
        results.append(r)
        name = "-".join([args.kind, config.replace(":", ""), args.context.lower(), (args.name or "lena").replace("/", "_"), time.strftime("%Y%m%d-%H%M%S")])
        (out / f"{name}.json").write_text(json.dumps(r, indent=2, ensure_ascii=False) + "\n")
        codes.append(r["code"] if "code" in r else 0 if all(c["ok"] for c in r["checks"]) else 1)
    print("\n" + table(results))
    print(f"\nErgebnisse: {out}")
    return next((c for c in codes if c), 0)


if __name__ == "__main__":
    sys.exit(main())
