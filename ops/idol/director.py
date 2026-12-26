#!/usr/bin/env python3
"""A suggestion for what happens in a video: director.py <folder>.

The folder holds ask.json ({"mode": "continue" | "picture" | "words",
"seconds", "use", "earlier": [the directions of the parts so far],
"instead": the direction another version is wanted of, "wish": what the owner
wrote already}) and, except for words, the file `input` (the video so far, or the picture). The answer is
idea.json ({"text"}), German, for the owner to change before anything starts.

Gemma 4 26B-A4B (Apache-2.0, ops/video/h3/fetch-director.sh) looks at the last
pictures and writes at once in German, in fixed fields so that it stays with
what is there: the place and light, what happens, the camera, what is spoken,
what is heard. What is spoken stands in straight quotation marks ("…"), which
is how H3 knows it (h3gen.py): the marks are set here, never by the model, and
an answer with speech anywhere else is not taken. A server of its own on the
worker's CPU cores for these seconds: never the graphics card, never the
chat's model."""
import base64
import json
import os
import random
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import h3gen

WEIGHTS = Path(os.environ.get("MAG_IDOL_BASE", os.path.expanduser("~/idol-mi50"))) / "weights/director-gemma4"
RUNTIME = Path("/usr/local/lib/mag-models/models.json")

RULES = """Du bist Regisseur und Drehbuchautor für kurze KI-Videos. Du schreibst filmisch und genau, im Präsens, in schönem, einfachem und fehlerfreiem Deutsch: treffende, gebräuchliche Wörter, kurze Sätze, kein Englisch und kein Fachjargon. Jedes Bild ist konkret: Stoffe, Farben, Licht, Gesichter, Bewegungen, die man wirklich sieht. Starke Verben statt Floskeln, eine überraschende, glaubhafte Wendung statt eines bloßen Blicks oder Blinzelns. Nie „als ob“, keine Gedanken, keine Gerüche, keine Erklärungen.
Fülle die Felder der Reihe nach aus:
%s- handlung: was in den nächsten %d Sekunden geschieht, %s. Ein Vorgang führt zum nächsten: ein Auslöser, die Wendung, ihre sichtbare Folge. Nur so viel, wie in %d Sekunden wirklich passieren kann. Hier spricht niemand, nichts wird zitiert, und Kamera, Linse oder Bild kommen nicht vor.
%s- sprecher: wer von den Figuren spricht, mit Artikel, so genannt wie oben. Leer, wenn niemand spricht.
- satz: was sie wörtlich sagt, höchstens %d Wörter, natürliches gesprochenes Deutsch mit Witz oder Gefühl, passend zum Augenblick. Leer, wenn Schweigen stärker ist oder kein Wesen da ist, das sprechen könnte.
- geräusche: zwei oder drei Geräusche, die bei genau dieser Handlung zu hören sind, je zwei bis fünf Wörter wie in „leises Knistern von Papier“, ohne Musik und ohne Stimmen."""
WHO_IS_THERE = """- figuren: wer oder was auf dem Bild zu sehen ist, jede Figur mit dem, woran man sie erkennt (nur Notizen).
"""
# A video that goes on is one story, however many parts it has.
STORY = WHO_IS_THERE + """- geschichte: worum es bisher geht und was noch offen ist, in einem Satz.
- wendung: das eine Neue, das jetzt deshalb geschieht und die Geschichte verändert: eine Entdeckung, eine Entscheidung, eine Ankunft, ein Missgeschick, eine Antwort auf das Offene. Man kann es sehen, und es hat Folgen.
"""
# Without a picture the text alone says who and what is to be seen.
SCENE = """- szene: zwei Sätze für jemanden, der kein Bild sieht. Der erste stellt die Hauptfigur vor: wer sie ist, wie sie aussieht (Alter, Gesicht oder Fell, Kleidung, Farben) und wo sie gerade was tut. Der zweite zeigt den Ort und sein Licht. Hier spricht niemand.
"""
# A part that goes on keeps the camera it has (h3gen.GOES_ON).
CAMERA = """- kamera: ein kurzer Satz, wie die Kamera das zeigt, eine einzige ruhige Bewegung oder Einstellung ohne Schnitt, und was sie zuletzt zeigt. Er beginnt mit „Die Kamera“.
"""
# Asked for just any idea a model has always the same one: chance says who, where and in what mood.
WHO = ("ein alter Fischer", "zwei Kinder", "ein tollpatschiger Roboter", "ein neugieriger Fuchs", "eine Bäckerin", "eine Katze und ein kleiner Hund", "eine junge Astronautin",
       "eine Großmutter", "ein Straßenmusiker", "ein winziger Drache", "eine Postbotin", "eine Eule", "ein Ritter", "ein Pinguin", "ein Gärtner", "eine Schachspielerin")
