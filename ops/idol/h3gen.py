#!/usr/bin/env python3
"""A video with its sound: HyperFlow H3 Flash (Video Rebirth, a few-step
MiniMax H3) on the MI50.

    h3gen.py JOB_FOLDER

Reads JOB_FOLDER/prompt.json ({"prompt", "seed", "seconds", "use"}) and, if
there is one, JOB_FOLDER/input.png, and writes JOB_FOLDER/video.mp4: 5 or 10
seconds at 24 fps, 480p (864x480 without a picture, else the same area in the
picture's own shape), with stereo sound. A picture is the first frame
("use": "first", fl2va) or a reference for who or what is in the video
("use": "ref", ref2va, "<Picture 1>" in the words). Runs as a stage of the
Idol worker's one queue (the MI50 does one thing at a time).

The setup of Video Rebirth's own workflow: the 14B Flash transformer, its
HyperFlow sigmas, Euler, CFG 1, the MiniMax H3 Qwen3-VL-32B text encoder and
H3's video and audio VAEs. Made for minutes on the MI50, not an hour: four
steps (Video Rebirth's own 4-step schedule) instead of six, and 480p instead
of one megapixel (a third of the tokens, a ninth of the attention). On gfx906
there is no INT8 convrot, NVFP4 or SageAttention (all NVIDIA), so it is the
same model as GGUF Q8_0, run by stable-diffusion.cpp (with Video Rebirth's
patch) natively on ggml's HIP backend for gfx906 (ROCm 6.3.4): its int8 dp4a
matrix kernels, and our own attention for gfx906 (--sage-attn: int8 Q*K^T by
v_dot4, P*V by v_dot2, ops/video/h3/gfx906-attention.patch); parts that wait are kept in memory
(--offload-to-cpu), the VAE decodes in tiles. The licence was granted to Chris personally (private, nothing passed
on, made by AI said so): the file says in its metadata that it is made by
AI with MiniMax H3. Prints "MAG-VIDEO k/4" per step and "MAG-VIDEO-STAGE
<words>" between parts; MAG-ERROR in words.
"""
import base64
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(os.environ.get("MAG_IDOL_BASE", os.path.expanduser("~/idol-mi50")))
WEIGHTS = Path(os.environ.get("MAG_H3_WEIGHTS", str(BASE / "weights/hyperflow-h3")))
CLI = Path(os.environ.get("MAG_H3_CLI", str(BASE / "h3/sd-cli-hip")))          # HIP for gfx906
CARDS = os.environ.get("MAG_H3_CARDS", "0,1,2")       # the first holds the graph, the others take their share
ROCM = BASE / "rocm-6.3.4/current"                                            # unpacked by ops/video/h3/rocm.sh
STEPS, FPS = 4, 24
SIGMAS = "1.0,0.962575793,0.755781889,0.312497854,0.0"   # Video Rebirth's pre-shifted 4-step schedule
FRAMES = {5: 124, 10: 243}                  # 17n + 5 frames: 5.2 s and 10.1 s
AREA = 864 * 480                            # 480p: minutes on the MI50 (the workflow's megapixel takes about an hour)
LABEL = "KI-generiert mit MiniMax H3 (HyperFlow H3 Flash)"
PROGRESS = re.compile(r"\|\s*(\d+)/(\d+)\s*-")
# h3d (mag-h3d.service): stable-diffusion.cpp's server, the same build, which
# keeps the model loaded between clips; the MI50's other stages unload it
# before they use the card. Where it does not answer, sd-cli makes the clip.
H3D = os.environ.get("MAG_H3D_URL", "http://127.0.0.1:8796")
MODELS = {"diffusion_model": "diffusion_models/{}.gguf", "llm": "text_encoders/text_encoder.gguf",
          "vae": "vae/video_vae.safetensors", "audio_vae": "vae/audio_vae.safetensors"}
# madebyollin's tiny autoencoder for H3 (taeh3, MIT, ops/video/h3/fetch.sh): the
# finished video is decoded by it in seconds instead of the VAE's minutes (the
# VAE still encodes a first frame). The sound keeps its own VAE.
TAE = "vae/taeh3.safetensors"


