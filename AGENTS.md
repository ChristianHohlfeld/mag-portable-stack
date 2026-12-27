# MAG stack

One home server, one user (Chris, phone and desktop), one room, one model
(since 2026-12-24: Nemotron 3.5 Lightning) and one or more bots on it: since
2026-12-26, on Chris's order, bots are added and removed on the page, each with
its own chat and its own VM. No second model.
It is a chat with capable assistants, and nothing else: since 2026-12-25, on
Chris's order ("Stack State of the Art, Spielereien raus, Settings einfach"),
what does not serve that is gone. See "Kept small" before adding anything.
This repository is the only source of the room, the model layer, the VM
helpers and the deployment. Architecture: `docs/ARCHITECTURE.md`.

The user explicitly chose C++ and removed Docker and the old
Python/ComfyUI/Open-WebUI/Ollama application stack. Do not reintroduce them.
Python is used for tests, one-off scripts and the Idol worker (ROCm/PyTorch).

A fresh server is installed with `sudo ./install.sh` (`ops/install/run.sh`,
phases that go on where they stopped, docs/INSTALL.md): everything the host
runs comes from this repository; secrets only from the documented templates
(`ops/install/templates`). Whatever a host needs must be installed by it: a
change made by hand on mag belongs in the installer or a deploy. Who and
where the host is (owner, domain, bot zone, Tailnet address and name) is one
file, `/etc/mag-stack/host.env` (defaults `ops/host.env`); scripts source
`ops/host.sh`, and units, nginx sites, `models.json` and `app.ini` keep the
reference host's values in the repository and are rendered with `mag_render`
when they are installed. Never write a host's name, address or owner into a
script.

Build with CMake/Ninja. Run `python3 mag-room/tests/test_native.py` after
changes to HTTP, scheduling, persistence or room routing, and
`python3 ops/models/tests/test_modeld.py` after changes to the model
supervisor. Keep frontend JavaScript plain (no build step) and serve every
dependency locally; the one exception is reading aloud, which the browser
fetches itself (below). Builds and jobs run on CPUs 28-55 only
(`taskset -c 28-55`); the physical cores 0-27 belong to the models.

Production is `mag-120.service` -> `/opt/mag-stack/current/bin/magroom`.
Deploy versioned releases through `ops/deploy.sh`; `ops/rollback.sh` reverts
executables. A deploy never drains, never waits for a model and never fails
because a bot is downloading, loading, paused or stopped. It may fall into a
bot's turn: an answer Chris asked for and of which no word could be seen yet
(the bot was reading, thinking or in the middle of its steps) is given after
the restart; one that was cut off in view stays as it is ("Gestoppt"). Runtime state, VM
overlays, models and credentials live outside Git. Preserve existing room
data and immutable backing disks through deployments. nginx stays the ingress.

S23, SSH, Tailscale, Gitea, Codex and Cursor are independent working services.
Use the actual current inventory, not old session statements, when changing
operations. Never put secrets, tokens or raw transcripts into a commit or tool
output; read only the configuration needed for a specific operation.

## Models

