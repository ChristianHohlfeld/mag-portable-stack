#!/usr/bin/env python3
"""A suggestion for what happens in a video: director.py <folder>.

The folder holds ask.json ({"mode": "continue" | "picture" | "words",
"seconds", "use", "earlier": [the directions of the parts so far],
"instead": the direction another version is wanted of, "wish": what the owner
wrote already}) and, except for words, the file `input` (the video so far, or the picture). The answer is
idea.json ({"text"}), German, for the owner to change before anything starts.

Qwen3-VL-4B (Apache-2.0, ops/video/h3/fetch-director.sh) looks at the last
pictures and invents in English, which it does best, in fixed fields so that
it stays with what is there; then it puts the text into German. What is
spoken stands in straight quotation marks ("…"), which is how H3 knows it (h3gen.py):
the marks are set here, never by the model, and an answer with speech
anywhere else is not taken. A server of
its own on the worker's CPU cores for these seconds: never the graphics card,
never the chat's model."""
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

WEIGHTS = Path(os.environ.get("MAG_IDOL_BASE", os.path.expanduser("~/idol-mi50"))) / "weights/director"
RUNTIME = Path("/usr/local/lib/mag-models/models.json")

RULES = """You direct short AI videos and decide what happens next: concrete, visible, lively, plain words.
Fill in the fields in order, all in English, proper names unchanged:
- characters: who is there, each with ONE visible difference that tells them apart, such as size, colour or clothes.
%s- now: what is happening at the start.
- action: what happens in the next %d seconds, %s, present tense. Only what can be seen: movements and expressions of the characters above, in the same place, one after the other, with a clear new turn. Nobody speaks here and no words are quoted: speech belongs in line alone. Never mention picture, video, camera, screen, scene or cut.
- speaker: which character speaks, named as above. Empty if nobody does.
- line: the words spoken, at most ten, fitting the mood. Empty if nobody speaks.
- sounds: the one or two sounds that would really be heard with these very movements in this place, from this list: %s."""
# A video that goes on is one story, however many parts it has.
STORY = """- story: what the story is about so far and what is still open in it, in one sentence.
- turn: the one new thing that happens now because of that and changes the story: a discovery, a decision, an arrival, a mishap, an answer to what is open. It can be seen and it has a result. Never just another look or gesture.
"""
# Without a picture the text alone says who and what is to be seen.
SCENE = """- scene: one sentence for somebody who sees no picture: who is there and how they look, where it is and in what light. Nobody speaks here.
"""
# Asked for just any idea a small model has always the same one: chance says who and where.
WHO = ("an old fisherman", "two children", "a clumsy robot", "a curious fox", "a baker", "a cat and a small dog", "a young astronaut", "a grandmother",
       "a street musician", "a tiny dragon", "a postwoman", "an owl", "a knight", "a penguin", "a gardener", "a chess player")
WHERE = ("on a stormy pier", "in a snowy forest", "in a night train", "on a roof above the city", "in a small kitchen", "at a lively market", "in an old library",
         "on a beach at sunset", "in a workshop", "on a mountain meadow", "in a rainy street at night", "in a greenhouse", "at a bus stop in the fog", "on a sailing boat")
ONWARD = """
The video goes on with the same story: the same characters, called just as in the directions (a woman stays a woman, a dog with a name keeps it), the same place, look and mood. The first sentence of the action names who acts and does the whole turn, starting from the last frame; the next one shows what comes of it. Hands, bodies and things really move, never "as if" and never "seems"; nothing that already happened happens again, and nothing in it contradicts what was told or shown before."""
FIELDS = {"characters": 200, "now": 200, "action": 380, "speaker": 50, "line": 90}
# A small model writes comic-book noises ("Thwack") and leaves them in English; from a list they are right.
SOUNDS = {"footsteps": "Schritte", "running steps": "schnelle Schritte", "a dull thud": "ein dumpfer Schlag", "a crash": "ein Krachen",
          "rustling": "Rascheln", "creaking": "Knarren", "scratching": "Kratzen", "clinking glass": "Gläserklirren", "a door": "eine Tür",
          "laughter": "Lachen", "giggling": "Kichern", "a sigh": "ein Seufzen", "heavy breathing": "schweres Atmen", "a gasp": "ein Aufkeuchen",
          "a scream": "ein Schrei", "murmuring": "Gemurmel", "applause": "Applaus", "humming": "Summen", "crying": "Weinen", "sniffing": "Schnuppern",
          "growling": "Knurren", "hissing": "Fauchen", "meowing": "Miauen", "purring": "Schnurren", "barking": "Bellen", "birdsong": "Vogelgezwitscher",
          "wing beats": "Flügelschlagen", "hooves": "Hufgetrappel", "wind": "Wind", "rain": "Regen", "thunder": "Donner", "splashing water": "Plätschern",
          "waves": "Wellenrauschen", "crackling fire": "Knistern von Feuer", "crunching snow": "knirschender Schnee", "an engine": "ein Motor",
          "traffic": "Straßenlärm", "a siren": "eine Sirene", "a machine": "Maschinengeräusche", "a bell": "eine Glocke", "a whoosh": "ein Rauschen"}