def h3d(method, path, body=None, timeout=10):
    """One request to h3d: (status, JSON or None); (0, None) when it does not answer."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(H3D + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as res:
            return res.status, json.loads(res.read() or b"null")
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read() or b"null")
        except ValueError:
            return err.code, None
    except (OSError, ValueError):
        return 0, None


def by_h3d(job, prompt, width, height, frames, seed, picture, use):
    """The clip through h3d into job/h3.part.webm. False when h3d is not there
    (or turns the clip down, or stays away a quarter of an hour), so that
    sd-cli makes it, from the last finished step on.

    Resumable like every job of the MI50's line: h3d writes the sampler's
    state after every step into job/h3state (it is told where by the file
    jobs/.h3d-state-dir: one clip at a time, under the MI50's lock). A restart
    of the worker leaves this stage running and h3d with it; a restart of h3d
    or a reboot loses h3d's job, so it is given again and goes on after the
    last finished step (and only decodes when all steps were done)."""
    if h3d("GET", "/sdcpp/v1/models/status", timeout=3)[0] != 200:
        return False
    kind = "ref2va" if use == "ref" else "fl2va"
    mark = job / "h3d.json"                  # the h3d job of this stage: followed again after a restart
    control = job.parent / ".h3d-state-dir"
    state_dir = job / "h3state"
    state_dir.mkdir(exist_ok=True)

    def submit():
        say("Modell laden")
        control.write_text(str(state_dir) + "\n")
        recipe = "minimax-h3-" + kind
        loaded = h3d("GET", "/sdcpp/v1/models/status", timeout=10)[1] or {}
        # Loaded already: nothing to load (a load while h3d still holds a job is
        # refused with 409, even for the same model). Another model: load it,
        # waiting while h3d finishes what it holds.
        models = {slot: name.format(kind) for slot, name in MODELS.items()}
        if (WEIGHTS / "taeh3.safetensors").is_file():
            models["tae"] = TAE
        if not (loaded.get("state") == "ready" and loaded.get("recipe") == recipe and loaded.get("models") == models):
            h3d("POST", "/sdcpp/v1/models/refresh", timeout=60)   # files that came after its start
            for _ in range(180):
                status, state = h3d("POST", "/sdcpp/v1/models/load", {"recipe": recipe, "models": models}, timeout=1800)
                if status != 409:
                    break
                time.sleep(10)
            if status != 200:
                print("h3d load: %s %s" % (status, (state or {}).get("error", "")), flush=True)
                return None
        image = base64.b64encode(picture.read_bytes()).decode() if picture else None
        body = {"prompt": prompt, "negative_prompt": "", "width": width, "height": height, "seed": seed,
                "video_frames": frames, "fps": FPS, "init_image": image if use == "first" else None,
                "end_image": None, "ref_images": [image] if use == "ref" and image else [], "control_frames": [],
                "ref_image_args": "", "lora": [],
                "sample_params": {"sample_method": "euler", "sample_steps": STEPS,
                                  "custom_sigmas": [float(x) for x in SIGMAS.split(",")],
                                  "guidance": {"txt_cfg": 1.0}},
                "vae_tiling_params": {"enabled": True}, "preview": "proj", "preview_interval": 1,
                "output_format": "webm"}
        status, state = h3d("POST", "/sdcpp/v1/vid_gen", body, timeout=60)
        if status != 202 or not (state or {}).get("id"):
            print("h3d vid_gen: %s %s" % (status, (state or {}).get("error", "")), flush=True)
            return None
        mark.write_text(json.dumps({"id": state["id"]}))
        return state["id"]

    def let_go():
        mark.unlink(missing_ok=True)
        try:
            if control.read_text().strip() == str(state_dir):
                control.write_text("")
        except OSError:
            pass

    ident = None

    def cancel(*_):
        if ident:
            h3d("POST", "/sdcpp/v1/jobs/%s/cancel" % ident)
        let_go()
        sys.exit(5)
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    told, away = None, None
    while True:
        ident = json.loads(mark.read_text()).get("id") if mark.is_file() else None
        status, state = h3d("GET", "/sdcpp/v1/jobs/" + ident) if ident else (404, None)
        if status == 0:                      # h3d is away (restarting): wait for it
            away = away or time.monotonic()
            if time.monotonic() - away > 900:
                print("h3d away for a quarter of an hour; sd-cli goes on from the last step", flush=True)
                let_go()
                return False
            time.sleep(5)
            continue
        away = None
        if status != 200 or not state:       # h3d does not know it (restarted): given again, resumed
            if ident:
                print("h3d lost the clip; given again, from the last finished step", flush=True)
            told = None
            if submit() is None:
                let_go()
                return False
            continue
        now = state.get("status")
        if now == "completed":
            data = base64.b64decode(((state.get("result") or {}).get("b64_json") or ""))
            if not data:
                print("MAG-ERROR H3 hat kein Video geliefert.", flush=True)
                sys.exit(3)
            (job / "h3.part.webm").write_bytes(data)
            let_go()
            return True
        if now in ("failed", "cancelled"):
            let_go()
            error = state.get("error") or {}
            print("h3d: %s" % (error.get("message") if isinstance(error, dict) else error), flush=True)
            print("MAG-ERROR H3 hat kein Video erzeugt.", flush=True)
            sys.exit(3)
        preview = state.get("preview") or {}
        step = (preview.get("step"), preview.get("total_steps"))
        if now == "generating" and told is None:
            say("Video und Ton rechnen")
            told = (0, 0)
        if now == "generating" and step[0] and step != told:
            told = step
            print("MAG-VIDEO %d/%d" % (min(step[0], STEPS), STEPS), flush=True)
            if step[0] >= (step[1] or STEPS):
                say("Bilder und Ton dekodieren")
        time.sleep(2)


def straight(text):
    """What is spoken stands in straight marks ("..."), whatever a keyboard or a
    model typed: with a low opening mark H3 misses speech (Chris, 2026-12-26)."""
    return re.sub("[„“”‟«»]", '"', text)


QUOTES = re.compile(r'"([^"]+)"')
ENGLISH = re.compile(r"\b(the|you|your|i'm|i am|is|are|was|what|where|why|how|hello|hi|yes|no|please|thank|thanks|watch|look|come|go|it's|don't|let's|we|they|my|this|that)\b", re.I)
# Speech without quotation marks: "sagt hallo Maxim ich liebe dich!", "ruft zu ihr: Komm!"
# (the verb, at most four words and a colon, then the words up to the end of the sentence)
SAYS = re.compile(r"\b(sagt|sage|ruft|flüstert|schreit|fragt|antwortet|says|shouts|whispers|asks|calls out)\b"
                  r"((?:\s+[^\s:.!?\"]+){0,4}\s*:)?\s+(?!\")([^.!?\"<]+[.!?]?)", re.I)
GERMAN = re.compile(r"[äöüÄÖÜß]|\b(ich|du|wir|ihr|nicht|und|der|die|das|ist|bin|bist|sind|mein|dein|hallo|ja|nein|was|wie|wo|warum|komm|geh)\b", re.I)


def spoken(text, tag=""):
    """One line of speech as H3 was trained to read it: the language, then the bare words."""
    text = text.strip().strip('"').strip()
    if not tag:   # German unless it is plainly English
        tag = "English" if ENGLISH.search(text) and not GERMAN.search(text) else "German"
    return "<d>[%s] %s</d>" % (tag, text)


def tagged(prompt):
    """A prompt that has <d> already, each line of it in that form: the small
    model copies the marks into it and forgets the language (live, 2026-12-26)."""
    return re.sub(r'"?<d>\s*(?:\[([^\]]*)\])?\s*(.*?)\s*</d>"?', lambda m: spoken(m.group(2), m.group(1)), straight(prompt), flags=re.S)


def dialogue(prompt):
    """Speech in the form of MiniMax's prompt guide (VIDEO_PROMPT_WRITING_GUIDE_base_en):
    who speaks and the speaker ID outside, then ": <d>[Language] the words</d>",
    the words verbatim and never translated. A prompt that has <d> already keeps
    its words (tagged()); otherwise every quoted passage (however it is marked, straight()) becomes
    one line of speech, and when no speaker ID is given it is (S1). Nothing is
    made up."""
    prompt = straight(prompt)
    if "<d>" in prompt:
        return tagged(prompt)
    if QUOTES.search(prompt):
        said = re.sub(r"\s*:?\s*(?=\")", "", prompt)
        said = QUOTES.sub(lambda m: ": " + spoken(m.group(1)), said)
    else:
        said = SAYS.sub(lambda m: m.group(1) + (m.group(2) or "")[:-1 if m.group(2) else None].rstrip()
                        + ": " + spoken(m.group(3)), prompt)
    if said != prompt and not re.search(r"\(S\d+(,S\d+)*\)", said):
        said = said.replace(": <d>", " (S1): <d>")
    return said


FIRST_FRAME = "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced."


# The first words of every part that goes on, whoever wrote the rest: one shot, one look.
GOES_ON = ("The shot shown in <Picture 1> continues seamlessly with no cut: the same characters, faces, clothes, place, light, "
           "colours, style, camera and voices.")


def context(prompt, first_frame, continuing, seen=""):
    """The prompt as H3 was trained to read it (MiniMax's guide, the "H3
    Context IR"): with a first frame the alignment line and a blank line, then
    integrated_multimodal_description: [Shot 1] ..., overall_soundscape: ...,
    non_diegetic_music: .... A prompt that is in this form already (a bot's,
    as video_generate asks) keeps its words; only a missing alignment line is
    put in front."""
    if "integrated_multimodal_description" not in prompt:
        body = dialogue(prompt).strip()
        if first_frame and not continuing:
            body = "Starting exactly from <Picture 1>, preserving its characters, appearance and composition, " + body
        prompt = ("integrated_multimodal_description: [Shot 1] " + body + "\n\n"
                  "overall_soundscape: The ambient sound of the place and the sounds of the actions described, "
                  "in sync with what is seen.\n\n"
                  "non_diegetic_music: N/A")
    prompt = tagged(prompt)
    if continuing and GOES_ON not in prompt:
        prompt = re.sub(r"(integrated_multimodal_description:\s*(?:\[Shot 1\])?)\s*", lambda m: m.group(1) + " " + GOES_ON + " " + (seen + " " if seen else ""), prompt, count=1)
    # the fields stand on their own lines, one blank line apart, as in the guide
    prompt = re.sub(r"[ \t]*\n*[ \t]*(overall_soundscape:|non_diegetic_music:)", r"\n\n\1", prompt).strip()
    if first_frame and "is fully referenced" not in prompt and "aligns with the" not in prompt:
        prompt = FIRST_FRAME + "\n\n" + prompt
    return prompt


# The small model that writes a prompt typed in the page in MiniMax's form, in
# English (ops/video/h3/fetch-rewriter.sh: Qwen3-4B-Instruct-2507, Apache-2.0).
# It runs here, on the CPU cores of this stage (28-55), with the llama.cpp
# runtime of the model server, for a moment and never on the chat model's
# server. What it writes is checked: the three fields must be there and every
# spoken line must be the owner's own words; else the rule form of context().
REWRITER = BASE / "weights/h3-rewriter"
REWRITE_RULES = """You put a user's video request into the prompt format of the MiniMax H3 audio-video model. You are a translator and formatter, not a writer. Output ONLY the final prompt.

Format: exactly three fields, separated by one blank line, in English:
integrated_multimodal_description: [Shot 1] ...
overall_soundscape: ...
non_diegetic_music: ...

Strict rules:
- Use ONLY what the user wrote. Translate it to English faithfully and keep every element: every person, thing, action, wish and detail (e.g. "with many hearts" stays "with many hearts"). Keep the user's order of events.
- Add NOTHING the user did not say: no clothes, faces, ages, rooms, places, weather, props, extra actions, emotions, style or camera moves of your own. If a first frame <Picture 1> is given, refer to its people and place as "the man in <Picture 1>", "the scene of <Picture 1>" and never describe how they look.
- Speech: every word the user wants said (quoted or not, e.g. after says/sagt/ruft) goes into <d>, preceded by the speaker, an ID and the verb: the man in <Picture 1> (S1) says to the camera: <d>[German] hallo Maxim ich liebe dich!</d>. Inside <d> only the language tag and the user's words exactly as written (same spelling, never translated). Never drop or invent a line.
- One shot ([Shot 1]) unless the user asks for cuts.
- overall_soundscape: only the sounds of the described actions in one short sentence; never speech or music.
- non_diegetic_music: what the user asked for, else N/A.

Example. User (first frame given): Er winkt und ruft "Komm rein!", dann fliegen Konfetti.
integrated_multimodal_description: [Shot 1] The man in <Picture 1> waves and (S1) calls out: <d>[German] Komm rein!</d> Then confetti flies through the air.

overall_soundscape: The rustle of falling confetti.

non_diegetic_music: N/A"""


STORY_RULES = """
- The video goes on: the user also gives the story so far. It is ONLY for knowing who and what is meant and for calling them the same as before. It has already happened: put none of its actions, sounds or spoken words into your prompt, only the user's new idea."""


# The video model sees only the last frame of the part before. Who is out of it
# just then comes back as somebody else (live: a small white dog as a big brown
# one), so every part is told again how those it is about look.
# The small model only finds the phrases: every word of one has to stand in the
# texts, up to its ending (asked for a description it made up hair and clothes),
# and then it is translated.
LOOKS_RULES = """You keep the continuity of a film. You get the story so far and what happens next. For each person, animal and important thing that takes part in what happens NEXT, copy the ONE phrase from the story so far that tells best what it is and how it looks: the noun with all its adjectives and its "with ..." part, exactly the same words in the same order, without a verb. Leave out whoever does not take part, and whoever is only named without a look."""
LOOKS_EXAMPLE = ("The story so far:\n- Ein dicker Koch mit rotem Schnurrbart rührt in einem Topf. Seine kleine graue Maus Pia schaut zu.\n- Der Koch lacht. Ein Kellner kommt herein.\n\n"
                 "What happens next:\nPia klaut dem Koch den Löffel.",
                 '{"phrases": ["Ein dicker Koch mit rotem Schnurrbart", "Seine kleine graue Maus Pia"]}')
LOOKS_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["phrases"], "properties": {
    "phrases": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 160}}}}
