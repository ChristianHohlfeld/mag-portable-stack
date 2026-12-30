#!/usr/bin/env python3
"""s23frames: holt alle 2,5 s ein Rohbild von s23fast (:8710/frame) und legt es ab.

Ausgabe (atomar via temp + os.replace):
  ~/s23hid/frames/latest.jpg      neuestes Bild
  ~/s23hid/frames/latest.txt      Zeitstempel HH:MM:SS
  ~/s23hid/frames/frame-0..9.jpg  Ringpuffer der letzten 10 Bilder
Kein Modell, keine Beschreibung. Fehler werden still uebersprungen.
"""
import os
import time
import urllib.request

URL = "http://127.0.0.1:8710/frame"
os.umask(0o077)
OUT = os.path.expanduser("~/s23hid/frames")
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
INTERVAL = 0.067
RING = 10


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def main():
    n = 0
    while True:
        t0 = time.monotonic()
        try:
            os.makedirs(OUT, mode=0o700, exist_ok=True)
            with HTTP.open(URL, timeout=4) as r:
                data = r.read()
            if len(data) > 100 and data[:2] == b"\xff\xd8":
                write_atomic(os.path.join(OUT, f"frame-{n % RING}.jpg"), data)
                write_atomic(os.path.join(OUT, "latest.jpg"), data)
                write_atomic(os.path.join(OUT, "latest.txt"),
                             (time.strftime("%H:%M:%S") + "\n").encode())
                n += 1
        except Exception:
            pass  # nie abstuerzen, Fehler still ueberspringen
        try:
            time.sleep(max(0.0, INTERVAL - (time.monotonic() - t0)))
        except Exception:
            pass


if __name__ == "__main__":
    main()