WHERE = ("auf einem stürmischen Pier", "in einem verschneiten Wald", "in einem Nachtzug", "auf einem Dach über der Stadt", "in einer kleinen Küche", "auf einem belebten Markt",
         "in einer alten Bibliothek", "am Strand bei Sonnenuntergang", "in einer Werkstatt", "auf einer Bergwiese", "nachts in einer verregneten Straße", "in einem Gewächshaus",
         "im Nebel an einer Bushaltestelle", "auf einem Segelboot")
MOOD = ("komisch", "geheimnisvoll", "rührend", "abenteuerlich", "märchenhaft", "spannend")
ONWARD = """
Das Video geht mit derselben Geschichte weiter: dieselben Figuren, genauso genannt wie in den bisherigen Anweisungen (eine Frau bleibt eine Frau, ein Hund mit Namen behält ihn), derselbe Ort, dasselbe Aussehen, dieselbe Stimmung. Der erste Satz der Handlung nennt, wer handelt, und vollzieht die ganze Wendung, vom letzten Bild aus; der nächste zeigt, was daraus folgt. Hände, Körper und Dinge bewegen sich wirklich; nichts, was schon geschah, geschieht noch einmal, und nichts widerspricht dem Bisherigen."""

PROOF = """Du bist Korrektor. Du verbesserst nur, was im Deutschen falsch ist: Rechtschreibung, Grammatik, Fall und Artikel, Wörter, die es nicht gibt, und Wörter, die nicht passen. Alles andere bleibt Wort für Wort, auch die Zeilen. Antworte nur mit dem verbesserten Text."""


def fail(text):
    print("MAG-ERROR " + text, flush=True)
    sys.exit(2)


READ = [h3gen.READ[0], h3gen.READ[1] + ",image2,png_pipe,jpeg_pipe,webp_pipe"]


def still(source, target, *seek):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *seek, *READ, "-i", str(source), "-vsync", "0", "-update", "1",
                    "-frames:v", "100" if "-sseof" in seek else "1", "-vf", "scale='min(640,iw)':-2", str(target)],
                   stdout=subprocess.DEVNULL, timeout=60)
    return target if target.is_file() else None


def pictures(folder, mode):
    """The picture, or five of the video: how it began, three of its last
    seconds and its very last frame."""
    source = folder / "input"
    if mode == "words":
        return []
    if mode == "picture":
        return [p for p in [still(source, folder / "p.jpg")] if p]
    probe = subprocess.run(["ffprobe", "-v", "error", *h3gen.READ, "-show_entries", "format=duration", "-of", "csv=p=0", str(source)],
                           capture_output=True, text=True, timeout=60)
    try:
        length = float(probe.stdout.strip())
    except ValueError:   # a recording that does not say how long it is: read it through once
        whole = folder / "whole.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", *h3gen.READ, "-i", str(source), "-an", "-vf", "scale='min(640,iw)':-2", "-r", "24", str(whole)],
                       stdout=subprocess.DEVNULL, timeout=300)
        source, length = whole, ((h3gen.facts(whole) or {}).get("frames") or 0) / 24
        if not length:
            return []
    span = min(length, 8.0)
    found = [still(source, folder / ("f%d.jpg" % i), "-ss", "%.2f" % (length - span + span * i / 3)) for i in range(3)]
    last = still(source, folder / "last.jpg", "-sseof", "-1")
    began = still(source, folder / "began.jpg") if length > span else None
    return [p for p in [began, *found] if p] + [last] if last else []