LOOKS_ENGLISH = "Translate each line into English, literally and completely, adding nothing. Proper names stay as they are. One line for each line, nothing else."


def looks(earlier, prompt, ask):
    """How those look that the next part is about, as one English sentence, ""
    without one. `ask` is the small model: (rules, [words, answer, ...], **options) -> text."""
    flat = lambda one: re.sub(r"\s+", " ", one).strip()
    told = " ".join(flat(one) for one in earlier)
    try:
        found = json.loads(ask(LOOKS_RULES, [*LOOKS_EXAMPLE, "The story so far:\n" + "\n".join("- " + flat(one) for one in earlier) + "\n\nWhat happens next:\n" + flat(prompt)],
                               response_format={"type": "json_schema", "json_schema": {"name": "looks", "strict": True, "schema": LOOKS_SCHEMA}}))["phrases"]
    except (ValueError, KeyError, TypeError):
        return ""
    words = {w for w in re.findall(r"\w+", told.lower())}
    whole = {one.strip().lower() for one in re.split(r"[.!?:]", told)}
    in_told = lambda w: any(t.startswith(w[:max(3, len(w) - 2)]) and abs(len(t) - len(w)) < 3 for t in words)
    kept = []
    for one in (flat(one).strip(".") for one in found):
        # more than an article and a noun; told that way; no whole sentence (that would happen again), nothing spoken
        if (len(one.split()) > 2 and all(map(in_told, re.findall(r"\w+", one.lower()))) and one.lower() not in whole and
                not re.search("[„“”\"»«<>:.!?]", one) and not any(one.lower() in k.lower() for k in kept)):
            kept.append(one)
    if not kept:
        return ""
    english = [flat(one).strip(" .-") for one in ask(LOOKS_ENGLISH, ["\n".join(kept)]).splitlines() if one.strip()]
    if len(english) != len(kept) or any(len(e) > 3 * len(k) + 20 or re.search("[„“”\"»«<>\\[\\]]", e) for e, k in zip(english, kept)):
        return ""
    return "Whenever they are in view, also when they come back into the shot, they look exactly as before: %s." % "; ".join(english)


