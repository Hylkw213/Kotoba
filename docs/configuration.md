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
runs on the CPU. The default voice, Kokoro, works that way, just slower.

A new install always starts on the CPU, so that it is ready quickly. From the
second start on, Kotoba offers to download what the GPU needs (above the library,
and in Settings > Performance) while you go on reading; closing Kotoba pauses the
download until the next start. The GPU is used from the start after that. To
pick one yourself, use Settings > Performance > "Speech engine runs on"
(Automatic, NVIDIA GPU, AMD GPU or CPU; it applies after a restart, which
the setting offers). If the GPU you picked isn't found, Kotoba runs on
the CPU and warns you at launch, until you tick "Don't show this again".
Starting Kotoba with `KOTOBA_FLAVOR=cpu`,
`KOTOBA_FLAVOR=rocm` or `KOTOBA_FLAVOR=cuda` overrides that setting.

**NVIDIA (experimental, untested on real hardware)**: with the proprietary
NVIDIA driver loaded (`/proc/driver/nvidia/version` exists), Kotoba uses
the `cuda` runtime: PyTorch built for CUDA 12.8, which bundles its own CUDA
libraries, so no CUDA toolkit install is needed, only a driver recent
enough for CUDA 12.8. NVIDIA wins over an AMD APU in the same machine.
Free video memory is read through NVML (`libnvidia-ml.so.1`, part of the
driver) so the engine pool can grow; on a machine with several NVIDIA
cards only the first is used and measured. See the README's "NVIDIA GPUs:
untested" section.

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
| `ENGINE_DEVICE` | `cuda` | `"cuda"` (ROCm reports itself as the CUDA device API; this is correct, not a typo) or `"cpu"`. Forwarded to every engine container via `x-engine-common`'s `environment:` block (the GPU overlay in `compose.gpu.yml` overrides to `cuda` on a detected ROCm host). With `"cpu"` Kokoro runs on ONNX Runtime, otherwise on PyTorch (ADR 41). |
| `ENGINE_IDLE_UNLOAD_S` | `900` | Seconds of inactivity before an engine unloads its model (`0` = never). Read by each container's own watchdog (`engines/common/server.py::_EngineState._idle_watchdog`); forwarded to every engine container via `x-engine-common`'s `environment:` block. This is a *per-container* timer keyed off `/synthesize` calls, not a `coresident`-aware one: `coresident` (`apps/api/app/engines.yaml`) only affects the API's own arbitration (`EngineManager.acquire`: which *other* loaded engine to evict), never this watchdog, so Kokoro unloads on 900s of inactivity exactly like every other engine. See [GPU sharing](#gpu-sharing) for the app-level idle unload, which also covers Kokoro. |
| `HF_HUB_OFFLINE` | `0` | Set to `1` after `just models` has pre-pulled everything, to stop Hugging Face Hub calls at load time. Forwarded to every engine container via `x-engine-common`'s `environment:` block. The `api` container is unaffected either way: its own `Dockerfile` hardcodes `HF_HUB_OFFLINE=1` at build time, after prefetching `textpipe`'s sentence-splitter weights, and never touches this var. |
| `HF_TOKEN` | (empty) | Optional; every engine uses fully public weights. Only raises Hugging Face's download rate limits. Forwarded to every engine container. |

Other environment variables: `KOTOBA_FLAVOR` (desktop, above),
`KOTOBA_ALLOWED_HOSTS` (api) and `ENGINE_ALLOWED_HOSTS` (engine): extra
accepted `Host` names, comma separated. Compose sets
`ENGINE_ALLOWED_HOSTS=engine-kokoro` because the api reaches the engine by
that name.

## GPU sharing

There is no global GPU mode (ADR 35). How much the app uses the GPU follows
from four things:

- **Each book's audio mode** (ADR 33): *stream* and *save* keep about 15
  minutes of audio ready ahead of the reading position, only while the book
  is playing. Synthesis stops once that buffer is full and starts again when
  it has played down below about 5 minutes, topping it back up in one burst.
  *Full* books are in the queue and are made to the end.