def question(asked, count):
    mode, earlier, instead = asked["mode"], [h3gen.straight(one) for one in asked.get("earlier", [])], h3gen.straight(asked.get("instead", ""))
    wish = h3gen.straight(asked.get("wish", ""))
    if mode == "continue":
        told = "%d Bilder aus einem Video in ihrer Reihenfolge: das erste zeigt, wie es begann, das letzte ist sein allerletztes Bild, dort beginnt der neue Teil.\n" % count
        if earlier:
            told += "Das waren die Anweisungen dafür, all das ist SCHON geschehen:\n" + "\n".join("%d. %s" % (i, t) for i, t in enumerate(earlier, 1)) + "\n"
        told += "\nDas Video geht direkt nach dem letzten Bild ohne Schnitt weiter. Was geschieht als Nächstes in dieser Geschichte? Wiederhole nichts, was schon geschah."
    elif mode == "picture":
        told = ("Das Bild zeigt, um wen oder was es im Video geht." if asked.get("use") == "ref" else
                "Das Bild ist das erste Bild eines Videos.") + " Was geschieht in dem Video? Bleib bei dem, was wirklich zu sehen ist, und lass daraus etwas entstehen, das man nicht erwartet."
    elif instead or wish:
        told = "Es gibt kein Bild; der Text unten sagt, wer und was da ist."
    else:
        told = "Es gibt kein Bild. Erfinde ein kurzes Video: %s %s, die Stimmung ist %s. Ein kleiner Moment mit einer Überraschung." % (
            random.choice(WHO), random.choice(WHERE), random.choice(MOOD))
    if instead:
        told += ("\n\nDiese Anweisung wurde schon verfilmt und ist nicht gut geworden:\n" + instead +
                 "\nSchreibe eine andere Fassung derselben Idee: dieselben Figuren, dieselbe Stimmung und dieselben gesprochenen Worte, klarer erzählt und mit anderen Bewegungen.")
    if wish:
        told += ("\n\nDas möchte der Besitzer sehen:\n" + wish +
                 "\nArbeite genau das aus: Jeder, alles und jedes Ereignis darin bleibt und heißt so wie dort; ergänze nur, was es anschaulich und lebendig macht.")
        if own_speech(wish):   # else the model paints the words on a wall
            told += " Die Worte in Anführungszeichen spricht der, der dort genannt ist: sie gehören in satz und stehen nirgends geschrieben."
    return told


MARKS = "„“”‟\"»«‚‘‹›"   # all are read; what is written has straight ones only
SPOKEN = re.compile("[%s]([^%s\n]+)[%s]" % (MARKS, MARKS, MARKS))
# Speech where only what is seen belongs: a verb of speaking, a colon, or words in marks (an apostrophe is none).
SAGT = re.compile(r"\b(sag|ruf|flüster|schrei|frag|antworte|sprich|sprech|red|murmel|erwider|sing)(t|et|en)\b|[:„“”\"»«‚‘‹›]|(?<!\w)['’]\w[^'’]*['’](?!\w)", re.I)
# Nothing happens in it: only what something looks "as if".
VAGUE = re.compile(r"\bals (ob|würden?|wären?|hätten?)\b", re.I)


def sentences(text):
    return [one for one in re.split(r"(?<=[.!?…])\s+", text.strip()) if one]


def bare(text):
    """Words without any quotation mark around or in them; apostrophes stay."""
    text = re.sub("[%s]" % re.escape(MARKS), "", re.sub(r"(?<=\w)‘(?=\w)", "’", re.sub(r"\s+", " ", str(text))))
    return re.sub(r"^['’\s]+(?=\w)|(?<=[.!?…,])['’\s]+$", "", text).strip()


