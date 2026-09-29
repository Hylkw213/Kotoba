# Local Speechify

A fully local "Speechify": upload a PDF or EPUB, get clean extracted text
split into segments, synthesized by a locally-running TTS model (your
choice of engine/voice), and played back in the browser with the spoken
text highlighted as it plays — streaming audio as soon as the first
segments are ready. Whole documents can also be exported as an M4B/MP3
audiobook. No cloud calls at inference time; everything runs in Docker
Compose on your own GPU.

Status: **M0–M5 done, M6 engine half done** (Kokoro, Chatterbox, and
Qwen3-TTS all verified end-to-end on a real ROCm GPU; Hume TADA is an
`experimental`-profile engine with a documented, non-ROCm-specific failure
— see "Engines" below). See `CLAUDE.md` for repo conventions and
`PROGRESS.md` for the full milestone-by-milestone handoff (bugs found on
real hardware, exact verification evidence, open items).

## Installation

### Desktop app (recommended)

Kotoba ships as a Linux desktop app: install it, open it, close the
window and everything stops — no terminal, no background processes, no
tray icon.

**Prerequisites**: Docker Engine, with your user in the `docker` group.
The app checks for this and tells you what's missing, but you can also
set it up first:

```sh
# Arch
sudo pacman -S --needed docker && sudo systemctl enable --now docker

# Debian / Ubuntu
curl -fsSL https://get.docker.com | sudo sh

# Fedora
sudo dnf install docker && sudo systemctl enable --now docker
```

```sh
sudo usermod -aG docker $USER
newgrp docker          # or log out and back in
```

**Download**: the `.AppImage` (any distro), `.deb` (Debian/Ubuntu) or
`.pacman` (Arch) package from
[GitHub Releases](https://github.com/Hylkw213/Kotoba/releases) — *not
published yet; the app is still being built (see
`docs/architecture/decisions/0025-electron-desktop-app.md`)*.

**Open Kotoba.** The first launch pulls the app's Docker images (a few GB
on CPU, more with an AMD GPU) and can take a few minutes; after that it
starts in seconds. **Close the window and the whole stack stops** —
nothing keeps running and nothing starts at login.

**Data** lives outside any app folder, at `~/.local/share/kotoba/data`
and `~/.local/share/kotoba/models` (`$XDG_DATA_HOME/kotoba` if that's
set), so it survives an app update or reinstall.

**GPU**: an AMD card with ROCm support (`/dev/kfd`) is detected
automatically, same as the source route below. With no AMD GPU, Kotoba
runs on the CPU — the default voice, Kokoro, works that way but slowly.

**Updating**: install the new AppImage/deb/pacman over the old one; your
data isn't touched.

### From source (developers)

For developing Kotoba, or using engines beyond Kokoro (Chatterbox,
Qwen3-TTS), clone the repo and run it with `just` instead — see
`CLAUDE.md` for day-to-day conventions.

```sh
sudo pacman -S --needed docker docker-compose docker-buildx just git
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
newgrp docker          # or log out and back in

git clone https://github.com/Hylkw213/Kotoba.git
cd Kotoba
just up
```

The first `just up` takes 10-30 minutes because it builds the images:
about 21 GB with an AMD GPU, a few GB without one. After that it starts
in seconds. If anything is missing, it stops and tells you what to fix.
Run `just doctor` to see that check on its own.

**GPU:** an AMD card with ROCm support is detected automatically
(verified on RX 7900 XT/XTX). The host only needs the `amdgpu` kernel
driver, which Arch's kernel already includes. The ROCm libraries come
inside the images, so don't install `rocm-*` packages for this. With no
AMD GPU (Intel, NVIDIA or none), Kotoba runs on the CPU. The default
voice, Kokoro, works that way but slowly, and the larger engines aren't
worth it.

### Using it

| Command | What it does |
|---|---|
| `just up` | Start (builds whatever changed first) |
| `just down` | Stop |
| `just logs` | Follow the logs |
| `just doctor` | Check this machine is set up right |
| `git pull && just up` | Update |

