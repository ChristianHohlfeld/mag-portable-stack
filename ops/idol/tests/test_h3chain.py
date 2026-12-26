#!/usr/bin/env python3
"""A video that goes on and on (h3gen.py: facts, prepared, join), with real
ffmpeg and made-up clips: every part flashes and beeps once at the same moment.
In a chain of many parts each flash and its beep still come together, no frame
is lost, and what a phone or a browser records is taken as well."""
import json
import array
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import h3gen  # noqa: E402

FPS = h3gen.FPS


def ffmpeg(*command):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, command)], check=True)


def clip(path, frames=48, size="320x192", rate=FPS, sound=True, more=()):
    """`frames` black pictures; from frame 24 on for a sixth of a second white and a tone."""
    at, end = 24 / FPS, 28 / FPS
    ffmpeg("-f", "lavfi", "-i", "color=black:s=%s:r=%s:d=%f,drawbox=color=white:t=fill:enable='between(t,%f,%f)'" % (size, rate, frames / FPS, at - .001, end - .021),
           *(["-f", "lavfi", "-i", "sine=f=880:r=48000:d=%f,volume='between(t,%f,%f)':eval=frame" % (frames / FPS, at, end)] if sound else []),
           *more, path)
    return path


def flashes(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=2:2,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    light = [raw[i] > 128 for i in range(0, len(raw), 4)]
    return len(light), [i / FPS for i in range(1, len(light)) if light[i] and not light[i - 1]]


def beeps(path):
    pcm = array.array("h", subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], capture_output=True, check=True).stdout)
    loud = [max(map(abs, pcm[i:i + 40])) > 1500 for i in range(0, len(pcm) - 40, 40)]
    found, quiet = [], 99
    for i, on in enumerate(loud):
        if on and quiet > 20:
            found.append(i * 0.005)
        quiet = 0 if on else quiet + 1
    return len(pcm) / 8000, found


