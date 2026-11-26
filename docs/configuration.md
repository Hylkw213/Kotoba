# Configuration

Two setups exist. The **desktop app** (what users run) needs almost no
configuration: GPU or CPU is detected, and settings live in the app's
Settings dialog. The **source/Docker stack** (`just up`, for developers) is
configured through `.env`. Sections below say which applies.

## GPU (desktop app)

An AMD card with ROCm support (`/dev/kfd`) is detected automatically; no
ROCm install is needed, only the normal `amdgpu` kernel driver. Your user
has to be in the `render` and `video` groups: if it isn't, Kotoba says so
and shows the command (`sudo usermod -aG render,video $USER`, then log out
and back in), or lets you run on the CPU instead. With no AMD GPU, Kotoba
runs on the CPU. The default voice, Kokoro, works that way, just slower. To
force one or the other, start it with `KOTOBA_FLAVOR=cpu` or
`KOTOBA_FLAVOR=rocm`.

## GPU (source/Docker stack)

An AMD card with ROCm support is detected automatically (verified on RX
7900 XT/XTX). The host only needs the `amdgpu` kernel driver, which Arch's
kernel already includes. The ROCm libraries come inside the images, so
don't install `rocm-*` packages for this. With no AMD GPU (Intel, NVIDIA or
none), Kotoba runs on the CPU. The default voice, Kokoro, works that way
but slowly.

