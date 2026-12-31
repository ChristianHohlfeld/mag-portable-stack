# Changelog

Releases are tagged `mag-stack-<version>` and published on GitHub with
detailed notes (German, for the owner). Versions follow SemVer: a major
version for a new architecture or anything an existing host has to do by
hand, a minor version for new features, a patch for fixes.


## Unreleased

- Promptgraph for Grok follows the site: the lock stands at promptgraph.de
  `31819a5f` (2026-12-18) and has eleven files, `abo.js` and `src/protocol.js`
  are new there. A host installed after that day had no `mag-promptgraph-mcp`
  at all, because nothing the site served matched the old lock.
- A node renamed in the Tailscale admin console takes everything along:
  `apply-gitea-funnel.sh` moves the serves that still stand under the former
  MagicDNS name (also another service's, like a gateway on 8447) to the node's
  name, and Gitea's `SSH_DOMAIN` follows like `DOMAIN` and `ROOT_URL`. Until
  then nothing answered on those ports. One run of
  `sudo bash ops/tailscale/apply-gitea-funnel.sh` after the rename is all.
- The EPYC goes into service before its cards are in and before DNS points to
  it: `sudo ./install.sh --epyc --interim` installs everything that runs on
  the CPU, prepares ROCm and the teacher (held), and opens the room by the
  node's MagicDNS name on a tailnet-only port (`MAG_TS_ROOM_PORT`) with the
  same owner check as under its domain. `sudo ./install.sh --epyc` finishes
  the installation later. The models' tailnet port is the host's
  (`MAG_LLM_PORT`), so a serve another service already has on 8447 stays.
- The first deploy with the domain no longer rolls back: the ingress check
  asks again while nginx's old workers, which do not know the new vhost yet,
  still answer after the reload.
- MAG-BAMBU finds the real stick: the driver hangs its network device on the
  USB device, not on the interface, and the service refused to start on the
  MZ32-AR0. A hotspot NetworkManager ran on the stick is handed over. A Bambu
  Gateway set up by hand from the pinned source is taken over, with the patch
  that lets it print a sliced 3MF without a slicer service, and a printer may
  stand in the house network.
- A machine that never had the weights gets them: the supervisor no longer
  downloads by itself, so the installation starts the download of what is
  missing once. A fresh Gitea gets one standing administrator
  (`mag-admin`, random password that is kept nowhere), because Gitea would not
  take the last temporary one away again and no bot got its computer. The
  crash report no longer fails on a machine whose journal begins with the
  running boot.
- The bots answer again. "ok", "Test", "Antworte mir doch mal" or "Warum
  antwortest du nicht?" sent them looking around in their computer for up to
  ten minutes without a word; talk is now answered at once. A new message ends
  what the bot is doing and is answered, instead of waiting for it. Binary
  files are no longer read as text (two minutes each), and the trash button no
  longer starts the reading of the system prompt over.
- A bot that looks around without an aim notices it: after 6 steps, and then
  every 10, it thinks about what is still missing and answers if nothing is.
- Work always ends with words. A turn that ran tools and then said nothing
  counted as answered and left Chris with a list of steps; now the bot is asked
  for its result in one last request without tools, also when the room stops it
  after too many steps. Commands that change a word each time and bring the
  same result are a loop too, one answer with many calls stops at the limits, a
  tool call the model only thought about is never run, and a long run no longer
  loses Chris's order when old history is cut.
- A deploy or a crash of the room loses no message any more: what waited for its
  turn is answered afterwards, and work that was cut off between two steps goes
  on where it was. Where that could do something twice (an approval, an order,
  a plugin) the bot says that it was interrupted instead.
- The numbers of an answer are true: the size of the prompt was the first few
  tokens read whenever the room ended a generation, and a request that failed
  counted as a warm slot. The audit gateway no longer confirms
  `/slots/<id>?action=cancel`, which no llama-server knows (it answers 400);
  hanging up is what ends a request.
- The keys in a bot's VM (its site, its Git account, its browser) no longer
  get into the chat, the prompt log or the audit log when the bot looks at its
  own files; the text shows "[Schlüssel]" there.
- With the internet switched off in the settings the bot says so at once. It
  used to try `ping`, `apt` and `curl` for minutes, each hanging for two.
- The composer on a phone with the keyboard open: the hint and the text are
  never cut (the field is measured again when the order, the width or the
  keyboard changes), it never grows out of the page, the buttons of "Video
  erzeugen" fill one row, and a running suggestion says so in one line.
- "Vorschlag" is written by a far better model: Gemma 4 26B-A4B (Google's
  QAT Q4_0, Apache-2.0) in place of Qwen3-VL-4B, at once in German instead of
  translated, with the place, the light and the camera, a real turn and sounds
  in its own words. Still only on the CPU and only for that moment. By hand on
  a host with H3: `ops/video/h3/fetch-director.sh` once (15.6 GB) before the
  deploy; `weights/director` of the old model is no longer read.
- "Vorschlag" is also in the composer's "Video erzeugen": for a picture, for
  typed words, or an idea of its own when the field is empty. What is typed is
  worked out everywhere, and "Mein Text" brings it back. On the phone the
  buttons stand in one row.
- Videos: what is spoken stands in straight marks ("…") everywhere: in
  suggestions, in the field, in stored texts and in what H3 gets. Typographic
  marks („…“, “…”, »…«, «…») are still understood and made straight.
- Several bots on the one model: "Bot hinzufügen" and "Bot entfernen" on the
  page. Each bot has its own chat, prompt log, memories, jobs, slot of the model
  server and VM (disk, browser, terminal, live key, site, Git account). A
  removal deletes all of it without an archive, goes on after a restart and
  shows what failed. VMs cannot reach each other (isolated bridge ports). The
  timer that removed unreferenced VMs is gone: only a removal deletes.
- Every video can be continued, also an uploaded one and one that was continued
  before, from the chat and from the files. The suggestion and the prompt know
  the story so far.
- Hardware plan (`ops/hardware`): CPU sets, NUMA nodes, cards and the context
  per bot come from the host instead of fixed numbers; prepared for the EPYC
  7K62 with MI50 (HIP) and Tesla M10 (CUDA). A host without a plan stays as it
  is, command line included. `migrate.sh`, `rollback.sh` and `bench.py` for the
  conversion (docs/EPYC.md); nothing of it has run on the new hardware yet.
- A bot can use 128K or 256K tokens where the plan gives them: the room no
  longer cuts a long chat at 40960, and no slot grows into another's share.
- The supervisor names the reason of a refused start and holds a model on an
  MI50 from 90 °C until 80 °C. `magbot pin-all` gives existing VMs the host's
  CPUs.
- Robustness: a registry or message file that cannot be read stops the start
  instead of counting as empty; save and restore of a VM never delete the last
  good disk; rollback restores the same list of files a deploy installs; owner
  changes in `access.json` count at once; the relay forgets a removed VM's key.
- The page is a workspace: the bot on the left, the chat in the middle, the
  bot's computer (live browser, terminal, files, steps, "Verwalten") on the
  right from 900 px on, all as sheets on the phone. The steps of a task show
  input, output, runtime and error; approvals and logins jump to their card.
  Server and rights are unchanged. New test: `test_workspace.py`.
- Videos: "Neu generieren" opens the part's text (with what is spoken) to be
  changed first, and says so when that part is already being made. "Vorschlag"
  writes what could happen: a small local model on the CPU looks at the
  picture or the end of the video and knows the texts of the parts before
  (`/api/video/suggest`); what is spoken in it always stands in quotation
  marks. "Fortsetzen" is also in the folder of files. By hand
  on a host with H3: `ops/video/h3/fetch-director.sh` once (3.4 GB).
- Settings: the bot's computer is in one place (a tap on the bot, "Verwalten"),
  the switch for thinking is gone (measured: slower, no better), and old
  fields leave `settings.json` and `bots.json` at the start.
- The stack is one chat with one capable assistant (Chris, 2026-12-25: state
  of the art, no gimmicks, simple settings). The room's engine went from 4,936
  to about 2,500 lines, the page lost a third, the repository about 23,000 net.
  - Gone: turns of the bot's own and PASS, its will, narrator and self-image,
    the notebook of skills, the browser-goal driver, 3D scenes and films
    (`mag-scene`), dubbing of videos, the card vault, approval rules per kind
    and money limits, per-tool plugin bindings, file and event routines,
    picture descriptions, a voice per speaker, the media filter, the
    screen-awake switch, `/api/self-orientation`, `/api/pay`, `/api/skills`.
  - The bot looks before it answers: temperature 0.3, a reminder at the
    question, and an invented terminal output or source is taken back and
    looked up for real. A web search returns less than half the text, so the
    answer comes sooner.
  - The settings are one sheet with four groups (assistant, rights, this
    device, system). Every switch saves at once and shows the saved value.
    Two room settings are left: `web` and `assist.auto`. Old ones are dropped
    when the room starts.
  - A tap on the bot in the header opens its computer (browser, terminal,
    files). While it works the send button stops it.
  - The bot no longer waits for the graphics card: on 2026-12-24 it slept in
    the shell for hours after ordering a 3D model, ordered it again and
    blocked the chat. Waiting commands and repeated orders are refused while a
    job is under way, a step that brings the same result over and over ends the
    turn, and a turn never ends without a word.
  - The system prompt and the tool list are 10 KB instead of 38 KB, so the
    first answer after a change starts minutes earlier on the CPU.
  - `test_page.py` clicks through the page of a real room in a real Chrome:
    header, every setting, jobs, memories, an answer, Stop.
  - By hand on an existing host: nothing; the deploy retires `mag-scene`.
- A video is made by all three MI50 at once (Chris, 2026-12-24: render speed
  to fit the host's hardware). Until now one card made the clip and two
  stood by. The first card keeps the graph and hands the other two their
  share of every big step: the matrix products by tokens, the attention by
  heads (`ops/video/h3/three-cards-ggml.patch`, `three-cards.patch`,
  `GGML_CUDA_MGPU=0,1,2` in `mag-h3d.service` and for sd-cli).
  - Measured as jobs of Idol's line with the words and seed of jobs made
    before: a 5 s clip (864x480) takes 250 s instead of 529 s, a 10 s clip
    (640x640, from a picture) 722 s instead of 1656 s.
  - The values are the ones a single card computes (a whole step compared
    value by value: none different). The shares tune themselves to what each
    card gets done.
  - Each card stays at 72 W and works about two thirds of the time: a 5 s
    clip leaves the hottest card at 66 °C, where the one card reached the
    first clock limit (82 °C); a 10 s clip still reaches it, no hold.
  - `mag-h3d` runs on CPUs 28-41 with 14 threads (was 28-55 with 28): its
    work is on the cards, and 42-55 are the hyperthreads next to the model.
  - The worker's "how busy is the card" is the busiest of the MI50s.
  - `ops/video/h3/build.sh` has to be run once on the host for the new h3d
    (done on mag).

- The model runs on the second processor (Chris, 2026-12-24): cores 14-27 with
  the memory of NUMA node 1 instead of cores 0-13 and node 0. The first
  socket has DIMMs in two of its four memory channels, the second in all
  four, and generation is bound by memory bandwidth: measured on this host,
  the same model writes about 1.5 times as fast there. Cores 0-13 are now
  the ones kept free; backups moved to the mirror side (CPUs 28-41, node 0).
- The one model is NVIDIA Nemotron 3.5 Lightning 30B-A3B (Q4_K_M, bartowski
  GGUF, with its MTP drafter) in place of Gemma 4 (Chris, 2026-12-24). Same
  bot ID `lena`, port and cores; the room shows it as "Nemotron".
  - It reads text only: the bot no longer sees pictures in the chat.
  - Its state is a hybrid of state-space layers and attention. The launcher
    therefore keeps the server's context checkpoints and drops
    `--cache-reuse`: with it the server went on from a checkpoint of the old
    log after a cut. After a cut the room restores the saved system prefix,
    so only the kept tail is read again.
  - What the room reads when markup arrives raw is this model's: ChatML
    turns, `<tool_call>` with `<function=…>` and `<parameter=…>`, `<think>`.
    Gemma's channel and tool-call tokens are no longer known.
- One save per bot VM (Chris, 2026-12-24: Claude decides): each new save
  removes the older ones, the switch `keep_saves` is gone. The nightly save
  stays, so there is always one state of the VM to go back to, about 9 GiB
  instead of 36.
- The whole-system backup runs on request only (Chris, 2026-12-24: "Alte
  Backups löschen"): `mag-backup-system.timer` is gone, so the weekly copy
  of about 70 GiB onto mag's own disk does not come back. "Gesamtsystem
  sichern" in the settings and a bot's `backup` with scope `system` work as
  before. Daily data backups, the monitor, the restore test and the nightly
  VM saves are unchanged.
- Fewer parts (Chris, 2026-12-24: "Keine Sicherungen und keine Archive mehr",
  "Komplexität reduziert"), host side:
  - The Gitea Actions runner is gone (`ops/runners`, `.gitea/workflows`,
    `mag-gitea-runner.service`): it never ran a job. CI runs on GitHub. Gitea
    stays.
  - Backups: the kind `clear` with its timer, unit and sudoers rule, the
    weekly `retain` step (it only printed a line), the offsite and S3
    remnants, the old `MAG_BACKUP_REPO` checks, the test switches without
    tests and `config.env.example` are removed. `/var/lib/mag-deploy` and
    `/var/lib/mag-private-cutover` are no longer copied. A restore takes
    `manual` snapshots by name. Daily, weekly, monthly, deploy, chat and
    system backups, the restore test, the monitor and the VM saves are as
    before.
  - The audit web proxy is one file: the log writer and the redactor are in
    `mitm_audit_addon.py`; the Python gateway beside them, replaced long ago
    by the C++ `mag-audit-gateway`, is removed.
  - nginx: the webhook location `/mag-ci/github` (nothing listened behind it)
    is removed.
  - Removed: `ops/gitea/mirror-github.sh` (there is no mirror),
    `ops/video/h3/check*` (one-off kernel checks), `ops/spawnbot` and
    `ops/despawnbot` (`magbot spawn` and `magbot despawn` do it),
    `cpu-perf.service` (`mag-cpu-tune.service` sets the governor), the
    transition lines in `ops/deploy.sh`.
  - Retired weights, state, VMs and their archives were deleted on the host;
    nothing retired is kept. The documents say so, name one model, the 72 W
    power cap of the MI50 and every unit of the host, and point to
    `.github/workflows/ci.yml` for the checks.
- Fewer parts, room and page (2026-12-24):
  - Room: no stored logins (nothing could store one), no screenshots of
    browser steps or for a goal, no `read_image` tool and no written
    descriptions for a bot without eyes (the bot sees its pictures; a picture
    is described once after the answer, for the page and for scenes), no
    gpt-oss markup, no depth of thought (`effort`), no `s23_screenshot`, no
    routes without a caller (`POST /api/vm/<bot>/run`, `POST /api/stt`,
    `GET /api/version`), no branches that needed a second bot, no migrations
    that have run. Switches nobody set are fixed values now
    (`MAG_ROOM_MAX_STEPS`, `MAG_ROOM_RUN_BUDGET_S`, `MAG_ROOM_TOOL_TIMEOUT_S`,
    `MAG_ROOM_MAX_TOKENS`, `MAG_ROOM_GOAL_TEMP`/`_TOP_P`/`_TOP_K`,
    `MAG_ROOM_IMAGE_TOKENS`, `MAG_ROOM_RECOVERY_TOLERANCE`,
    `MAG_ASSIST_APPROVAL_S`, `MAG_MCP_TIMEOUT_S` and others).
  - Page: no highlight library (it was loaded and never called), no logins
    card, no depth-of-thought select, no step path outside a group, no dead
    CSS, no exports nobody reads, no guards for what every browser has.
- One model (Chris, 2026-12-23): the room has one bot, "Gemma", and the host
  one model server, original Gemma 4 26B-A4B-it QAT UD-Q4_K_XL on the CPU
  (NUMA0, :8191, MTP, vision; internal ID `lena`, which the Kern training's
  freeze hook names). Retired: Noah (DaisyRose 27B), Ultron
  (Qwen 3.8 27B on an MI50), the Qwen4 catalog entry and the GLM-5.3/Maya
  switch. The audit gateway knows one backend. A fresh room starts with one
  bot. `ops/ci/check.sh` refuses a second bot or a catalog.
- Clean from the page to the model (Chris, 2026-12-23): everything that only
  existed for a second bot or a second model is out.
  - Room: every message of Chris is for the bot. No @mentions, no addressing
    by name, no "du nicht", no lead between bots, no rounds of bots answering
    each other (`bot_rounds`, `MAG_ROOM_BOT_ROUNDS`), no peer review
    (`goal_peer_review`), no separate contexts per bot, no backend switch, no
    hardware profiles, no request shaping for Mistral or DaisyRose.
    `group_dispatcher.hpp` is `reply_filter.hpp`.
  - Eigenständigkeit stays (`auto_chat`, `pass_enabled`,
    `auto_chat_visible`): between two own turns the bot now rests
    `MAG_ROOM_AUTO_CHAT_INTERVAL_S` from the end of the last one. A correction
    after a finished browser task takes it up again without addressing.
  - Page: no mention picker and chips, no whisper, no settings for talk
    between bots, no GPU states.
  - Model layer: `mag-modeld` runs CPU llama.cpp servers and nothing else. GPU
    bots, variants, the mode switch, hardware profiles, local model folders,
    drafter builds, the MI50 launcher and guard, the Maya units and scripts,
    the gfx906 build and patch, the benchmarks and their documents are
    removed; the installer has no transition code.
  - Idol: the queue no longer yields to or preempts a chat model on the MI50;
    one lock, one line.
  - Host (by hand, once): the retired weights, the old model layers'
    configuration and state, dead room state files, the retired speech files
    and the saves of retired VMs were deleted on 2026-12-24 on Chris's order.
- Promptgraph for Grok: `mag-promptgraph-mcp` runs Promptgraph's MCP server
  over HTTP on 127.0.0.1:18791 (sandboxed, loopback only, CPUs 28-55), public
  through the Gitea Funnel as `https://mag.tail3e02ae.ts.net/promptgraph/mcp`
  so Grokbot and grok.com Connectors can use it. Its key is
  `/etc/mag-stack/promptgraph-mcp.env` (made on first install, root 0600);
  without it the server answers 401. Over HTTP Promptgraph touches no files on
  the host and returns the files in the answer. The files come from
  https://promptgraph.de and must match `ops/promptgraph/promptgraph.lock`
  (`update-lock.sh` renews it). Installed by `ops/deploy.sh`; the location
  goes live with `apply-gitea-funnel.sh`.
- Ultron (Qwen 3.8 27B Q6 on the MI50): context 16384 -> 65536, room budget
  12000 -> 49152, so long room turns no longer exceed the context.
- Agent loop: before every model call the room counts the whole prompt
  (system prompt, tool schemas, history, tool results, request-local cues)
  with the server's own chat template and tokenizer (`/apply-template`,
  `/tokenize`); images count by their size (one token per 28x28 px, at least
  280). A server without these endpoints gets the old byte estimate with a 15%
  margin. The budget is `min(room_ctx, ctx - 8192 answer - 8192 reserve)`
  (Ultron: 49152). Over it, the history is cut to 40960 tokens first, then
  long tool results to about 4096 tokens each (older ones to 1024); the
  order, the goal and every tool call with its result stay. What still does
  not fit ends the turn with a clear message, the order stays open. A server
  that refuses a prompt as too long names its real context; the room fits
  the next prompt to it. An answer writes at most 8192 tokens
  (`MAG_ROOM_MAX_TOKENS`, default now 8192). The audit gateway does not log
  the counting requests (the chat request that follows is logged in full).
- forma (B-rep CAD, GPL-3.0-or-later) for the bots as a plugin: built from its
  pinned source (`ops/forma/forma.lock`, `bootstrap.sh`), `mag-forma` serves
  forma's MCP server over HTTP on 127.0.0.1:8797 with its own health check.
- forma without the settings: the room connects it at start
  (`MAG_ROOM_FORMA_URL`) and gives it to every bot once (approval `auto`);
  what the owner takes away or removes stays away. The bots are told to build
  parts, STL and prints with forma, never as an HTML preview, and read the
  Forma-Pipe rules with a tested example. A forma call a local model writes
  into its text instead of making it is recovered; the same failing plugin
  call is not repeated in a turn.
- An exported STL (or GLB, 3MF, STEP, PNG) is a file in the chat under the
  bot's answer (MCP embedded resource, up to 40 MB per call).
- forma in the central audit log: every session and call (bot, tool,
  arguments, outcome, duration, files with SHA-256) in `/var/log/mag-audit`.
- Noah's DaisyRose 27B Q6_K has its Hugging Face URL and size; modeld says
  which file is missing instead of "size unknown" and since when a bot is in
  its state; `ops/health.sh` names what needs attention.
- Jobs again, per bot: each bot's sheet lists its recurring jobs (and the
  VM they run in), the settings all of them; set up, change (name, what,
  when, bot), pause, run now and delete right there. The bots use the same
  jobs through their `routine` tool, now also with `update`.
- Reading aloud: never fewer than five steps (#562), parts by sentences and
  a start with enough made ahead (#563).
- A step card says in words what the bot asked for and what happened, not
  the hint meant for the bot (#564).

## 5.4.0 (2026-11-13)

- Reading aloud is Supertonic 3 again, now in the client alone: the browser
  fetches the model from Hugging Face and the runtime from jsDelivr (pinned,
  SHA256), once into Cache Storage; the room serves nothing for it. Piper
  (5.3.0) sounded robotic and is gone (#560).
- A login card is the bot's browser itself, live in the chat over its UDP
  link (WebRTC) and usable right there (tap, type, keyboard, also on the
  phone): Chris logs in himself and taps "Angemeldet, weiter". The login and
  code forms, the room filling them in and the static picture are gone
  (`/api/login`, `tools::login_form`); a pay card shows the live browser too
  (#559).
- H3 does what Chris asked: the rewriter formats and translates, invents
  nothing and drops no line (#558).

## 5.3.0 (2026-11-13)

- Reading aloud in the client alone, on the phone and the desktop: Piper
  voices (onnxruntime-web in WASM, espeak-ng) instead of Supertonic 3, each
  voice German and English (Kerstin, Ramona, Thorsten, Karlsson; Alba and Joe
  in English), picked by the language of the text. The browser fetches about
  63 MB per voice and 33 MB of runtime once from jsDelivr and Hugging Face,
  pinned by SHA256, and keeps them; the room serves, installs and records
  nothing for speech any more (`/tts/`, `/api/tts/stat`, `ops/tts` removed;
  `/opt/mag-tts` stays on disk).
- A new message does not cancel the system prefix being evaluated, so it is
  saved and the next trash restores it (#555).

## 5.2.1 (2026-11-13)

- The MI50's power cap is 78 W (Chris, 2026-11-13, 17:52; 82 W in 5.2.0);
  `ops/idol/power-cap.sh` only lowers it and never writes more than 78 W.
- H3 prompts in MiniMax's own form (the model card's "Context IR"), speech as
  its guide writes it (#552).

## 5.2.0 (2026-11-13)

- Teilen in every message's ⋯ menu and in the file preview: the files through
  the phone's own sharing (Web Share), else a download; words are shared or
  copied (#545).
- H3 videos are decoded by madebyollin's tiny autoencoder `taeh3` (MIT): seconds
  instead of about two minutes per 5 s clip (#548).
- H3's linear layers are ggml's MMQ again: the own W8A8 GEMM of #544 brought no
  speed (#550).
- The MI50's power cap is 82 W (Chris, 2026-11-13; 73, 85 and 100 W for a while
  that day, #546, #547, #549); `ops/idol/power-cap.sh` only lowers it and never
  writes more than 82 W.

## 5.1.0 (2026-11-13)

Videos with sound by HyperFlow H3, painted 3D models, and a chat whose every
message can be deleted; 41 pull requests since 5.0.0 (#502–#542). A 5.0.0 host
is updated with `ops/deploy.sh`; for videos the owner runs
`ops/video/h3/fetch.sh` and `ops/video/h3/build.sh` once (licence).

- The MI50's power cap is 78 W instead of 72 W (Chris, 2026-11-13);
  `ops/idol/power-cap.sh` still only lowers it and never writes more than 78 W
  (#532).
- Videos with their sound: HyperFlow H3 Flash (MiniMax H3, licensed to the
  owner personally; never fetched by the installer) replaces Wan 2.2, natively
  on ROCm/HIP on the MI50, 4 steps at 480p, 5 s by default (#518, #521, #522).
  gfx906 kernels of its own: attention with int8 Q·Kᵀ (v_dot4) and one Q scale
  per row, RMSNorm with the AdaLN modulation in one pass, the VAE's Conv3d as
  an implicit fp16 GEMM (#524, #526, #528, #529); `h3d` keeps H3 loaded between
  clips and lets go of it for 3D and pictures, finds its weights through hard
  links and is asked to load only another model (#530, #531, #536); an H3 clip
  is resumable like 3D and pictures: a restart (deploy, h3d, reboot) goes on
  after its last finished step, or only decodes (#535); „Fortsetzen“ at an H3 video (and `video_generate`
  with `continue`) makes a new part from its last frame and joins the whole
  video without a seam in one new message (#538), and never meets a worker
  that takes the video for a picture (#539); H3's own special tokens and
  speech in its form (#541).
- Photo to 3D: TripoSG's shape as its own scripts make it (no bust cut, hard
  mask, full picture), painted from six sides by MV-Adapter on SDXL, the views
  made twice as large by Real-ESRGAN as MV-Adapter's texture script does; a
  fresh host fetches the paint weights in its installer (#519, #520, #523,
  #525).
- Browser: the room finds the login form itself, logins are kept sealed and
  offered again, a two-step login gets a code card, and the header says when
  a bot waits at a login or a checkout (#514, #515, #516).
- Bots: the bot at work keeps its task when Chris writes; a bot at a login
  page is sent to `browser_login`; consent is not for opening, reading or
  logging in and does not make a bot the lead; the bot that stands back ends
  at once; the goal driver stops at a no from Chris and at a refusal on
  purpose (#508–#512, #517).
- Routines: a new file in a bot's VM sets an event routine off (#507).
- Scenes: lips follow the sounds of speech (`phonemes.py`), moving parts are
  found along the folds of the surface, the room of a photo stands at once
  when no bot can name its objects (#504, #506, #517).
- Reading aloud: after a reload the newest answers speak at once (#503, #505).
- Chat: English twin lines, written-out tool calls and text approvals are not
  shown, also in old messages; a camera photo that does not arrive is said in
  words (#502, #513).
- Chat: every message (Chris's, a bot's, picture, video, 3D, file) has the
  same row with ⋯ and „Nachricht löschen“, always in sight; a running job can
  be deleted too (#527). Code longer than 12 lines folds like a step, and a
  tool call or a scene a bot writes into its text as JSON is taken out and the
  bot is sent to make the call for real (#533, #537). The room's markers
  (`[[MAG:WEITER]]`) and a lone PASS never reach the chat, also after a step
  or a restart (#540); the label of „Fortsetzen“ sits in the middle of its
  button (#542).
- CI on GitHub green again (#517).

## 5.0.0 (2026-11-12)

The stack as it runs on mag now; 575 commits since 4.0.4.

- New room core: mobile-first UI, one message model, real trash, @mentions,
  pause and switch-off per bot, reset to the first day, bots talking to each
  other, a model's thoughts never shown.
- Two CPU-only bots: Lena (Gemma 4 26B-A4B with vision) and Noah (gpt-oss
  120B), supervised by mag-modeld; the MI50 belongs to Idol alone (72 W).
- Bots work: their own VM with a browser they use like a person
  (`browser_look`, numbered elements, keys, waits), logins and payments as
  Chris's cards, a sealed card vault, approvals per action with an auto mode
  and a sealed journal, routines, a goal driver, one bot per task, skills,
  plugins (remote MCP), phone tools, live HTML pages and bot sites.
- MI50 queue (Idol), reboot-proof and reorderable: photo to 3D with
  TripoSG's whole shape and the photo as texture, object selection (SAM 2),
  whole rooms from a photo (depth), pictures from words (FLUX.2 klein),
  videos from pictures (Wan 2.2).
- Scenes (Blender on the CPU): every body type found by itself (two legs,
  four legs, birds, fish and snakes, insects, vehicles, things), about 150
  recorded motions, IK poses, hands, faces with MediaPipe, lips in step with
  voices made on the device, climbing and parkour, fights, parts that open,
  camera moves, films on request.
- Local dictation (Parakeet, mag-stt) and reading aloud in the browser
  (Supertonic 3).
- Files: one folder for every file of the chat, real previews, ZIP.
- Backups: room/Gitea nightly, every bot VM nightly with restore, backup on
  request in the chat, the whole system for new hardware with its restore.
- Self-contained: `sudo ./install.sh` from this repository, host identity in
  `/etc/mag-stack/host.env`, secrets only from templates, third-party parts
  pinned with checksums (Chrome, mitmproxy, ROCm torch, the venvs, Go),
  `--probe` for a trial install; a fresh droplet installed in one run
  (PROBE OK).
- Removed: the coding room, DeepSeek/Qwen/Ornith/GLM/Flint, Piper, Caddy,
  the Python gateway, the self-updater, the GitHub runner, Pages and other
  leftovers.

## 4.0.4 and earlier

See the GitHub releases `mag-stack-4.0.0` to `mag-stack-4.0.4`.