One model for all bots: `ops/models/models.json` declares
exactly one CPU-only llama.cpp server, NVIDIA Nemotron 3.5 Lightning 30B-A3B
Q4_K_M with its MTP drafter on NUMA1 (cores 14-27, :8191; since 2026-12-24, on
Chris's order, in place of Gemma 4). It runs on the second socket because all
four memory channels are populated there and two on the first: generation is
about 1.5 times as fast (measured). It reads text only: the bot does not see
pictures. Its state is a hybrid (state-space layers beside attention), so the
launcher keeps the server's context checkpoints and never `--cache-reuse`
(`ops/models/run.sh` says why). The room shows it as "Nemotron"; its internal
ID stays `lena` (unit `mag-model@lena.service`, slot, gateway model ID). Keep that ID: the root-owned hook of the Kern training
(`/usr/local/lib/kern-lehrer/mag-exclusive.py`, not ours) freezes exactly
`mag-model@lena.service` while a training holds the host. Do not add
a second model server, a catalog of alternatives or a model switch
(`ops/ci/check.sh` refuses them): a different model replaces this one.
Cores 0-13 stay free for it; nothing else moves onto the physical cores 0-27.

All CPU numbers here are the reference host's (two Xeons), and so is "CPU-only".
Another host gets them, the place of the one server (CPU, or MI50 over HIP, or
Tesla M10 over CUDA) and the context per bot from its hardware plan (`ops/hardware`,
Chris's order ALI-146 for the EPYC, 2026-12-26): `/etc/mag-stack/hardware.json`,
made by `mag_hw.py plan`, never by hand and never in the repository. Cards are named
by PCI address; one that is missing ends the start and never means the CPU; a
context that does not fit is refused, never cut. The four slots stay on every
backend. The cards the Kern trainer takes are never the model's, and no speed
is claimed that `ops/hardware/bench.py` did not measure on the hardware itself.
A conversion goes through `ops/hardware/migrate.sh`, back through `rollback.sh`.

Retired on 2026-12-23: Noah (DaisyRose 27B), Ultron (Qwen 3.8 27B on an
MI50), the Qwen4 catalog entry and the GLM-5.3/Maya switch. Their code is gone
from the repository (GPU bots, variants, hardware profiles, the mode switch,
the MI50 launcher and guard, the benchmarks); the supervisor knows one kind of
server, llama.cpp on the CPU. Their weights, state and VMs were deleted on
2026-12-24 on Chris's order ("Keine Sicherungen und keine Archive mehr"):
what is retired goes, without an archive. Do not bring any of it back.

The model layer makes no automatic replacements or downloads. Normal deploys
preserve the installed spec of the model. An explicit model change uses
`MAG_REPLACE_MODEL_CONFIG=lena` with ops/models/install.sh. A drafter only
guesses ahead, the bot's model checks every token, so it changes speed, never
words. The MI50s belong to the Kern training and to Idol (3D, pictures,
videos); the passive MI50 cap is 72 W. `ops/idol/power-cap.sh`
only lowers it. From 82 °C the Idol worker limits the MI50's sclk (manual, levels 0-2; from 88 °C only the lowest; auto again after a minute at or under 78 °C; `ops/idol/gpu-clock.sh`, which never writes the power cap). SIGSTOP of the stage (and of h3d for a video) is only the last resort at 90 °C. It lets go at 80 °C, or, once it has been held for two minutes, if the card is under 85 °C and has fallen less than 1 °C over the last minute, or after 15 minutes while the card is under 90 °C: a job is never parked or ended for the heat, it only takes longer (2026-11-14: at 96-107 °C the PCIe link to the card failed and took the host down; 2026-11-15: a hold that left queued GPU work running never resumed). `mag-modeld` is the single
owner of the model lifecycle: it checks remote artifacts against the Hugging Face
size and SHA256. It starts
`mag-model@<bot>.service` and publishes `/run/mag-models/status.json`. Do not start, stop or enable model units by
hand or from a deploy; use `mag-modeld ctl <bot> start|stop|restart|freeze|thaw`.
A model file has exactly one writer: never start a second download on a file
another process has open. Never delete a model file of the running system
without Chris's order.

The server has one slot per bot (`slots`, 4; the same number stands in the audit
gateway's unit, `ops/ci/check.sh` compares them) in one shared context and no
host prompt cache. The room keeps an append-only prompt log per bot so the
server only evaluates new tokens; never rewrite what was already sent, and
never send one bot's request to another's slot. The trash button erases the
open bot's slot and restores only the saved system-prefix state; no conversation is ever saved to or restored from disk.

## Kept small

Removed on 2026-12-25 and not to come back without Chris asking for it: turns
of the bot's own and PASS, the bot's will, narrator and self-image, the
notebook of skills, the browser-goal driver with its evidence ledger, 3D
scenes with their films, mouths and motion capture (`mag-scene`, Blender),
dubbing of videos, the card vault and card typing, approval rules per kind
and money limits, per-tool plugin bindings, file and event routines, picture
descriptions (the model reads text only), a voice per speaker, the media
filter and the screen-awake switch.

A new setting needs a reason why the room cannot decide it itself. A rule for
the model belongs in the engine if code can enforce it, else in one short line
of the system prompt; the prompt and all tool schemas together stay under
12 KB, because the model reads about 36 tokens a second.

## Room

Every message of Chris is for the bot whose chat is open: no addressing, no
mentions, and no bot sees another's chat. A bot is one entry of `bots.json`
(Chris's first one has the id `lena`) with its slot and its VM.
"Bot hinzufügen" and "Bot entfernen" are steps kept in that record, so both go
on after a restart; a removal deletes chat, files, jobs, memories, VM with
saves, keys, site and Git account, keeps no archive, and never touches another
bot. A registry that cannot be read stops the start; it never counts as empty. Everything in the
timeline is one message type (text, the bot's work with its steps, files, 3D
results), stored one JSON file per message. Deleting a message deletes its
files and its Idol job.

A turn (`Engine::turn`) starts with a message of Chris or a job that is due,
never by itself. It goes on while the model calls tools and ends with its
answer; Stop or a new message of Chris ends it at once. The room guards it:

- Orders for the graphics card run in the background and come as their own
  message. A shell command that only waits is refused while one is under way,
  and so is the same order again; the second refusal ends the turn (live
  2026-12-24: a bot slept in the shell for hours to wait for a 3D model).
- The same step with the same result gets a note at the third time and ends
  the turn at the fifth. Results the turn already had are no progress, whatever
  the calls were: at the fourth in a row the bot looks back (below), at the
  eighth the work ends. Every limit counts before each single call.
- An empty answer, an announcement without a step or a tool call written as
  text is sent back once. A call only thought about is never made.
- Steps are activity, not an answer (`answered`). A turn that would end without
  words, or that the room stops, gets one last request (`close_turn`): the same
  prompt with `tool_choice: none`, no thinking and 512 tokens. If that is empty
  too, the chat says that there is no answer.
- Talk goes to the model as talk, to be answered at once (`small_talk`,
  `kJustTalk`): greetings, "ok", "Test", "Warum antwortest du nicht?". With the
  reminder to look first it took a tool for 13 of 15 of these and never came
  back (live 2026-12-26); the note for talk behind a real order made it lie
  that the work was done. So only what consists of nothing but the listed
  everyday words is talk; one word more and it is an order. A "ja" after a
  question of the bot is an order too.
- After 6 steps and then every 10 the bot is asked what is still missing for
  Chris's message, and thinks about that one request (`look_back`). Without
  thinking it does not notice that it is done (0 of 9), with it 6 of 6 stopped
  and 8 of 8 unfinished tasks went on. Never force an answer there instead: it
  gave up real work in 5 of 12.
- What Chris asked is read from his message (`question`), never out of the log
  text around it, and a cut of the history never falls behind his newest order.
- With the internet switched off, a step that needs it ends the turn and the
  chat says so; the firewall refuses instead of swallowing, so no command hangs.
- Binary output of a tool is only named: read as text it cost two minutes.
- The keys a VM holds (site, Git account, browser) are taken out of every tool
  result by their exact value (`scrub.hpp`) before the chat, the model or a log
  gets it. Never by their look: a checksum looks the same.
- What a model writes is never shown raw: markup and thoughts are read by the
  room, a generation in circles is cut, and a tool gets only arguments that
  are a JSON object (anything else would break every later request). An error
  in the chat is one short line.

The prompt log is append-only (`wire`); the context is counted by the server
and compacted before it is sent (`fit_context`). A turn cut off by a restart
before a word of the answer could be seen goes on after it (`take_up`), but
never by itself when an approval, a job, an order or a plugin call is part of
it: then the chat says so. While the bot is switched off
the room says so when Chris writes, and it reads what it missed later. What
waits for an answer (the model is away, the bot is at work) is kept on disk
(`wire/<bot>.queue`) and answered once it can be, also after a restart of the
room; only Stop, the trash button and a pause drop it. A turn that breaks off
with an error of the room says so in the chat.

The bot reads the whole chat: text files inline, documents as text (PDF with
OCR for scans, Word, OpenDocument, PowerPoint), orders and results. Pictures it
knows by name.

Settings are one sheet (`panels.js`), and there is no second place: assistant
(on/off, name, instructions, memories, jobs), rights (internet,
work without asking, plugins), this device, system. On the server they are
`web` and `assist.auto`, the bot's record, `routines.json` and the plugins.
The bot's computer (browser, terminal, files, its steps, and "Verwalten": its
saves, a fresh start) is one view and nowhere else: from 900 px on it stands
beside the chat (open or closed is remembered on the device), on the phone it
is a sheet. The bots stand on the left (a drawer on the phone).

Before sending, buying, deleting for good or publishing the bot calls
`consent`. "Ohne Rückfrage arbeiten" allows everything but buying, which always
shows a card; only Chris's tap on the card allows, never a yes in the chat.
Passwords, codes, captchas and card numbers are never typed by a model and
never reach a model, a log or the chat: `browser_login` shows the bot's live
browser in the chat, Chris types there himself. Never bring back a login form.

Jobs (`routine`, `STATE/routines.json`) run at a time: daily, on weekdays, on
chosen days, every n minutes or once. One that is due is a chat message to the
bot; it waits while the bot works. A run missed while the room was down runs
once when it is at most 12 hours late.

Plugins are remote MCP servers Chris connects (Streamable HTTP from the host;
nothing is installed). A connected plugin belongs to the bot. A tool that is
not read-only asks first unless "Ohne Rückfrage arbeiten" is on; with his own
account behind it (`connector`) it always asks. Tokens stay in
`STATE/mcp/<id>.secret`. forma (`ops/forma`, GPL, CAD) is a plugin served on
this host, built from the source pinned in `forma.lock` and never linked into
a MAG binary. The phone tools (`s23_*`) exist only while Chris runs the phone's
control daemon (`devices/s23`); nothing here starts it.

## The bot's computer

One closed VM per bot (browser, shell, files, own live key), bound to the bot's
id; nothing there reaches outside it, and no VM reaches another (isolated
bridge ports). Only a removal deletes a VM; no timer and no deploy does. Browser and terminal run over the realtime link:
`mag-browser` in the VM, authenticated UDP to `mag-browser-webrtc` on the host,
WebRTC data channels to the page. Pictures over HTTPS are only the fallback;
never let them replace the link. The bot works its browser by numbered
elements. A finished HTML page (an `html` code block or a file below
`/home/bot/www`) is published on the bot's tailnet site
(`<name>.bot.<zone>`, earlier names redirect) and runs in the chat as a live
preview.

`magbot save` copies the VM's overlay every night and on request, the newest
stays; a restore keeps the replaced disk as a save first; a reset makes the VM
anew from the golden image and empties memories and prompt log. All three are
in the bot's record and go on after a restart. Keep the per-bot VM and browser
ownership, do not weaken guest sandboxing and add no stealth bypasses. Test VM
lifecycle against a disposable VM, never on Chris's bot.

Backups: "Jetzt sichern" starts `mag-backup-chat.service` (restic: room, Gitea,
configuration) and `mag-bot-saves@chat.service`. The whole system for new
hardware is a command on the host (`ops/backup/system.sh`,
`system-restore.sh`). Models are never in a backup.

## Pictures, videos and 3D

One line on the MI50 (Idol, `ops/idol`): whoever has the card has it alone at
72 W, the others wait with their place shown; Chris moves or cancels them at
their message. A job survives everything short of being deleted: its state and
the result of every finished stage are on disk, a stage runs on its own
(`KillMode=process`) and is followed again after a restart. Never make a deploy
or a restart cost a running job. A failed one is taken up at the first missing
stage ("Noch einmal").

- Pictures: FLUX.2 klein 4B (Apache-2.0).
- Photo to 3D: TripoSG (MIT) for the shape, MV-Adapter (Apache-2.0, on SDXL)
  for the colours; a photo is ordered as it is, one job. In a photo with
  several things Chris can pick one (SAM 2, CPU).
- Every video can be continued, in the chat and in the folder of files, also one
  that was continued before or uploaded; the parts' texts go along, so a long
  chain stays one story with the same people, place and look.
- Videos with sound: HyperFlow H3 Flash, GGUF in stable-diffusion.cpp on HIP
  (ROCm 6.3.4, `ops/video/h3`), all three MI50 at once; from words, from a
  picture, or going on from its last frame. No Vulkan, no ComfyUI. MiniMax
  licensed H3 to Chris personally (2026-11-13: private, non-commercial,
  nothing passed on, marked as made by AI, no training of other models): its
  weights stay on his host, never in this repository, a backup or an installer
  that runs by itself, and every H3 video is marked "KI-generiert · MiniMax H3".

- "Vorschlag" at a video's text, in every sheet and in the composer (from a
  picture, from typed words or from nothing): Gemma 4 26B-A4B (Apache-2.0; since
  2026-12-26, on Chris's order, in place of a 4B model) for about a minute on
  CPUs 28-55 (`ops/idol/director.py`), a process of its own for that time only. It fills the field and orders nothing;
  what is spoken in a video always stands in straight marks, "…", never „…“ or
  »…« (H3 misses speech after a low mark; Chris, 2026-12-26): set and checked by
  code, and whatever is typed is made straight (`straight`);
  never on the card, the bot's server or the phone's vision service.

Hunyuan models are not to be fetched (licence). This repository is public:
nothing whose terms forbid commercial use or passing it on goes into it.

## Page

Plain JavaScript, mobile first. Answers appear below the message in the order
they are made; the view follows only while the reader is at the end; a running
step is a live card with its real command, output and runtime, and the steps
of a task are listed once more beside the computer, from the same data. A
browser that is open there is not opened a second time in the chat. All files of the
chat are also in one folder (`files.js`) with previews, search, sharing and one
ZIP. MAG is in the phone's share menu once installed as an app.

Reading aloud happens in the browser alone (Supertonic 3, `tts-worker.js`), one
voice and tempo per device; the browser fetches the model from Hugging Face and
the runtime from jsDelivr, pinned by SHA256. Never bring a server path for
speech back; Piper sounded robotic and is no option (Chris, 2026-11-13).
Dictation is local and live: `/api/stt/live`, `mag-stt` (transcribe.cpp,
primeLine's German Parakeet TDT, CPUs 28-55); no recording is kept.

Access: only the owner logins in `access.json`, attested per request by the
Tailscale whois subrequest of nginx. There are no guests.

## Tests

After a change to `ops/hardware` run `ops/hardware/tests/test_hardware.py` and
`test_migrate.py` (made-up machines; what they print is no measurement).
Never fake tool results. The model invents a look-up now and then, so the
room holds it to the truth (measured on 2026-12-25; do not drop one of these
without measuring again): temperature 0.3, a reminder right at each question
(`kLookFirst`), and an answer that shows a terminal's output, a source, a
version or a "Stand" nothing it was given proves, or says it has no computer,
or that comes without a single step although Chris told it to run, open or look
something up, is taken back once, with thinking and a forced tool call (the whole question
stands at each result then); if it still does not look, the room says so
honestly. Thinking for every answer was measured and is no better, only slower. Results of
a search stay short: the CPU reads about 40 tokens a second. Keep regression coverage for cancellation, tool
continuation, the guards above, jobs and persistence. The CI fixture uses a
fake model and a fake guest runner; it does not prove the deployed model or the
browser in the VM work: after a deploy, ask the live room one real question.