`docker-compose.yml` is CPU-safe by default; the ROCm-specific settings
(`/dev/kfd`, `/dev/dri`, `group_add`, `MIOPEN_FIND_MODE=FAST`, ...) live in
the opt-in overlay `compose.gpu.yml`. `scripts/detect-gpu.sh` checks for
`/dev/kfd` and includes the overlay automatically (via `COMPOSE_FILE` in
`.env`; don't hand-edit that line) and writes the host's
`VIDEO_GID`/`RENDER_GID` into `.env`.

## `.env` options (source/Docker stack)

Copy `.env.example` to `.env` and adjust. Compose reads `.env`
automatically for `${VAR}` substitution in `docker-compose.yml`.

| Var | Default | Effect |
|---|---|---|
| `ENGINE_DEVICE` | `cuda` | `"cuda"` (ROCm reports itself as the CUDA device API; this is correct, not a typo) or `"cpu"`. Forwarded to every engine container via `x-engine-common`'s `environment:` block (the GPU overlay in `compose.gpu.yml` overrides to `cuda` on a detected ROCm host). |
| `ENGINE_IDLE_UNLOAD_S` | `900` | Seconds of inactivity before an engine unloads its model (`0` = never). Read by each container's own watchdog (`engines/common/server.py::_EngineState._idle_watchdog`); forwarded to every engine container via `x-engine-common`'s `environment:` block. This is a *per-container* timer keyed off `/synthesize` calls, not a `coresident`-aware one: `coresident` (`apps/api/app/engines.yaml`) only affects the API's own arbitration (`EngineManager.acquire`: which *other* loaded engine to evict), never this watchdog, so Kokoro unloads on 900s of inactivity exactly like every other engine. See [GPU sharing](#gpu-sharing) for `gpu_mode`, the app-level control that is aware of Kokoro/coresident. |
| `HF_HUB_OFFLINE` | `0` | Set to `1` after `just models` has pre-pulled everything, to stop Hugging Face Hub calls at load time. Forwarded to every engine container via `x-engine-common`'s `environment:` block. The `api` container is unaffected either way: its own `Dockerfile` hardcodes `HF_HUB_OFFLINE=1` at build time, after prefetching `textpipe`'s sentence-splitter weights, and never touches this var. |
| `HF_TOKEN` | (empty) | Optional; every engine uses fully public weights. Only raises Hugging Face's download rate limits. Forwarded to every engine container. |

Other environment variables: `KOTOBA_FLAVOR` (desktop, above),
`KOTOBA_ALLOWED_HOSTS` (api) and `ENGINE_ALLOWED_HOSTS` (engine): extra
accepted `Host` names, comma separated. Compose sets
`ENGINE_ALLOWED_HOSTS=engine-kokoro` because the api reaches the engine by
that name.

## GPU sharing

How hard the app works the GPU is set by Settings, **GPU** (also the Full,
Balanced and Paused pills in the player bar), `PUT /api/settings
{"gpu_mode": ...}` under the hood (default `"balanced"`). Switching modes
takes effect immediately (no restart), and the Settings dialog shows each
loaded engine's live VRAM usage.

- **`full`**: unbounded synthesis: the rest of the playing document plus
  every book set to *Generate* (see the user guide's
  [When audio gets generated](user-guide.md#when-audio-gets-generated)), on
  every engine replica; engines unloaded only per `ENGINE_IDLE_UNLOAD_S`.
  For when you want whole books ready, e.g. before a trip.
- **`balanced`**: the default. Keeps about 15 minutes of audio ready ahead
  of the reading position, only for the document actually playing (books
  set to *Generate* wait until you switch to `full`), on a single replica.
  Once the buffer is full synthesis stops; it starts again only when the
  buffer has played down below about 5 minutes, then tops it back up in one
  burst. Between bursts every engine, Kokoro included, unloads after ~60s
  with no synthesis activity, so the GPU is mostly idle while you listen. A
  seek outside the buffer starts a refill right away.
- **`paused`**: no synthesis at all; every loaded engine unloads
  immediately (this is what gets Kokoro to unload right away, unlike
  waiting out `ENGINE_IDLE_UNLOAD_S`). Already-cached audio keeps playing.
  The "I'm gaming *now*" switch: flip it before a session starts if you
  want zero chance of a chunk generating mid-game.

**None of this is a hard reservation.** ROCm gives this app no QoS or
preemption over a game sharing the same device: `balanced`/`full` only
control whether the API *chooses* to run a `/synthesize` call, and while
one is running it competes for the same compute units a game is using for
as long as that call takes (seconds, not idle-timer minutes). `paused` is
the only mode that guarantees zero contention, because no synthesis call is
ever issued.

## Model downloads

The desktop app downloads the Kokoro voice model (~0.3 GB) from Hugging
Face on first playback into its models folder (see
[Where data lives](#where-data-lives)).

For the source/Docker stack:

```sh
just models
```

pre-pulls weights into `./models/hf` for every engine whose image has been
built (skips ones that aren't; see `scripts/download-models.sh`).
Approximate sizes:

| Engine | Weights |
|---|---|
| Kokoro | ~0.3 GB |

Once everything you need is pulled, set `HF_HUB_OFFLINE=1` in `.env` to
guarantee no engine container makes a network call at load time (after
changing it, recreate the container: `docker compose up -d <service>`).

## Engines

Kokoro is the only engine. Every engine container speaks one shared HTTP
contract (`/health /info /voices /load /unload /synthesize`, implemented
once in `engines/common/server.py`) and self-unloads after
`ENGINE_IDLE_UNLOAD_S` of idleness (Kokoro excepted, as it is coresident).
The API arbitrates GPU access: acquiring one non-coresident engine unloads
any other, so only one heavy engine is ever resident at a time (Kokoro can
share VRAM alongside it).

| Engine | License | VRAM (loaded) | Voices | Max chunk | Word timings | Port |
|---|---|---|---|---|---|---|
| **Kokoro-82M** | Apache-2.0 | <1 GB | 54 presets (`af_heart`, `am_michael`, ...) | 300 chars | native | 8101 |

VRAM figures are measured (`torch.cuda.memory_allocated` via `/health`) on
a development machine with an RX 7900 XT. The raw readings and RTF
(realtime factor) numbers are in `PROGRESS.md`.

Kokoro ships preset voices only; there is no voice cloning. Engines that
did clone voices (Chatterbox, Hume TADA) were removed and are in git
history.

## Where data lives

**Desktop app**: outside any app folder, at `~/.local/share/kotoba/data`
and `~/.local/share/kotoba/models` (`$XDG_DATA_HOME/kotoba` if that is
set), so it survives an app update or reinstall. The Python runtime is in
`~/.local/share/kotoba/runtime`.

**Source/Docker stack**: `data/` and `models/` are bind-mounted from the
repo root (see `docker-compose.yml`); both survive `docker compose
down`/`up` and any image rebuild.

Layout under `data/` and `models/`:

```
data/app.sqlite                         # SQLite DB (WAL mode): documents, chunk_audio, jobs
data/docs/<doc_id>/source.pdf|source.epub
data/docs/<doc_id>/text.json            # extracted chapters/blocks/sentences
data/docs/<doc_id>/chunks.json          # TTS-ready chunks + text_hash per chunk
data/docs/<doc_id>/extract.log
data/docs/<doc_id>/audio/<engine>/<voice>/<speed>/<chunk_id>.opus + .json
data/docs/<doc_id>/exports/<export_id>.m4b|.mp3

models/hf/                              # Hugging Face cache (HF_HOME), shared by every engine
```

## Privacy and network

The desktop app opens no network port: the api and engine listen on unix
sockets and the window loads a custom `kotoba://` scheme. In the
source/Docker stack every port binds to `127.0.0.1`; it's a single-user
app. The api and engine reject any `Host` that isn't `127.0.0.1`/`localhost`
(421) and any cross-site `Origin` (403); the desktop app also requires a
fresh per-launch bearer token. See
[ADR 29](architecture/decisions/0029-per-launch-token-locks-local-api.md)
and [ADR 30](architecture/decisions/0030-unix-sockets-and-custom-scheme.md).

## Disk usage

- Desktop app runtime: about 1.3 GB (CPU) or about 15 GB (AMD GPU).
- Source/Docker stack: the shared base image is ~21 GB on ROCm (much
  smaller on CPU), and each extra engine adds ~1-3 GB plus its weights in
  `./models`. The first `just up` takes 10-30 minutes.
- Reclaim space in generated data with `just prune` (see
  [development](development.md#recipes)).