def rewrite(job, prompt, first_frame, continuing, earlier=()):
    """MiniMax's form written by the small model, once per job (h3prompt.txt;
    for a video that goes on also h3looks.txt); None when it is not there,
    fails or writes something that does not hold."""
    done = job / "h3prompt.txt"
    if done.is_file():
        return done.read_text()
    model = REWRITER / "qwen3-4b-instruct-q4_k_m.gguf"
    try:
        rt = json.loads(Path("/usr/local/lib/mag-models/models.json").read_text())["runtime"]
        server = Path(rt["dir"]) / rt["rev"] / "bin/llama-server"
    except (OSError, ValueError, KeyError):
        return None
    if not (REWRITER / ".complete").is_file() or not server.is_file():
        return None
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    say("Regie schreiben")
    task = "A first frame <Picture 1> is given.\n" if first_frame and not continuing else ""
    if continuing:
        task = "A first frame <Picture 1> is given (the last frame of the video so far).\n"
        if earlier:
            task += "The story so far (already happened, only for reference):\n" + "\n".join("- " + re.sub(r"\s+", " ", one) for one in earlier) + "\n\n"
    proc = subprocess.Popen([str(server), "-m", str(model), "--host", "127.0.0.1", "--port", str(port), "-c", "8192",
                             "-t", "24", "-np", "1", "--no-webui"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        for _ in range(240):
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=2) as r:
                    if r.status == 200:
                        break
            except (OSError, urllib.error.URLError):
                pass
            if proc.poll() is not None:
                return None
            time.sleep(0.5)

        def ask(rules, words, **more):
            turns = [{"role": "assistant" if i % 2 else "user", "content": one} for i, one in enumerate(words)]
            body = json.dumps({"messages": [{"role": "system", "content": rules}, *turns],
                               "temperature": 0.0, "seed": 1, "max_tokens": 1200, **more}).encode()
            req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % port, data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read())["choices"][0]["message"]["content"].strip()

        if continuing and earlier:
            (job / "h3looks.txt").write_text(looks(earlier, prompt, ask))
        text = ask(REWRITE_RULES.replace("\n\nExample. ", STORY_RULES + "\n\nExample. ") if continuing and earlier else REWRITE_RULES,
                   [task + "User's idea:\n" + prompt])
    except (OSError, ValueError, KeyError, IndexError, urllib.error.URLError):
        return None
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
    text = tagged(text)
    if not holds(prompt, text):
        print("MAG-NOTE Regie in der festen Form (der Übersetzer hielt sich nicht an die Form)", flush=True)
        return None
    done.write_text(text)
    return text


