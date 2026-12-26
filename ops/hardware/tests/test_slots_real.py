#!/usr/bin/env python3
"""The four bot slots on a real llama-server of the pinned revision, started by
the production launcher with the hardware plan's per-slot share:

  test_slots_real.py RUNTIME_DIR MODEL.gguf [CPUS]

RUNTIME_DIR has <rev>/bin/llama-server, MODEL is a tiny random model of the
bots' architecture (test-llama-archs of llama.cpp writes one; its context
length is raised in a copy). It shows how the server handles
slots, caches, checkpoints and stops, and says nothing about speed or words.
Not part of CI: it needs a build of llama.cpp."""
import argparse
import json
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))
import bench  # noqa: E402

SHARE = 8192


def start(runtime, model, cpus, work):
    conf = json.loads((REPO / "ops/models/models.json").read_text())
    spec = conf["bots"]["lena"]
    spec.pop("draft")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        spec["port"] = s.getsockname()[1]
    spec.update(model={"path": model}, cpus=cpus, threads=len(bench.mag_hw.cpulist(cpus)), numa=0, ctx=SHARE * spec["slots"], ctx_per_slot=SHARE,
                args=spec["args"] + ["--no-warmup"])
    plan = {"model": {"backend": "cpu", "devices": [], "ctx_per_slot": SHARE}}
    server = bench.Server(spec, conf, argparse.Namespace(runtime=runtime), work, plan)
    server.start(120)
    return server


def raised(model, work):
    """The model with room for the test's contexts."""
    data, key = bytearray(pathlib.Path(model).read_bytes()), b"nemotron_h_moe.context_length"
    struct.pack_into("<I", data, data.index(key) + len(key) + 4, 1048576)
    out = pathlib.Path(work) / "model.gguf"
    out.write_bytes(data)
    return str(out)


def ask(server, slot, prompt, n=16):
    return bench.generate(server.port, slot, prompt, n, 300)


def main(runtime, model, cpus="28-41"):
    done = []

    def ok(name, good, text=""):
        done.append(good)
        print(f"{'ok  ' if good else 'FAIL'} {name}{': ' + str(text) if text else ''}")
    with tempfile.TemporaryDirectory(prefix="mag-slots-") as work, tempfile.TemporaryDirectory(prefix="mag-slots-") as second:
        model = raised(model, second)
        server = start(runtime, model, cpus, work)
        try:
            port = server.port
            slots = bench.call(port, "GET", "/slots")
            ok("vier Plätze mit eigenem Anteil", [s["n_ctx"] for s in slots] == [SHARE] * 4, [s["n_ctx"] for s in slots])
            prompts = [bench.filled(port, 3000, seed) for seed in range(4)]

            # Four at once: each reads its own and keeps it.
            answers = [None] * 4

            def one(i):
                answers[i] = ask(server, i, prompts[i])
            threads = [threading.Thread(target=one, args=(i,)) for i in range(4)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            ok("vier Bots zugleich", all(a and a["read"] == 3000 and a["wrote"] == 16 for a in answers))
            again = [ask(server, i, prompts[i] + [7, 8, 9]) for i in range(4)]
            ok("jeder findet sein eigenes Gedächtnis", all(a["cached"] >= 2990 for a in again), [a["cached"] for a in again])

            # A bot whose share is full is refused; it neither shrinks nor takes from the others.
            try:
                ask(server, 3, bench.filled(port, SHARE + 100, 9))
                ok("mehr als der eigene Anteil wird abgelehnt", False, "angenommen")
            except RuntimeError as e:
                ok("mehr als der eigene Anteil wird abgelehnt", "HTTP 400" in str(e), str(e)[:90])
            ok("die anderen behalten alles", all(ask(server, i, prompts[i] + [7, 8, 9])["cached"] >= 2990 for i in range(3)))
            full = [bench.filled(port, SHARE - 64, 20 + i) for i in range(4)]
            got = [ask(server, i, p) for i, p in enumerate(full)]
            kept = [ask(server, i, p + [5]) for i, p in enumerate(full)]
            ok("alle vier Anteile zugleich voll", all(g["read"] >= SHARE - 128 for g in got) and all(k["cached"] >= SHARE - 80 for k in kept),
               [k["cached"] for k in kept])

            # Stop of one bot while another writes.
            other = {}

            def writes():
                other.update(ask(server, 0, prompts[0], 400))
            t = threading.Thread(target=writes)
            t.start()
            time.sleep(0.1)
            seconds = bench.stop_latency(port, 1, prompts[1], 60)
            t.join()
            ok("Stop eines Bots lässt den anderen schreiben", other.get("wrote") == 400, f"frei nach {seconds * 1000:.0f} ms")
            ok("der gestoppte antwortet danach", ask(server, 1, prompts[1] + [3], 8)["wrote"] == 8)

            # The saved system prefix: save, erase, restore, go on from it.
            prefix = prompts[2][:2000]
            ask(server, 2, prefix, 1)
            saved = bench.call(port, "POST", "/slots/2?action=save", {"filename": "prefix.bin"})
            bench.call(port, "POST", "/slots/2?action=erase", {})
            cold = ask(server, 2, prompts[3][:500], 1)
            restored = bench.call(port, "POST", "/slots/2?action=restore", {"filename": "prefix.bin"})
            warm = ask(server, 2, prefix + prompts[2][2000:2500], 4)
            ok("gesicherter Anfang kommt zurück", cold["cached"] == 0 and restored["n_restored"] == saved["n_saved"] and warm["cached"] >= 1990,
               f"{warm['cached']} übernommen, {warm['read']} gelesen")

            # The log's tail changed: back to a checkpoint, not to the start.
            log = bench.filled(port, 6000, 5)
            ask(server, 3, log, 4)
            back = ask(server, 3, log[:5600] + [11, 12, 13] * 50, 4)
            ok("geändertes Ende: weiter ab einem Haltepunkt", back["cached"] > 0, f"{back['cached']} übernommen, {back['read']} gelesen")
            state = pathlib.Path(work) / "state/slots/lena/prefix.bin"
            kept_file = state.read_bytes()
        finally:
            began = time.monotonic()
            server.stop()
        ok("beendet sich auf SIGTERM", server.proc.returncode in (0, -15), f"{time.monotonic() - began:.1f} s, Ergebnis {server.proc.returncode}")

        server = start(runtime, model, cpus, second)
        try:
            (pathlib.Path(second) / "state/slots/lena/prefix.bin").write_bytes(kept_file)
            bench.call(server.port, "POST", "/slots/0?action=restore", {"filename": "prefix.bin"})
            warm = ask(server, 0, prefix + [4, 5], 4)
            ok("nach einem Neustart aus der Datei weiter", warm["cached"] >= 1990, f"{warm['cached']} übernommen")
        finally:
            server.stop()
    print(f"{sum(done)} von {len(done)} bestanden (echter llama-server, Zufallsmodell)")
    return 0 if all(done) else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