def main():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("skipped: no ffmpeg")
        return
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="h3chain-"))
    try:
        part = clip(tmp / "part.webm", more=["-c:v", "libvpx", "-b:v", "1M", "-c:a", "libopus"])
        whole, parts = clip(tmp / "0.mp4", more=["-pix_fmt", "yuv420p"]), 9
        assert h3gen.facts(whole)["plain"]
        for i in range(1, parts):
            assert h3gen.join(whole, part, tmp / ("%d.mp4" % i))
            whole = tmp / ("%d.mp4" % i)
            assert h3gen.facts(whole)["plain"], "what was joined goes on without a conversion"
        frames, seen = flashes(whole)
        length, heard = beeps(whole)
        assert frames == 48 + (parts - 1) * 47, frames
        assert len(seen) == len(heard) == parts, (seen, heard)
        assert max(abs(a - b) for a, b in zip(seen, heard)) < 0.05, list(zip(seen, heard))
        assert abs(length - frames / FPS) < 0.05, (length, frames / FPS)

        # What a phone or a browser writes: other rates, sizes, codecs, turned, without sound.
        others = {"webm": dict(more=["-c:v", "libvpx", "-b:v", "1M", "-c:a", "libopus"], rate=30, size="642x360"),
                  "mute.mp4": dict(sound=False, rate=30, more=["-pix_fmt", "yuv420p"]),
                  "large.mkv": dict(size="1920x1080", more=["-pix_fmt", "yuv444p"]),
                  "avi": dict(more=["-c:v", "mpeg4", "-c:a", "mp3"])}
        for name, how in others.items():
            job = tmp / name.replace(".", "-")
            job.mkdir()
            made = clip(tmp / ("up." + name), **how)
            made.rename(job / "prev.mp4")   # the worker keeps every video under this name
            ready = h3gen.prepared(job)
            known = h3gen.facts(ready)
            assert known["plain"] and max(known["width"], known["height"]) <= h3gen.LONG_SIDE, (name, known)
            assert h3gen.prepared(job) == ready
            assert h3gen.join(ready, part, job / "video.mp4")
            frames, seen = flashes(job / "video.mp4")
            assert len(seen) == 2 and abs(frames - 95) <= 2, (name, frames, seen)
            heard = beeps(job / "video.mp4")[1]
            assert len(heard) == (2 if how.get("sound", True) else 1) and abs(heard[-1] - seen[-1]) < 0.06, (name, seen, heard)
        turned = tmp / "turned"
        turned.mkdir()
        ffmpeg("-display_rotation", "90", "-i", clip(tmp / "flat.mp4", more=["-pix_fmt", "yuv420p"]), "-c", "copy", turned / "prev.mp4")
        known = h3gen.facts(h3gen.prepared(turned))
        assert (known["width"], known["height"]) == (192, 320), "a video held upright stays upright"
        # Not a video, or a list that names other files: refused.
        for name, words in {"text": "kein Video", "list": "#EXTM3U\n#EXTINF:1,\n%s\n" % whole, "concat": "ffconcat version 1.0\nfile '%s'\n" % whole}.items():
            job = tmp / name
            job.mkdir()
            (job / "prev.mp4").write_text(words)
            assert h3gen.prepared(job) is None, name
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # The words of a part that goes on: one shot, whoever wrote them; the first part has none of it.
    for words in ("Er winkt.", "integrated_multimodal_description: [Shot 1] He waves.\n\noverall_soundscape: Wind.\n\nnon_diegetic_music: N/A"):
        text = h3gen.context(words, True, True)
        assert text.count(h3gen.GOES_ON) == 1 and "[Shot 1] " + h3gen.GOES_ON in text and text.startswith(h3gen.FIRST_FRAME), text
        assert h3gen.GOES_ON not in h3gen.context(words, True, False)
    # Who is out of the last frame looks as told when they come back; the small model only finds the
    # phrases, and what is not told (or is a whole sentence, a name, or spoken) is not taken.
    story = ["Eine Frau mit roten Locken geht mit ihrem kleinen weißen Hund Bruno zum Meer. Ein Schiff fährt vorbei.", "Sie ruft: „Mein blauer Hut!“"]
    english = {"eine Frau mit roten Locken": "a woman with red curls", "ihr kleiner weißer Hund Bruno": "her small white dog Bruno"}

    def small(found, translated=None):
        def ask(rules, words, **more):
            return json.dumps({"phrases": found}) if more else translated or "\n".join(english[one] for one in words[-1].splitlines())
        return ask
    seen = h3gen.looks(story, "Bruno bellt.", small([*english, "eine große Frau mit Schürze", "Ein Schiff fährt vorbei", "Bruno", "„Mein blauer Hut!“"]))
    assert seen.endswith("before: a woman with red curls; her small white dog Bruno."), seen
    text = h3gen.context("Bruno bellt.", True, True, seen)
    assert h3gen.GOES_ON + " " + seen in text, text
    assert h3gen.looks(story, "Bruno bellt.", small([])) == "" == h3gen.looks(story, "Bruno bellt.", lambda *_, **__: "kein JSON")
    assert h3gen.looks(story, "Bruno bellt.", small([*english], "a woman\nand much\nmore")) == ""
    # However speech is marked, H3 gets it as speech, word for word, and no other mark than a straight one.
    for said in ('"Na, du?"', "„Na, du?“", "„Na, du?”", '„Na, du?"', "“Na, du?”", "»Na, du?«", "«Na, du?»"):
        for text in (h3gen.context("Er winkt und sagt: %s Dann geht er." % said, True, True), h3gen.dialogue("Er winkt und sagt: %s Dann geht er." % said)):
            assert "sagt (S1): <d>[German] Na, du?</d> Dann geht er." in text and not re.search("[„“”‟«»]", text), (said, text)
        assert h3gen.straight(said) == '"Na, du?"' and h3gen.spoken_lines("Er sagt: " + said) == ["Na, du?"], said
    assert "„" not in h3gen.REWRITE_RULES
    # What the small model or a bot wrote in H3's form keeps its words and gets the form right.
    for said in ('<d>"Komm, wir gehen!"</d>', '<d>„Komm, wir gehen!“</d>', '"<d>[German] Komm, wir gehen!</d>"', "<d> [German]  »Komm, wir gehen!« </d>", "<d>Komm, wir gehen!</d>"):
        text = h3gen.context("integrated_multimodal_description: [Shot 1] The cat says: %s It runs.\n\noverall_soundscape: Wind.\n\nnon_diegetic_music: N/A" % said, False, False)
        assert "says: <d>[German] Komm, wir gehen!</d> It runs." in text, (said, text)
    assert h3gen.tagged('<d>[English] Come "on"!</d> <d>Look at the sea!</d>') == '<d>[English] Come "on"!</d> <d>[English] Look at the sea!</d>'
    # What was said in an earlier part is no line of the new one.
    assert not h3gen.holds("Er sagt: „Jetzt!“", "integrated_multimodal_description: [Shot 1] He says <d>[German] Damals!</d> <d>[German] Jetzt!</d>\n"
                           "overall_soundscape: x\nnon_diegetic_music: N/A")
    print("ok")


if __name__ == "__main__":
    main()