TRANSLATE = """You translate stage directions from English into flawless, natural German, the way a German scriptwriter writes them. Present tense, short main sentences, correct articles and capital letters for nouns. Keep the layout and the straight marks "" exactly. Spoken words become casual spoken German. Leave no English word. Answer with the German text only."""
EXAMPLE = ("The old man puts down his cup and stands up. He points at the door.\n"
           'The old man says: "You better leave now, buddy."',
           "Der alte Mann stellt seine Tasse ab und steht auf. Er zeigt auf die Tür.\n"
           'Der alte Mann sagt: "Du gehst jetzt besser, Freundchen."')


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
        told = "%d pictures from one video in order: the first shows how it began, the last one is its very last frame, where the new part begins.\n" % count
        if earlier:
            told += "These were the directions for it, all of this ALREADY happened:\n" + "\n".join("%d. %s" % (i, t) for i, t in enumerate(earlier, 1)) + "\n"
        told += "\nThe video goes on right after the last frame, without a cut. What happens next in this story? Do not repeat what already happened."
    elif mode == "picture":
        told = ("The picture shows who or what the video is about." if asked.get("use") == "ref" else
                "The picture is the first frame of a video.") + " What happens in the video?"
    elif instead or wish:
        told = "There is no picture; the text below says who and what is there."
    else:
        told = "There is no picture. Invent a short video about %s %s: a small surprising moment." % (random.choice(WHO), random.choice(WHERE))
    if instead:
        told += ("\n\nThis direction was already filmed and did not turn out well:\n" + instead +
                 "\nWrite another version of the same idea: same characters, mood and spoken words, told more clearly and with other actions.")
    if wish:
        told += ("\n\nThis is what the owner wants to see:\n" + wish +
                 "\nWork out exactly this: everyone, everything and every event in it stays; add only what makes it concrete and visible.")
        if own_speech(wish):   # else the model paints the words on a wall
            told += " The words in marks are spoken aloud by the one named there: they belong in line, and are never written or shown anywhere."
    return told


MARKS = "„“”‟\"»«‚‘‹›"   # all are read; what is written has straight ones only
SPOKEN = re.compile("[%s]([^%s\n]+)[%s]" % (MARKS, MARKS, MARKS))
# Speech where only what is seen belongs: a verb of speaking, or words in marks (an apostrophe is none).
TALK = re.compile(r"\b(say|speak|talk|tell|shout|yell|scream|whisper|ask|repl(?:y|ie)|answer|mutter|murmur|mumble|exclaim|announce|declare|call|cr(?:y|ie)|"
                  r"greet|warn|beg|demand|joke|taunt|tease|quip|retort|respond|utter|sing)(s|es|d|ed|ing)?\b|\b(said|told|spoke|sang)\b|"
                  r"[„“”\"»«:]|(?<!\w)['‘’]\w[^'’]*['’](?!\w)", re.I)
SAGT = re.compile(r"\b(sag|ruf|flüster|schrei|frag|antworte|sprich|sprech|red|murmel|erwider|sing)(t|et|en)\b|[:„“”\"»«‚‘‹›]", re.I)


# Nothing happens in it: a small model likes to write what something looks "as if".
VAGUE = re.compile(r"\b(as (if|though)|seem(s|ing)?|appears? to|als ob|als würde|scheint)\b", re.I)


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