def own_speech(text):
    """What is spoken in a text of the owner or the bot, word for word: the first line of it, or ""."""
    found = re.search(r"<d>\s*(?:\[[^\]]*\])?\s*(.*?)\s*</d>", text, re.S) or SPOKEN.search(text)
    if not found:
        found = next((m for m in h3gen.SAYS.finditer(text) if m.group(2)), None)
        return bare(found.group(3)) if found else ""
    return bare(found.group(1))


def seen(text):
    """The sentences of a field up to where somebody speaks, each a whole one:
    a field that ran into its limit loses the sentence it was cut in."""
    kept = []
    for one in sentences(re.sub(r"\s+", " ", str(text))):
        if SAGT.search(one):
            break                       # what follows may still be speech
        kept.append(one[0].upper() + one[1:])
    if kept and kept[-1][-1] not in ".!?…":
        kept[-1:] = [] if len(kept) > 1 else [kept[-1] + "."]
    return " ".join(kept)


def speech(idea, own):
    """(who, words): a line has a speaker, and one that is given (`own`) stays
    word for word. A model writes "niemand" where a field stays empty."""
    said = {k: bare(idea.get(k, "")) for k in ("sprecher", "satz")}
    for k in said:
        if re.fullmatch(r"(?i)(niemand|keiner|leer|kein\w*|nichts|stille|schweigen|none|n/?a|\W*)\.?", said[k]):
            said[k] = ""
    line = own or said["satz"]
    who = re.sub(r"\s+", " ", re.sub(r"[.!?…:]", " ", re.sub(r"\s*\b(sagt|ruft|fragt|flüstert)?\s*:?\s*$", "", said["sprecher"]))).strip()
    who = who or "eine Stimme"
    return (who[0].upper() + who[1:], line) if line else ("", "")