- **The engine pool** (Settings, *Preparing books*): Kotoba prepares one
  queued book at a time and puts several engines on it while there is
  spare video memory (ADR 36). Each engine is a separate Kokoro process
  using ~2 GB, and four make a book about 2.4x faster than one. It gives an
  engine back as soon as another app needs the room, and remembers which
  size held before. The Queue page shows how many engines are running;
  *Engines per book* can cap them (empty = no limit).
- **The VRAM governor** (Settings, *Video memory*): keeps
  `vram_reserve_mb` free for the desktop and games, refuses to load an
  engine that would eat into it, unloads idle engines when another app
  needs the memory, and stops all synthesis while other apps alone leave
  too little.
- **Idle unload**: every engine, Kokoro included, unloads after ~60 s with
  no synthesis activity, so between bursts the GPU is idle. While Kokoro is on
  the CPU, where it holds no video memory, that is 15 minutes. This runs on
  top of each engine's own `ENGINE_IDLE_UNLOAD_S` watchdog.

**Pause all downloads** (Queue page) stops queued books; the book you are
listening to keeps its lookahead.

**None of this is a hard reservation.** ROCm gives this app no QoS or
preemption over a game sharing the same device: the mechanisms above only
control whether the API *chooses* to run a `/synthesize` call, and while
one is running it competes for the same compute units a game is using for
as long as that call takes (seconds, not idle-timer minutes).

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
contract (`/health /info /voices /load /unload /gpu /synthesize`, implemented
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
(realtime factor) numbers were recorded in a private development log during early development.

Kokoro ships preset voices only (and blends of them); Kitten's
can be blended too. VoxCPM2 and Zonos 3 can clone a recording, VoxCPM2 can make a
voice from a description. Older engines that cloned voices (Chatterbox, Hume TADA) were removed and are in git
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
data/docs/<doc_id>/source.<ext>   # pdf, epub, mobi, docx, md or txt
data/docs/<doc_id>/text.json            # extracted chapters/blocks/sentences
data/docs/<doc_id>/chunks.json          # TTS-ready chunks + text_hash per chunk
data/docs/<doc_id>/extract.log
data/docs/<doc_id>/audio/<engine>/<voice>/<speed>/<chunk_id>.opus + .json
data/docs/<doc_id>/exports/<export_id>.m4b|.mp3

models/hf/                              # Hugging Face cache (HF_HOME), shared by every engine
models/<engine>-voices/                 # voices you made (Kokoro's also holds its downloaded voices)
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

After setup, the desktop app goes online for two things only: downloading a
voice model you turn on, and checking for a new version. The check runs when
you press **Settings > General > Check for updates**, or once a week if you
turn on **Check once a week** (off by default). It is one anonymous request
to `https://api.github.com/repos/Hylkw213/Kotoba/releases/latest`, without
cookies and without anything about you, your computer, your Kotoba version
or your books; GitHub does see your IP address. Nothing is downloaded or
installed. See
[ADR 39](architecture/decisions/0039-opt-in-update-check.md).

The phone app talks to your own computer only, with one exception: the same
check, under **Settings > About** on the phone, with the same rules (**Check
for updates**, or **Check once a week**, off by default). The note there about the
phone and the computer having different versions needs no internet: the
computer tells the phone its version when they connect.

## Disk usage

- Desktop app runtime: about 0.6 GB (CPU) or about 8 GB (AMD GPU, after
  the GPU code for other AMD chips is removed; see `apps/desktop/src/rocmprune.js`).
  On a CPU, downloading a voice model other than Kokoro adds about 1.4 GB, once
  for all of them.
- Source/Docker stack: the shared base image is ~21 GB on ROCm (much
  smaller on CPU), and each extra engine adds ~1-3 GB plus its weights in
  `./models`. The first `just up` takes 10-30 minutes.
- Reclaim space in generated data with `just prune` (see
  [development](development.md#recipes)).