def holds(asked, text):
    """The three fields are there, and each spoken line is the owner's own
    words: inside <d> nothing that was not in what he typed."""
    if not all(f in text for f in ("integrated_multimodal_description:", "overall_soundscape:", "non_diegetic_music:")):
        return False
    plain = re.sub(r"\s+", " ", straight(asked))
    for line in re.findall(r"<d>\s*(?:\[[^\]]*\])?\s*(.*?)</d>", text, re.S):
        if re.sub(r"\s+", " ", line).strip() not in plain:
            return False
    # every line he asked to be said is said, word for word
    if not all(line in text for line in spoken_lines(asked)):
        return False
    # and nothing is added: the description is not many times longer than his words
    body = text.split("overall_soundscape:")[0]
    return len(body) <= max(600, 5 * len(asked))


def spoken_lines(asked):
    asked = straight(asked)
    if "<d>" in asked:
        return []
    if QUOTES.search(asked):
        return [m.group(1).strip() for m in QUOTES.finditer(asked)]
    return [m.group(3).strip() for m in SAYS.finditer(asked)]


def say(stage):
    print("MAG-VIDEO-STAGE " + stage, flush=True)


def picture_size(path):
    """Width and height of the picture (PNG, JPEG or WebP), None if unreadable."""
    try:
        from PIL import Image
        with Image.open(path) as image:
            return image.size
    except Exception:
        return None