def proofread(rows, ask):
    """The rows with their slips of grammar mended (a wrong case is one in
    three texts at four bits); as they were where the answer is anything but a
    correction."""
    rows = [re.sub(r"\s+", " ", one).strip() for one in rows]
    better = [one.strip() for one in ask([{"role": "system", "content": PROOF}, {"role": "user", "content": "\n".join(one for one in rows if one)}],
                                         900, temperature=0, chat_template_kwargs={"enable_thinking": False}).splitlines() if one.strip()]
    if len(better) != sum(map(bool, rows)):
        return rows
    better = iter(better)
    mended = [next(better) if one else "" for one in rows]
    return [new if abs(len(new) - len(one)) <= 5 + len(one) // 5 and (SAGT.search(one) or not SAGT.search(new)) else one for one, new in zip(rows, mended)]


def heard(sounds):
    """Up to three sounds as they stand in a list; nothing in them that could be read as speech."""
    found = [re.sub(r"[.,;!?…\s]+$", "", bare(one)) for one in sounds if not re.search(r"[:.;]\s", str(one))]
    return list(dict.fromkeys(one for one in found if one and len(one) <= 60 and not SAGT.search(one)))[:3]


def quoted(text):
    """Whether every spoken word of a text stands in "…" (no other mark anywhere) and H3's stage reads just that as speech."""
    lines = re.findall('"([^%s]+)"' % MARKS, text)
    rest = re.sub('[^\\s.!?…"][^.!?…"]* sagt: "[^%s]+"' % MARKS, "", text.split(" Geräusche: ")[0])
    return not SAGT.search(rest) and h3gen.spoken_lines(text) == lines


def write(asked, content, count, ask):
    """The suggestion, or "". `ask` is the model: (messages, limit, **options) -> text."""
    seconds = 10 if int(asked.get("seconds", 5)) >= 10 else 5
    going_on = asked["mode"] == "continue"
    from_words = asked["mode"] == "words"
    texts = {**({"szene": 420} if from_words else {"figuren": 300}), **({"geschichte": 300, "wendung": 250} if going_on else {}),
             "handlung": 420 if seconds == 5 else 700, **({} if going_on else {"kamera": 200}), "sprecher": 60, "satz": 90 if seconds == 5 else 150}
    schema = {"type": "object", "properties": {k: {"type": "string", "maxLength": n} for k, n in texts.items()},
              "required": [*texts, "geräusche"], "additionalProperties": False}
    schema["properties"]["geräusche"] = {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string", "maxLength": 60}}
    rules = h3gen.straight(RULES % (STORY if going_on else SCENE if from_words else WHO_IS_THERE, seconds, "zwei oder drei Sätze" if seconds == 5 else "vier oder fünf Sätze",
                                    seconds, "" if going_on else CAMERA, 10 if seconds == 5 else 18) + (ONWARD if going_on else ""))
    own = own_speech(asked.get("instead", "")) or own_speech(asked.get("wish", ""))
    # min_p: at four bits the rarest words are slips ("knochelweiß"), and chance comes from WHO, WHERE and MOOD.
    for _ in range(3):   # speech outside its field, or nothing that happens: another idea; the last one stays, without such speech
        idea = json.loads(ask(
            [{"role": "system", "content": rules},
             {"role": "user", "content": content + [{"type": "text", "text": question(asked, count)}]}],
            900, temperature=0.7, top_p=0.9, min_p=0.08, seed=int.from_bytes(os.urandom(3), "big"), chat_template_kwargs={"enable_thinking": False},
            response_format={"type": "json_schema", "json_schema": {"name": "regie", "strict": True, "schema": schema}}))
        parts = [str(idea.get(k, "")).strip() for k in ("szene", "handlung", "kamera")]
        if parts[1] and not any(SAGT.search(one) for one in parts) and not VAGUE.search(parts[1]):
            break
    who, line = speech(idea, own)
    scene, action, camera, sounds, said = proofread([*map(seen, parts), ", ".join(heard(idea.get("geräusche", []))), "" if own else line], ask)
    if not action:
        return ""
    line = own or bare(said)
    text = " ".join(one for one in (scene, action, camera, '%s sagt: "%s"' % (who, line) if line else "") if one)
    if sounds:
        text += " Geräusche: " + sounds.rstrip(".") + "."
    return text if quoted(text) else ""


def main():
    folder = Path(sys.argv[1])
    asked = json.loads((folder / "ask.json").read_text())
    try:
        rt = json.loads(RUNTIME.read_text())["runtime"]
        server = Path(rt["dir"]) / rt["rev"] / "bin/llama-server"
    except (OSError, ValueError, KeyError):
        fail("Das Modell für Vorschläge ist nicht eingerichtet.")
    if not (WEIGHTS / ".complete").is_file() or not server.is_file():
        fail("Das Modell für Vorschläge ist nicht eingerichtet.")
    shots = pictures(folder, asked["mode"])
    if not shots and asked["mode"] != "words":
        fail("Die Bilder ließen sich nicht lesen.")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = "http://127.0.0.1:%d" % port

    def ask(messages, limit, **more):
        body = json.dumps({"messages": messages, "max_tokens": limit, **more}).encode()
        req = urllib.request.Request(base + "/v1/chat/completions", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read())["choices"][0]["message"]["content"].strip()

    # Whatever happens, no server stays behind: not after a stop, and not after seven minutes.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    signal.signal(signal.SIGALRM, lambda *_: sys.exit(1))
    signal.alarm(420)
    proc = subprocess.Popen([str(server), "-m", str(WEIGHTS / "model.gguf"), "--mmproj", str(WEIGHTS / "mmproj.gguf"),
                             "--no-mmproj-offload", "--device", "none", "-ngl", "0", "--host", "127.0.0.1", "--port", str(port),
                             "-c", "12288", "-t", "14", "-tb", "28", "-np", "1", "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(240):
            try:
                with urllib.request.urlopen(base + "/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except (OSError, urllib.error.URLError):
                pass
            if proc.poll() is not None:
                fail("Das Modell für Vorschläge ist nicht gestartet.")
            time.sleep(0.5)
        content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()}} for p in shots]
        text = write(asked, content, len(shots), ask)
    except (OSError, ValueError, KeyError, IndexError):
        text = ""
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    if not text:
        fail("Es kam kein brauchbarer Vorschlag heraus.")
    (folder / "idea.json").write_text(json.dumps({"text": text}, ensure_ascii=False))


if __name__ == "__main__":
    main()