def fields(idea, own):
    """(action, speaker, line) in English. Whatever is spoken is in `line`,
    and a line has a speaker. A small model writes "none" where a field stays empty."""
    said = {k: bare(idea.get(k, "")) for k in ("speaker", "line")}
    for k in said:
        if re.fullmatch(r"(?i)(none|nobody|no one|no-one|n/?a|empty|silence|nothing|\W*)\.?", said[k]):
            said[k] = ""
    kept = []
    for one in sentences(re.sub(r"\s+", " ", str(idea.get("action", "")))):
        if TALK.search(one):
            break                       # what follows may still be speech
        kept.append(one[0].upper() + one[1:])
    action = " ".join(kept)
    if action and action[-1] not in ".!?…":
        action += "."
    line = own or said["line"]
    speaker = re.sub(r"\s*(says?)?\s*:?\s*$", "", said["speaker"]) if line else ""
    if line and not speaker:
        speaker = "a voice"
    if speaker and not re.match(r"(?i)(the|a|an|his|her|their) ", speaker):
        speaker = "the " + speaker
    return action, speaker[:1].upper() + speaker[1:], line


def in_german(action, speaker, line, own, translate):
    """The direction in German. Translated as one text, so that names agree;
    where its one spoken line does not come back in its marks, part by part."""
    def seen(text):
        kept = [one if one[-1] in ".!?…" else one + "." for one in sentences(bare(text)) if not SAGT.search(one)]
        return " ".join(kept)
    if not line:
        return seen(translate(action))
    german = translate('%s\n%s says: "%s"' % (action, speaker, line)).strip()
    found = list(SPOKEN.finditer(german))
    who = re.search(r"(?:^|\n|[.!?…]\s+)([^\n.!?…:%s]{2,80}?)\s+sagt\s*[:,]?\s*$" % MARKS, german[:found[0].start()]) if len(found) == 1 else None
    if who and not re.sub(r"[\s.%s]" % MARKS, "", german[found[0].end():]):
        action, speaker, line = seen(german[:who.start(1)]), who.group(1), bare(found[0].group(1))
    else:
        named = re.match(r"\s*([^\n.!?…:%s]{2,80}?)\s+sagt\b" % MARKS, translate(speaker + " says:"))
        action, speaker, line = seen(translate(action)), named.group(1) if named else "Eine Stimme", bare(translate(line))
    line = own or line
    if not action or not line:
        return ""
    return '%s %s sagt: "%s"' % (action, speaker, line)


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
    texts = {**({"story": 260, "turn": 200} if going_on else {"scene": 240} if from_words else {}), **FIELDS}
    schema = {"type": "object", "properties": {k: {"type": "string", "maxLength": n} for k, n in texts.items()},
              "required": [*texts, "sounds"], "additionalProperties": False}
    schema["properties"]["sounds"] = {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string", "enum": list(SOUNDS)}}
    rules = RULES % (STORY if going_on else SCENE if from_words else "", seconds, "two short sentences" if seconds == 5 else "three or four short sentences", ", ".join(SOUNDS)) + (ONWARD if going_on else "")

    def translate(text):
        return ask([{"role": "system", "content": TRANSLATE}, {"role": "user", "content": EXAMPLE[0]},
                    {"role": "assistant", "content": EXAMPLE[1]}, {"role": "user", "content": text}], 400, temperature=0)
    own = own_speech(asked.get("instead", "")) or own_speech(asked.get("wish", ""))
    for _ in range(3):   # speech outside its field, or nothing that happens: another idea; the last one stays, without such speech
        idea = json.loads(ask(
            [{"role": "system", "content": rules},
             {"role": "user", "content": content + [{"type": "text", "text": question(asked, count)}]}],
            500, temperature=0.8, top_p=0.9, seed=int.from_bytes(os.urandom(3), "big"),
            response_format={"type": "json_schema", "json_schema": {"name": "direction", "strict": True, "schema": schema}}))
        action = str(idea.get("action", ""))
        scene = str(idea.get("scene", "")).strip()
        shown = bool(TALK.search(scene))   # words on a sign or speech: such a scene is left out
        if scene and not shown:
            action = idea["action"] = scene + ("" if scene[-1] in ".!?…" else ".") + " " + action
        if not shown and not TALK.search(action) and not (going_on and VAGUE.search(action)):
            break
    action, speaker, line = fields(idea, own)
    text = in_german(action, speaker, line, own, translate) if action else ""
    heard = list(dict.fromkeys(SOUNDS[one] for one in idea.get("sounds", []) if one in SOUNDS))
    if text and heard:
        text += " Geräusche: " + ", ".join(heard) + "."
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
                             "-c", "8192", "-t", "16", "-np", "1", "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