def shape(picture):
    """480p's area, in steps of 32: 864x480 without a picture."""
    ratio = 16 / 9
    size = picture_size(picture) if picture else None
    if size and size[0] > 0 and size[1] > 0:
        ratio = max(9 / 21, min(21 / 9, size[0] / size[1]))
    width = max(320, min(1280, round((AREA * ratio) ** 0.5 / 32) * 32))
    height = max(320, min(1280, round((AREA / ratio) ** 0.5 / 32) * 32))
    return width, height


# What a video to go on from may be: whatever a phone, a browser or a bot
# writes. Only these readers of ffmpeg: a playlist could name other files.
READ = ["-format_whitelist", "mov,matroska,webm,avi,ogg,flv,mpeg,mpegts,mpegvideo,asf"]
LONG_SIDE = 1280


def facts(path):
    """What a video is: {"width", "height", "frames", "plain", "sound"}; None
    if there is no video in it. "plain": as this file writes them (H.264,
    4:2:0, constant 24 fps, upright, even sides), so nothing has to be converted."""
    try:
        out = json.loads(subprocess.run(["ffprobe", "-v", "error", *READ, "-count_packets", "-show_streams", "-of", "json", str(path)],
                                        capture_output=True, text=True, timeout=300).stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    streams = out.get("streams", [])
    seen = next((s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    if not seen or not seen.get("width") or not seen.get("height"):
        return None
    sound = any(s.get("codec_type") == "audio" for s in streams)
    width, height = int(seen["width"]), int(seen["height"])
    rate = "%d/1" % FPS
    plain = (seen.get("codec_name") == "h264" and seen.get("pix_fmt") == "yuv420p" and sound and
             seen.get("r_frame_rate") == rate and seen.get("avg_frame_rate") == rate and
             seen.get("sample_aspect_ratio", "1:1") in ("1:1", "0:1") and
             not any(d.get("rotation") for d in seen.get("side_data_list", [])) and
             width % 2 == 0 and height % 2 == 0 and max(width, height) <= LONG_SIDE)
    return {"width": width, "height": height, "frames": int(seen.get("nb_read_packets") or 0), "plain": plain, "sound": sound}


def prepared(job):
    """The video so far, as this file writes videos: job/prev.mp4 as it is, or
    converted once (an upload from a phone, a screen recording, a WebM without
    sound: it gets silence). None if it cannot be read."""
    source, ready = job / "prev.mp4", job / "prev.ready.mp4"
    if ready.is_file():
        return ready
    known = facts(source)
    if not known:
        return None
    if known["plain"]:
        return source
    say("Video einlesen")
    part = job / "prev.part.mp4"
    silence = [] if known["sound"] else ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", *READ, "-i", str(source), *silence, "-map", "0:v:0", "-map", "0:a:0" if known["sound"] else "1:a:0",
                    "-vf", "scale='min(%d,iw)':'min(%d,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,fps=%d,format=yuv420p" % (LONG_SIDE, LONG_SIDE, FPS),
                    "-af", "aresample=async=1:first_pts=0,apad", "-shortest", "-c:v", "libx264", "-crf", "16", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", str(part)])
    if not part.is_file() or not (facts(part) or {}).get("frames"):
        return None
    part.rename(ready)
    return ready


WELD = 0.04   # seconds of crossfade between the sound of two parts


def join(previous, clip, target):
    """The whole video: what there was, then the new part without its first
    frame (the same as the last one before), in the size of the old one. The
    sound is welded on with a short crossfade and stays with the picture however
    many parts there are: the old one is exactly as long as its frames, and what
    is heard at the weld is what belongs there."""
    known, new = facts(previous), facts(clip)
    if not known or not new or not known["frames"]:
        return False
    graph = ("[1:v]trim=start_frame=1,setpts=PTS-STARTPTS,scale=%d:%d,setsar=1,fps=%d,format=yuv420p[nv];"
             "[0:v]setsar=1,fps=%d,format=yuv420p[ov];[ov][nv]concat=n=2:v=1:a=0[v];"
             "[0:a]aresample=48000,aformat=channel_layouts=stereo,apad,atrim=end=%.6f,asetpts=PTS-STARTPTS[oa];"
             "[1:a]aresample=48000,aformat=channel_layouts=stereo,atrim=start=%.6f,asetpts=PTS-STARTPTS[na];"
             "[oa][na]acrossfade=d=%.3f:c1=tri:c2=tri,apad=whole_dur=%.3f[a]") % (
                 known["width"], known["height"], FPS, FPS, known["frames"] / FPS, 1.0 / FPS - WELD, WELD,
                 (known["frames"] + new["frames"]) / FPS + 1)
    done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(previous), "-i", str(clip), "-filter_complex", graph,
                           "-map", "[v]", "-map", "[a]", "-shortest", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
                           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                           "-metadata", "comment=" + LABEL, "-metadata", "description=" + LABEL, str(target)])
    return done.returncode == 0 and target.is_file()


def run(job, command, env):
    """One run of sd-cli, its progress told as MAG-VIDEO lines. Returns
    (exit code, whether sampling had begun)."""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=job)
    sampling = False
    began = False

    def heard(part):
        nonlocal sampling, began
        text = part.decode("utf-8", "replace")
        found = PROGRESS.search(text)
        if found:
            if sampling and int(found.group(2)) == STEPS:
                print("MAG-VIDEO %s/%d" % (found.group(1), STEPS), flush=True)
        elif "sampling using" in text:
            sampling = began = True
            say("Video und Ton rechnen")
        elif "sampling completed" in text:
            sampling = False
            say("Bilder und Ton dekodieren")
        elif text.strip():
            print(text[:300], flush=True)   # the job's private log

    rest = b""
    while chunk := proc.stdout.read1(65536):
        *lines, rest = re.split(rb"[\r\n]", rest + chunk)
        for part in lines:
            heard(part)
    heard(rest)
    return proc.wait(), began


