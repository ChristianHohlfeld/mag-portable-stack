#!/usr/bin/env python3
"""S23 Live-Watcher: Frame von s23fast.py (:8710) -> nur bei Bildaenderung ->
lokales Qwen3-VL-4B (:8711, MI50 GPU 2) -> ein deutscher Satz nach ~/s23-vision/s23-live.log.
Ersetzt den alten Claude-basierten ~/s23hid/s23live.py."""
import base64, datetime, io, json, os, re, sys, time, urllib.request
from PIL import Image, ImageChops, ImageStat

FRAME_URL = "http://127.0.0.1:8710/frame"
LLM_URL = "http://127.0.0.1:8711/v1/chat/completions"
os.umask(0o077)
LOG = os.path.expanduser("~/s23-vision/s23-live.log")
INTERVAL = 2.5          # Sekunden zwischen Abfragen
THR = float(os.getenv("S23_THR", "6.0"))  # mittlere Grauwertdifferenz (0..255) wie s23live.py
CROP = (0, 150, 368, 520)  # TV-Ausschnitt wie in s23live.py (Bild 368x800)
METRICS = os.getenv("METRICS") == "1"

http = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def err(msg):
    print(f"{datetime.datetime.now():%H:%M:%S} FEHLER: {msg}", file=sys.stderr, flush=True)


def log_line(text):
    line = f"{datetime.datetime.now():%H:%M:%S} {text}"
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()


def get_frame():
    with http.open(urllib.request.Request(FRAME_URL, headers={"Cache-Control": "no-cache"}), timeout=5) as r:
        b = r.read(4_000_000)
    if not b.startswith(b"\xff\xd8"):
        raise ValueError("kein JPEG")
    return b


def thumb(b):
    im = Image.open(io.BytesIO(b)).convert("L")
    w, h = im.size
    box = CROP if (w, h) == (368, 800) else (0, int(h * 0.19), w, int(h * 0.65))
    return im.crop(box).resize((92, 92))


def prompt(last):
    # Hinweis: Das 4B-Modell antwortet bei rein bedingter Formulierung ("nur wenn ...") praktisch immer NICHTS.
    # Daher zuerst die Aufgabe, dann die eng gefasste NICHTS-Regel.
    return (
        "Das Handy filmt einen Fernseher, auf dem ein Videospiel läuft.\n"
        "Aufgabe: Beschreibe in genau einem kurzen deutschen Satz (max. 15 Wörter), was gerade im Spiel auf dem Fernseher passiert "
        "(Spielzustand, Rätselelement, Aktion der Figur, Dialog oder Menü).\n"
        f"Vorherige Meldung: \"{last}\"\n"
        "Antworte nur dann mit dem Wort NICHTS, wenn kein Spiel auf einem Fernseher zu sehen ist "
        "oder dein Satz inhaltlich dasselbe sagen würde wie die vorherige Meldung."
    )


def ask(b, last):
    payload = {
        "model": "s23-vision",
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b).decode()}},
            {"type": "text", "text": prompt(last)},
        ]}],
        "max_tokens": 48, "temperature": 0.1, "stream": False,
    }
    req = urllib.request.Request(LLM_URL, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with http.open(req, timeout=60) as r:
        res = json.load(r)
    return " ".join((res["choices"][0]["message"].get("content") or "").split())


def is_nothing(s):
    t = s.strip().strip('."\'*„“ ').upper()
    return not t or t.startswith("NICHTS")


def main():
    prev = None
    last = "(noch nichts)"
    while True:
        t0 = time.monotonic()
        try:
            b = get_frame()
            im = thumb(b)
            diff = 255.0 if prev is None else ImageStat.Stat(ImageChops.difference(im, prev)).mean[0]
            if diff >= THR:
                prev = im
                t1 = time.monotonic()
                s = ask(b, last)
                if METRICS:
                    print(f"diff={diff:.1f} latenz={time.monotonic()-t1:.2f}s", file=sys.stderr, flush=True)
                s = re.sub(r"^(Das )?Handy filmt (einen )?Fernseher[^:]*:\s*", "", s)
                if not is_nothing(s) and s != last:
                    last = s
                    log_line(s)
        except Exception as e:  # nie abstuerzen
            err(type(e).__name__)
            time.sleep(2)
        time.sleep(max(0.2, INTERVAL - (time.monotonic() - t0)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