To uninstall, run `just down`, then `docker image rm $(docker images
'audiobook-*' -q)`, then delete the folder. `data/` and `models/` are
written by containers running as root, so delete those with `sudo rm -rf
data models` first.

### Other distros

Not tested yet. Any Linux with Docker Engine, the Compose v2 plugin and
[`just`](https://github.com/casey/just) should work. Install those and git
with your package manager, then `git clone` + `just up` as above. On
Debian/Ubuntu that means Docker from
https://docs.docker.com/engine/install/ and `sudo apt install just`. No
`just`? Then `./scripts/up.sh` does the same as `just up`.

### What `just up` does

In this order:

- **Checks the host** (`just doctor`, which you can also run on its own) and
  stops with a fix-it hint if Docker, Compose, permissions, disk or ports
  aren't right.
- **Configures `.env`**: GPU or CPU mode and your GPU device groups. All of
  this is detected automatically.
- **Builds the images.** The first build downloads torch: about 21 GB of
  image with a GPU, a few GB on CPU. Allow 10-30 minutes, depending on
  your connection. Later runs reuse the cache.
- **Starts the app** and waits until it answers.

Then drop a PDF or EPUB into http://localhost:8000 and press play once it's
extracted. The first playback downloads the Kokoro voice model (~0.3 GB)
from Hugging Face and loads it, which takes under a minute.

### Notes

- **Disk**: the shared base image is ~21 GB on ROCm (much smaller on CPU),
  and each extra engine adds ~1-3 GB plus its weights in `./models`
  (see "Model downloads").
- **Privacy/network**: every port binds to `127.0.0.1` and there is no
  auth; this is a single-user app. The api container bind-mounts your
  home directory so the library-folder import can read ebooks from
  anywhere under it (see `docker-compose.yml`).
- **Pre-pulling weights** for offline use: `just models`, then set
  `HF_HUB_OFFLINE=1` in `.env`.

### More engines and development

To bring up the other engines (each is its own Compose service, not
started by `just up`):

```sh
docker compose up -d --build engine-chatterbox   # :8102, MIT, 4-6 GB VRAM
docker compose up -d --build engine-qwen3tts     # :8103, Apache-2.0, 4-8 GB VRAM
```

Hume TADA sits behind the `experimental` Compose profile (see "Engines"
below for why) and needs an extra `--profile` flag on every compose
invocation that should include it:

```sh
docker compose --profile experimental build engine-tada
docker compose --profile experimental up -d engine-tada   # :8104
```

Other `just` recipes: `just down`, `just dev` (api with source mounted +
`uvicorn --reload`, engine-kokoro unchanged), `just logs`.

For frontend development, run the API as above and the Vite dev server
separately (`cd apps/web && npm install && npm run dev`) — its dev
server proxies `/api` to `localhost:8000` (see `apps/web/vite.config.ts`).

## Reader

**PDF and EPUB**: both are dropped/uploaded the same way; each document's
Library entry shows a `PDF`/`EPUB` badge and, for EPUB, "N sections" in
place of "N pages" (`page_count` there is the EPUB's spine-document count,
not a print page count).

**Skip toggles**: the player bar has "Skip: Captions / Footnotes / Tables /
Front matter" checkboxes next to the speed selector. Each toggles a
per-document setting (`PATCH /api/docs/{id}/settings`) that excludes
blocks of that kind from playback — toggling one mid-playback doesn't stop
or rebuffer audio, it just takes effect from the next chunk onward. "Front
matter" (copyright page, bylines/affiliations, dedication — the `metadata`
block kind) is **on by default** for new documents, unlike the other three
toggles, which all default off — so an EPUB doesn't start by reading its
copyright page aloud.