def main():
    job = Path(sys.argv[1])
    asked = json.loads((job / "prompt.json").read_text())
    prompt = straight(str(asked.get("prompt", ""))).strip()[:6000]
    seconds = 10 if int(asked.get("seconds", 5) or 5) >= 10 else 5
    earlier = [straight(str(one)).strip() for one in asked.get("earlier", []) if str(one).strip()]
    previous = None
    if asked.get("continues"):
        previous = prepared(job)
        if not previous:
            print("MAG-ERROR Das Video zum Fortsetzen ließ sich nicht lesen.", flush=True)
            sys.exit(2)
    if previous and not (job / "input.png").is_file():
        # Going on: the new part begins with the very last frame of the video so far.
        say("Letztes Bild lesen")
        part = job / "input.part.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-1", "-i", str(previous), "-vsync", "0",
                        "-update", "1", "-frames:v", "100", str(part)])
        if not part.is_file():
            print("MAG-ERROR Das letzte Bild des Videos ließ sich nicht lesen.", flush=True)
            sys.exit(2)
        part.rename(job / "input.png")
    picture = job / "input.png" if (job / "input.png").is_file() else None
    use = "ref" if picture and asked.get("use") == "ref" else "first"
    if not prompt:
        print("MAG-ERROR Es fehlt, was im Video geschehen soll.", flush=True)
        sys.exit(2)
    if not CLI.is_file() or not ROCM.is_dir() or not (WEIGHTS / ".complete").is_file():
        print("MAG-ERROR H3 ist noch nicht ganz eingerichtet (Gewichte oder Programm fehlen).", flush=True)
        sys.exit(2)
    if use == "ref":
        prompt = dialogue(prompt)
        if "<Picture 1>" not in prompt:
            prompt = "<Picture 1> " + prompt
    else:
        # MiniMax's form (a first frame: also a continued video's last frame)
        # written once: a job taken up again samples on with the very same words
        final = job / "h3prompt.final.txt"
        if final.is_file():
            prompt = final.read_text()
        else:
            written = None
            if "integrated_multimodal_description" not in prompt:
                written = rewrite(job, prompt, picture is not None, previous is not None, earlier)
            seen = job / "h3looks.txt"
            prompt = context(written or prompt, picture is not None, previous is not None, seen.read_text() if seen.is_file() else "")
            final.write_text(prompt)
    sound = job / "h3.webm"                 # what the model made; done is never done twice
    if not sound.is_file() and by_h3d(job, prompt, *shape(picture), FRAMES[seconds],
                                       int(asked.get("seed", 0)) or 1, picture, use):
        (job / "h3.part.webm").rename(sound)
    if not sound.is_file():
        width, height = shape(picture)
        say("Modell laden")
        command = [str(CLI), "-M", "vid_gen",
                   "--diffusion-model", str(WEIGHTS / ("ref2va.gguf" if use == "ref" else "fl2va.gguf")),
                   "--llm", str(WEIGHTS / "text_encoder.gguf"),
                   "--vae", str(WEIGHTS / "video_vae.safetensors"),
                   "--audio-vae", str(WEIGHTS / "audio_vae.safetensors"),
                   *(["--tae", str(WEIGHTS / "taeh3.safetensors")] if (WEIGHTS / "taeh3.safetensors").is_file() else []),
                   "--sampling-method", "euler", "--cfg-scale", "1.0", "--steps", str(STEPS), "--sigmas", SIGMAS,
                   "-W", str(width), "-H", str(height), "--video-frames", str(FRAMES[seconds]), "--fps", str(FPS),
                   "-s", str(int(asked.get("seed", 0)) or 1), "-p", prompt,
                   "--offload-to-cpu", "--diffusion-fa", "--sage-attn", "--vae-tiling",
                   "-t", str(len(os.sched_getaffinity(0))), "-o", str(job / "h3.part.webm")]
        if picture:
            command += ["--ref-image" if use == "ref" else "--init-img", str(picture)]
        # One path: ggml's HIP backend for gfx906 (int8 dp4a matrix products,
        # fused flash attention) against the unpacked ROCm 6.3.4.
        (job / "h3state").mkdir(exist_ok=True)   # the sampler's state after every step: resumed from there
        # All three MI50 make the clip, as in h3d (mag-h3d.service).
        # Where a hardware plan names Idol's cards (ops/hardware) the service already
        # sees only those, and CARDS counts among them.
        env = dict(os.environ, HIP_VISIBLE_DEVICES=CARDS, GGML_CUDA_MGPU=CARDS,
                   ROCR_VISIBLE_DEVICES=os.environ.get("ROCR_VISIBLE_DEVICES", CARDS),
                   SD_STATE_DIR=str(job / "h3state"),
                   LD_LIBRARY_PATH=str(ROCM / "lib") + ":" + os.environ.get("LD_LIBRARY_PATH", ""))
        code, _ = run(job, command, env)
        if code != 0 or not (job / "h3.part.webm").is_file():
            print("MAG-ERROR H3 hat kein Video erzeugt (Exit %d)." % code, flush=True)
            sys.exit(3)
        (job / "h3.part.webm").rename(sound)
    say("Video schreiben")
    part = job / "video.part.mp4"
    if previous:
        written = join(previous, sound, part)
    else:
        written = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(sound), "-c:v", "libx264", "-crf", "18",
                                  "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                                  "-metadata", "comment=" + LABEL, "-metadata", "description=" + LABEL, str(part)]).returncode == 0
    if not written or not part.is_file():
        print("MAG-ERROR Das Video ließ sich nicht schreiben.", flush=True)
        sys.exit(4)
    part.rename(job / "video.mp4")
    print("MAG-DONE", flush=True)


if __name__ == "__main__":
    main()
