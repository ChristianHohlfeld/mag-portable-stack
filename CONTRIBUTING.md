# Contributing

MAG lives in this repository. Read [`AGENTS.md`](AGENTS.md) first: it holds
the rules for models, deploys, the room and the bots' execution contract.
How the parts fit together: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Build

C++17 with CMake and Ninja. On the production host every build and job runs
on CPUs 28-55; the physical cores 0-27 belong to the models.

```bash
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
taskset -c 28-55 ninja -C build
```

Build dependencies (Ubuntu 24.04): `ninja-build`, `cmake`, a C++17
compiler, `libssl-dev`, `libcurl4-openssl-dev`, `libicu-dev`, `jq`; Go for
`mag-room/webrtc` (built by `ops/deploy.sh`). The test steps also use
`python3-numpy`, `python3-scipy`, `python3-pil` and `node`. For PDF
extraction and OCR in the room suite, install the same packages as CI
and the server installer, including the German and English OCR data.

```bash
sudo bash ops/install/bootstrap-room-ocr.sh
```

The release targets are listed in `ops/build-targets.sh`. `mag-stt` builds
without its recognizer unless `MAG_TRANSCRIBE_SRC` and
`MAG_TRANSCRIBE_BUILD` point at the build of `ops/stt/bootstrap.sh`.

The page is plain JavaScript without a build step. Every dependency is
vendored under `mag-room/web/static`; the page loads nothing from outside
the release.

## Checks

CI runs the steps in `.github/workflows/ci.yml` on GitHub for every pull
request and push to `main`: the build, the static checks
(`bash ops/ci/check.sh`), the tests of the model supervisor, the workers, the
page and the room, and gitleaks over the whole history. That file is the
list; nothing else restates it.

Run `python3 mag-room/tests/test_native.py` after changes to HTTP,
scheduling, persistence or room routing, and
`python3 ops/models/tests/test_modeld.py` after changes to the model
supervisor. The room tests use a fake model, a fake guest runner and fake
workers; they do not prove that the deployed models or the browser in the
real VMs work.

## Pull requests

- One topic per pull request. Each one is deployed and checked live on its
  own.
- Branch from `main`; `main` is what gets deployed. Branches are short-lived.
- A pull request is merged as it is or squashed; small changes also go to
  `main` directly. Either way the subject says what changes, in plain words,
  for example `Room for one bot: no addressing, no bot rounds, no peer review`.
- Merge when CI is green.
- Describe what is there now; leave no dead code, retired units or old
  documentation behind.

## Never in a pull request

- secrets, tokens, credentials, raw transcripts or chat content;
- deleting a model file, or starting or stopping a model from a pull
  request, a deploy hook or a cleanup script (`mag-modeld` owns the models);
- anything that raises the MI50 power cap or gives the card to a bot model
  or a scene;
- Docker, or the old Python/ComfyUI/Open-WebUI/Ollama stack;
- motion data or models whose terms forbid commercial use or passing them
  on: this repository is public.