**Keyboard shortcuts** (active whenever a document is open and the focus
isn't in a text field):

| Key | Action |
|---|---|
| `Space` | Play / pause |
| `←` / `→` | Previous / next sentence |
| `Shift+←` / `Shift+→` | Previous / next chapter |
| `↑` / `↓` | Speed up / down (0.1 steps) |
| `?` | Toggle this shortcut list |

**OS media controls**: play/pause/chapter-skip/seek±10s also work from hardware media keys, a Bluetooth headset, and Linux MPRIS (`playerctl`), via the browser's Media Session API.

**Default voice**: new documents no longer start with "Choose engine" —
they pick up an app-level default (`Kokoro · Heart` at 1.0×, front matter
skipped, out of the box) from `GET /api/settings`, applied once at upload
time. Change the defaults from the ⚙ Settings button in the sidebar
header (`PUT /api/settings`): a voice picker for the default engine/voice,
a default speed selector, and default skip toggles, all applied only to
documents uploaded *after* the change — a document you're already reading
keeps its own settings, changeable as always from the player bar.

**GPU sharing**: the same ⚙ Settings dialog has a **GPU** section — Full /
Shared / Paused, applied immediately (not just to future uploads, unlike
everything above) — see "GPU sharing" under Configuration below for what
each mode does. When `paused`, a sticky notice appears in the sidebar
("Synthesis paused — GPU free for other apps") with a one-click Resume.

**Re-extract**: each Library item has a ↻ button that re-runs text
extraction against the document's already-stored source file (`POST
/api/docs/{id}/reextract`) — use it after a `textpipe` improvement to
rebuild a document's chapters/blocks without delete + re-upload, which
would otherwise lose its engine/voice/speed/skip settings, reading
position, and cached audio. Settings are preserved; the reading position
is kept only if its sentence id still exists in the freshly re-extracted
text (block/sentence ids are positional, so any change in block
count/order upstream of it renumbers everything after) and is cleared
otherwise; cached audio for chunks whose text is unchanged (same
`text_hash`) stays usable. The item shows `EXTRACTING` until it finishes.

**Export**: the ⬇ Download button opens a dialog to export the whole
document as an M4B (chapters) or MP3. Exports are always produced at
1.0× — regardless of the document's live playback speed — since 1.0× is
cheaper to synthesize (no `ffmpeg atempo` derivation pass) and lossless,
and every audiobook app already has its own speed control.

## Configuration (`.env`)

Copy `.env.example` to `.env` and adjust. Compose reads `.env`
automatically for `${VAR}` substitution in `docker-compose.yml`.

| Var | Default | Effect |
|---|---|---|
| `ENGINE_DEVICE` | `cuda` | `"cuda"` (ROCm reports itself as the CUDA device API — this is correct, not a typo) or `"cpu"`. Forwarded to every engine container via `x-engine-common`'s `environment:` block (GPU overlay in `compose.gpu.yml` overrides to `cuda` on a detected ROCm host). |
| `ENGINE_IDLE_UNLOAD_S` | `900` | Seconds of inactivity before an engine unloads its model (`0` = never). Read by each container's own watchdog (`engines/common/server.py::_EngineState._idle_watchdog`); forwarded to every engine container via `x-engine-common`'s `environment:` block. This is a *per-container* timer keyed off `/synthesize` calls, not a `coresident`-aware one — `coresident` (`apps/api/app/engines.yaml`) only affects the API's own arbitration (`EngineManager.acquire`: which *other* loaded engine to evict), never this watchdog, so Kokoro unloads on 900s of inactivity exactly like every other engine. See "GPU sharing" below for `gpu_mode`, the app-level control that's actually aware of Kokoro/coresident. |
| `HF_HUB_OFFLINE` | `0` | Set to `1` after `just models` has pre-pulled everything, to stop Hugging Face Hub calls at load time. Forwarded to every engine container via `x-engine-common`'s `environment:` block. The `api` container is unaffected either way — its own `Dockerfile` hardcodes `HF_HUB_OFFLINE=1` at build time, after prefetching `textpipe`'s sentence-splitter weights, and never touches this var. |
| `HF_TOKEN` | (empty) | Only needed for `engine-tada`: its LLM tokenizer defaults to the *gated* `meta-llama/Llama-3.2-1B` repo. See "Engines" → TADA below. Forwarded to every engine container (harmless empty default for the others, all of which use fully public weights). |

### When audio gets generated

Nothing is synthesized just because a book exists or was opened. Audio is
generated in exactly two situations:

- **While a document is playing.** Press play and the scheduler
  forward-fills ahead of the playhead (the reader posts priority
  requests as it goes; pausing, closing the document or navigating away
  stops it — the server also expires the "playing" mark on its own after
  ~15 min without a request). What's already generated stays cached, so
  the next play of the same passage is instant.
- **Books you opt in.** Each library card has a ▶ *Generate* button
  (■ *Stop* while active, with a "generating" badge) that sets the
  document's `background_synthesis` flag (`PATCH /api/docs/{id}/settings`),
  and the Library tab has **Generate all** / **Stop all** (`POST
  /api/library/background-synthesis`) for every ready library book. The
  scheduler then works through those books whether or not anyone is
  reading, at the pace the GPU mode below allows. The card's "N%
  generated" bar tracks progress; the button disappears at 100%.

Generated audio lives with the document in `data/docs/<id>/audio/` (per
engine/voice/speed) and is never regenerated unless the text changes (↻
re-extract) or you `just prune` it.

### GPU sharing

If the GPU is also used for other things (a game, most likely) while this
app runs, `⚙ Settings` → **GPU** has a `gpu_mode` switch, `PUT
/api/settings {"gpu_mode": ...}` under the hood (default `"full"`):

- **`full`** — the default: unbounded synthesis for the playing document
  plus every book set to *Generate* (see above); engines unloaded only
  per `ENGINE_IDLE_UNLOAD_S` above.
- **`shared`** — prefetch is capped to a couple of chunks past the
  reading position, only for the document actually playing (books set to
  *Generate* wait until you switch back to `full`), and every engine —
  Kokoro included — unloads after ~60s with no synthesis activity. Use
  this while gaming: it keeps playback gapless but hands VRAM/compute back
  quickly whenever you're not actively listening.
- **`paused`** — no synthesis at all; every loaded engine unloads
  immediately (this is what actually gets Kokoro to unload right away,
  unlike waiting out `ENGINE_IDLE_UNLOAD_S`). Already-cached audio keeps
  playing. The "I'm gaming *now*" switch — flip it before a session
  starts if you want zero chance of a chunk generating mid-game.

Switching modes takes effect immediately (no restart) and the Settings
dialog shows each loaded engine's live VRAM usage so you can see what's
actually held.

**None of this is a hard reservation.** ROCm gives this app no QoS or
preemption over a game sharing the same device — `shared`/`full` only
control whether the API *chooses* to run a `/synthesize` call, and while
one is running it competes for the same compute units a game is using
for as long as that call takes (seconds, not idle-timer minutes). `paused`
is the only mode that guarantees zero contention, because it guarantees
no synthesis call is ever issued in the first place.

## Model downloads

```sh
just models
```

Pre-pulls weights into `./models/hf` for every engine whose image has been
built (skips ones that aren't — see `scripts/download-models.sh`).
Approximate sizes:

| Engine | Weights |
|---|---|
| Kokoro | ~0.3 GB |
| Chatterbox | ~4 GB (Turbo checkpoint) + ~0.36 GB (`wav2vec2-base-960h`, shared forced-aligner used by every non-Kokoro engine) |
| Qwen3-TTS | ~4–8 GB (`Qwen3-TTS-12Hz-1.7B-CustomVoice`) |
| Hume TADA | **gated** — needs `HF_TOKEN` from an HF account that has accepted the Llama 3.2 Community License at https://huggingface.co/meta-llama/Llama-3.2-1B, *and* its image must be built first (`docker compose --profile experimental build engine-tada`); a prefetch failure here only logs a warning, it doesn't abort the script for the other engines. See PROGRESS.md's M6 section for the exact 401 and repo-id gotchas found getting this far. |

Once everything you need is pulled, set `HF_HUB_OFFLINE=1` in `.env` (see
"Configuration" above) to guarantee no engine container makes a network
call at load time.

## Engines

All engine containers speak one shared HTTP contract (`/health /info
/voices /load /unload /synthesize`, implemented once in
`engines/common/server.py`) and self-unload after `ENGINE_IDLE_UNLOAD_S` of
idleness (Kokoro excepted — it's coresident and stays loaded). The API
arbitrates GPU access: acquiring one non-coresident engine unloads any
other, so only one heavy engine is ever resident at a time (Kokoro can
share VRAM alongside it).

| Engine | License | VRAM (loaded) | Voices | Max chunk | Word timings | Port |
|---|---|---|---|---|---|---|
| **Kokoro-82M** | Apache-2.0 | <1 GB | 54 presets (`af_heart`, `am_michael`, …) | 300 chars | native | 8101 |
| **Chatterbox Turbo** | MIT | ~3.4–3.7 GB | zero-shot from a 5–10 s reference clip: 4 shipped CC0-provenance clips (see `engines/chatterbox/VOICES.md`) + user uploads | 300 chars | forced-aligned (CTC, `wav2vec2-base-960h`) | 8102 |
| **Qwen3-TTS-12Hz-1.7B-CustomVoice** | Apache-2.0 | ~4.45–4.56 GB | 2 presets: `Ryan`, `Aiden` | 300 chars | forced-aligned | 8103 |
| **Hume TADA-1B** | code MIT / weights under the Llama 3.2 Community License | ~2.5 GB (expected — never actually loaded, see below) | reference clip (2 shipped clips + user uploads) | 300 chars | forced-aligned | 8104, `experimental` profile |

VRAM figures are measured (`torch.cuda.memory_allocated` via `/health`) on
the dev host's RX 7900 XT — see `PROGRESS.md`'s M5/M6 sections for the raw
readings and RTF (realtime factor) numbers per engine.

**Hume TADA is experimental and, as shipped, fails to load**: its LLM
backbone's tokenizer defaults to the gated `meta-llama/Llama-3.2-1B` repo,
which 401s without an `HF_TOKEN` from an account that has accepted that
model's license. This was confirmed to *not* be a ROCm/AMD issue (identical
401 on `ENGINE_DEVICE=cpu`, before any GPU code runs). To unblock: accept
the license at https://huggingface.co/meta-llama/Llama-3.2-1B, generate a
token, set `HF_TOKEN=hf_...` in `.env`, then
`docker compose --profile experimental up -d --build engine-tada` and
retry `POST :8104/load`. Until then, `scripts/contract-test.sh
http://localhost:8104` passes the 6/9 tests that don't need a loaded model
and fails the 3 that do — that's the expected, documented state, not a
regression.

## Where data lives

```
data/app.sqlite                         # SQLite DB (WAL mode) — documents, chunk_audio, jobs
data/docs/<doc_id>/source.pdf|source.epub
data/docs/<doc_id>/text.json            # extracted chapters/blocks/sentences
data/docs/<doc_id>/chunks.json          # TTS-ready chunks + text_hash per chunk
data/docs/<doc_id>/extract.log
data/docs/<doc_id>/audio/<engine>/<voice>/<speed>/<chunk_id>.opus + .json
data/docs/<doc_id>/exports/<export_id>.m4b|.mp3

models/hf/                              # Hugging Face cache (HF_HOME), shared by every engine
models/voices/<engine>/<voice_id>.wav   # user-uploaded reference-clip voices
```

`data/` and `models/` are bind-mounted from the repo root (see
`docker-compose.yml`) — both survive `docker compose down`/`up` and any
image rebuild.

## Tests

- `just test` — `packages/textpipe` pytest (once present), `apps/api`
  pytest, `apps/web` `npm run test`.
- `just contract [url]` — the engine HTTP contract test suite against any
  running `engines/*` container. Defaults to Kokoro on `:8101`; e.g. `just
  contract http://localhost:8102` for Chatterbox.
- `just e2e` — the browser E2E suite (Playwright, headless Chromium), covers
  upload, extraction, playback, highlighting, chapter navigation,
  keyboard shortcuts, export to MP3, EPUB format, and skip toggles. Runs
  against a stack already brought up at `BASE_URL` (default
  `http://localhost:8000`); see below for CPU-host tuning. Defaults skip
  the slow engine-switch tests (`E2E_ENGINES=1` to run them).
  - **Browser E2E tests on CPU-only hosts**: timeouts were tuned on a GPU
    (~45x realtime synthesis); a CPU-only host synthesizes ~2.5x realtime.
    On a slow CPU, set `E2E_TIMEOUT_SCALE=8` to scale all waits up by 8x.
- `just smoke` — end-to-end: brings up `api` + `engine-kokoro`, uploads
  `samples/outline.pdf`, polls extraction, synthesizes the first chunk,
  `ffprobe`-asserts it's valid Opus audio with a word-level sidecar, then
  cleans the doc up. Can also run against an already-running server:
  `API_URL=http://localhost:8010 ENGINE_URL=http://localhost:8101
  ./scripts/smoke.sh`.
- `just prune [--yes] [--export-days N] [--data-dir DIR]` — reclaims disk
  space under `./data`: orphaned doc directories, stale audio (old speed
  variants, and voices no longer in use by any document), stale sidecars
  (after a re-extraction changes chunk text), and exports older than
  `--export-days` (default 30). **Dry-run by default** — prints what it
  would delete and the total bytes reclaimed; pass `--yes` to actually
  delete. Safe to run anytime the stack is up or down (it only touches
  files and the SQLite DB directly, no HTTP calls). Data written by the
  containers is root-owned; if deletions fail due to permission errors,
  run `sudo just prune --yes` or `docker compose exec api sh -c 'rm -rf /data/docs/<id>'`.

## Running tests on arch-server

`just remote <recipe>` runs any recipe on `arch-server` against a snapshot
of your current working tree (uncommitted changes included; `.gitignore`
respected, so no `node_modules`/`.venv`/`data`), in a dev checkout
`~/aldea/Kotoba-dev` there. First run bootstraps `apps/web`'s `npm ci`;
`uv` handles the Python side on demand.

```sh
just remote test        # full suite on the server (~3 min vs 10+ on the laptop)
just remote contract    # engine contract test against the server's kokoro
just remote-shell       # ssh into the dev checkout
```

The server needs `ffmpeg` (else the audio tests *skip*), `nodejs`+`npm`
(web tests) and `rsync` (exact incremental mirror; without it a tar
snapshot is used and stale files aren't removed):
`sudo pacman -S --needed nodejs npm ffmpeg rsync`. Don't run
`up`/`dev`/`smoke` through `just remote` while something else already
holds `127.0.0.1:8000`/`:8101` on the server.

`arch-server` is also where release builds run
(`scripts/release-images.sh`, `scripts/release-app.sh`) — see `CLAUDE.md`
and `docs/desktop-app-plan.md`. See CLAUDE.md's "Server power state"
section for waking it if it's suspended.

## Library folder

The Library tab (Settings → "Library folder path") scans a folder on your
machine for `*.pdf`/`*.epub` (other formats and KOReader's `.sdr` sidecar
folders are ignored) and imports each as a Library document — the api
container bind-mounts your home directory read-write (`docker-compose.yml`),
so any path under it works with no `.env` change. It runs once at api
startup and on the Library tab's **Rescan folder** button — there's no
file watcher. Syncs are serialized and a book is imported exactly once per
`library_book_id` (a sync also removes any duplicate imports it finds).
Extraction results live in `data/docs/<id>/` and are never redone unless
you press a book's ↻; at most 4 books extract at a time, the rest show as
**queued**, and anything that was mid-extraction when the api stopped is
re-queued automatically on the next start.

Deleting a document (either tab) moves it to the **Trash** tab instead of
removing it right away — a document's own ✕ button, and `DELETE
/api/docs/{id}`, are both soft deletes now (`documents.deleted_at`, see
`app/services/trash.py`). Restore it from Trash any time within 7 days;
after that a background purge (checked hourly) removes it for good — the
DB rows, `data/docs/<id>/`, and, for a Library book, the source file
itself off disk. A deleted Library book stays out of future syncs
(`library_ignored`) whether or not it's actually been purged yet, and
Restore un-ignores it too.

## Troubleshooting

- **`docker: permission denied`** despite being in the `docker` group:
  group membership is read at login/shell-start, so a `usermod -aG docker`
  doesn't affect shells opened before it. Either log out and back in, or
  run `newgrp docker` (drops you into a subshell with the new group active)
  before any `docker`/`just` commands.
- **Anything install-related**: run `just doctor` first; it names the
  problem and the fix.
- **GPU not detected / `torch.cuda.is_available()` is `False` in a
  container**: check that `/dev/kfd` and `/dev/dri` exist. Then check that
  `VIDEO_GID`/`RENDER_GID` in `.env` match `getent group video render`;
  they're rewritten on every `just up`, and `compose.gpu.yml`'s
  `group_add` reads them. As a fallback, set `ENGINE_DEVICE=cpu` in `.env`.
- **First GPU synth is very slow (tens of seconds to minutes)**: MIOpen
  JIT-compiles and searches for the fastest GPU kernels the first time it
  sees a given op/shape. `MIOPEN_FIND_MODE=FAST` (already set by
  `compose.gpu.yml`'s GPU overlay) plus the persisted `miopen_cache` Docker
  volume mean this only really costs you once — subsequent `/load`s reuse the
  cached search results and warm up in well under a minute. `POST /load`
  always runs a warm-up synthesis for exactly this reason (so the cost lands
  there, not on a user's first real chunk).
- **`miopenStatusUnknownError` on gfx1100**: seen (and fixed) during
  development — MIOpen JIT-compiles a dropout kernel for any `nn.LSTM`
  with `dropout>0`, and that kernel `#include`s rocrand headers the PyTorch
  ROCm wheel doesn't ship. The fix (zeroing any nonzero `LSTM.dropout`
  after `.eval()`, a no-op in eval mode) is already applied everywhere an
  `nn.LSTM` shows up (`engines/kokoro`, `engines/chatterbox`'s voice
  encoder) — if a *new* engine hits this, apply the same fix there.
- **`OfflineModeIsEnabled` / a 401 talking to Hugging Face when you thought
  everything was cached**: double-check `HF_HUB_OFFLINE=1` is actually set
  in `.env` and the container was recreated (`docker compose up -d
  <service>`) after setting it. If it's set and you still see this with
  Qwen3-TTS specifically: its
  `from_pretrained()` wrapper calls `huggingface_hub.model_info()` over the
  network to detect a base Mistral tokenizer *unless* it's handed an
  already-resolved local directory — `engines/qwen3tts/engine.py`'s
  `load()` already resolves the repo id via `snapshot_download()` first to
  avoid this; if you're seeing it, check that fix is actually in the image
  you built (`docker compose build engine-qwen3tts`).
- **TADA won't load**: see "Engines" → Hume TADA above — this is almost
  certainly the gated `meta-llama/Llama-3.2-1B` tokenizer, not a bug.

## Layout

See `CLAUDE.md` for repo conventions and the implementation plan's
"Repository layout" section for the full module map.

For the architecture rather than the file list, `docs/architecture/` holds
a Structurizr (C4) model of the whole system -- context, containers,
components, the end-to-end flows, the development deployment environment,
and 24 decision records covering why things are the way they are. `just
diagrams` renders it on http://localhost:8080; `docs/architecture/README.md`
says what each view answers.
