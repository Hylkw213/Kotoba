# Plan: run the desktop app natively, without Docker

> **Update (ADR 30):** the ports below (8000, 8101, the port probe) were replaced by unix sockets and the `kotoba://app` scheme; see `docs/architecture/decisions/0030-unix-sockets-and-custom-scheme.md`. The rest of this plan is unchanged.


Status: implemented (2026-10-27) on branch `native-desktop`; see ADR 28. Self-contained: an executor should not need
the conversation that produced it. Read `docs/archive/desktop-app-plan.md` and ADR
0025 first for the current Docker-based design this replaces.

## Why

The desktop app (`apps/desktop`) currently starts a Docker Compose stack:
`kotoba-api` plus `kotoba-kokoro:<version>-{cpu,rocm}` from GHCR. Docker
was kept (ADR 0025, "Docker stays") on the assumption that torch can't be
shipped natively. That assumption doesn't hold:

- The `rocm6.4` torch wheel from `download.pytorch.org/whl/rocm6.4`
  **bundles the whole ROCm userspace** (that's why it's ~4.4 GB). A host
  needs only the in-kernel `amdgpu` driver (`/dev/kfd`, `/dev/dri`) and the
  user in the `render`/`video` groups. No ROCm install, no container.
- Everything in `resources/compose.rocm.yml` (device passthrough,
  `group_add`, `seccomp=unconfined`, `ipc: host`, `shm_size`) exists only
  to get a *container* at the GPU. Natively it's unnecessary; only the
  env vars (`MIOPEN_FIND_MODE`, `TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL`,
  `ROCBLAS_USE_HIPBLASLT`) carry over.
- The engines are already plain HTTP processes (`engines/common/run.py`)
  and the API finds them via env (`ENGINE_URL_KOKORO`, see
  `apps/api/app/config.py::load_engine_configs`). Nothing depends on
  containers.

Gains: no Docker prerequisite (the biggest install hurdle, and the
`docker` group is root-equivalent), ~4.4 GB ROCm / ~200 MB CPU download
instead of a ~21 GB image, no GHCR publishing for the app, and macOS /
Windows / NVIDIA become cheap later (out of scope here).

**Hard requirement from the owner: AMD/ROCm must keep working.** CPU is
the fallback, ROCm is a first-class path, and both get verified end to end.

## Scope

In scope: the packaged desktop app (AppImage, deb, pacman, tar.gz, AUR
`kotoba-audiobooks-bin`) and its dev mode (`npm start` in `apps/desktop`).

Out of scope, unchanged: the repo's own Docker flow (`just up`,
`docker-compose.yml`, `compose.gpu.yml`, `scripts/detect-gpu.sh`), the k8s
setup, NVIDIA/CUDA, Windows/macOS/ARM. Still Linux x86_64 only.

## Design

### Runtime delivery: uv-bootstrapped venv on first run

- Ship the static `uv` binary (MIT/Apache-2.0) inside the app's
  `extraResources` (`resources/bin/uv`, pinned version, sha256-checked in
  `scripts/release-app.sh` when fetched).
- Ship two **pinned, hashed** requirement files in `resources/python/`:
  `requirements-cpu.txt` and `requirements-rocm.txt`. Generate them with a
  new `scripts/lock-desktop-runtime.sh` using
  `uv pip compile --python-version 3.12 --generate-hashes --torch-backend cpu|rocm6.4`
  (fall back to an explicit `--index-url`/`--extra-index-url` for the
  pytorch index if `--torch-backend` misbehaves). Inputs: textpipe's deps
  (from `packages/textpipe/pyproject.toml`), apps/api's runtime deps
  (`apps/api/pyproject.toml`), and Kokoro's (mirror
  `engines/kokoro/Dockerfile` exactly, including `--no-deps kokoro==0.9.4`,
  `misaki==0.9.4` **without** `[en]`, `attrs`, and the
  `en_core_web_sm-3.8.0` wheel URL). torch/torchaudio stay `==2.9.1`.
  Kokoro's `--no-deps` install is a second `uv pip install --no-deps`
  step, as in the Dockerfile.
- One venv serves both processes (API and engine). Location:
  `~/.local/share/kotoba/runtime/<flavor>-<sha256 of the requirements file, first 12 hex>/`
  (respect `XDG_DATA_HOME`, same as `src/paths.js`). Python itself comes
  from `uv venv --python 3.12` (python-build-standalone, kept under the
  same runtime dir via `UV_PYTHON_INSTALL_DIR`; `UV_CACHE_DIR` there too
  so nothing lands in `~/.cache/uv` that the user doesn't know about).
- Write a `ready` marker file only after install **and** a smoke import
  (`python -c "import torch, kokoro, fastapi, textpipe"`) succeed; a dir
  without the marker is deleted and rebuilt. On success, delete other
  `runtime/*` dirs (old versions/flavors).
- First run needs network (as the image pull does today); later runs are
  offline. Progress lines from uv go to the splash like the pull filter
  in `stack.js` does today.

### App source

`extraResources` gains `resources/python/` holding: `apps/api/app`,
`packages/textpipe` (installed into the venv with `--no-deps` from this
bundled path), `engines/common`, `engines/kokoro`, and the built SPA
(`apps/web` `npm run build` output) at `resources/python/static`.
`scripts/release-app.sh` assembles this before `npm run dist`; add
`resources/python/` to `.gitignore` (generated). The engine package must
be importable as `engine_kokoro` (the Dockerfile copies it to
`/app/engine_kokoro`): copy to `resources/python/engine_kokoro`, and set
`PYTHONPATH` to `resources/python` for both processes.

### Models / data that the images baked in at build time

Move to first run, into `modelsDir` (`~/.local/share/kotoba/models`):
- `HF_HOME=<modelsDir>/hf` for both processes (wtpsplit `sat-3l-sm`,
  Kokoro weights).
- `NLTK_DATA=<modelsDir>/nltk_data`; download `punkt_tab` there.
- A first-run prefetch step (after the venv is ready, before `up`) runs
  `SaT('sat-3l-sm')` + `nltk.download('punkt_tab', ...)`, same commands as
  `apps/api/Dockerfile`. Only then set `HF_HUB_OFFLINE=1` for the API
  process, as the image does. `en_core_web_sm` is a wheel in the
  requirements, so it needs nothing extra.

### Host binaries: ffmpeg, espeak-ng, tesseract

These were apt packages in the images; they become host dependencies.
- deb `depends` / pacman `depends` / AUR `PKGBUILD` `depends`: add
  `ffmpeg`, `espeak-ng`, `tesseract` + English data (`tesseract-ocr-eng`
  on Debian, `tesseract-data-eng` on Arch). Remove `docker`/
  `docker-compose` from the PKGBUILD.
- AppImage/tar.gz can't declare deps: a new `src/hostdeps.js` checks
  `ffmpeg`, `espeak-ng`, `tesseract` on `PATH` at startup and fails with
  the same splash pattern `docker.js` uses today (title + per-distro
  install command). All three are hard errors, tesseract included
  (owner decision 2026-10-27: the app doesn't work properly without it).
- Licensing gets simpler: GPL espeak-ng is no longer redistributed by us.
  Update `THIRD_PARTY_NOTICES.md` accordingly.

**lxml (owner decision 2026-10-27): use the plain PyPI wheel.** The API
image built `lxml` from source because the manylinux wheel statically
links LGPL GNU libiconv (ADR 0026). Natively, uv downloads lxml from PyPI
onto the user's machine, so Kotoba no longer redistributes it. No
source build, no bundled wheel; record the reasoning in ADR 0028.

### GPU detection (AMD must work)

Replace `src/gpu.js` with native rules:
- `rocm` when `/dev/kfd` exists **and** the current user can open it
  read-write (`fs.accessSync('/dev/kfd', R_OK|W_OK)`) and can access a
  `/dev/dri/renderD*` node.
- `/dev/kfd` exists but not accessible → don't silently fall back. Show
  a splash with the fix (`sudo usermod -aG render,video $USER`, then log
  out/in) and two buttons: Retry, and "Use CPU instead" (remembered in a
  small settings file under `~/.config/Kotoba`).
- Otherwise `cpu`.
- `KOTOBA_FLAVOR=cpu|rocm` env overrides detection (debugging, and for
  the APU case below).
- Engine env for `rocm`: `ENGINE_DEVICE=cuda`, `MIOPEN_FIND_MODE=FAST`,
  `ROCBLAS_USE_HIPBLASLT=0` (`TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL=1`
  was dropped in December 2026: those kernels hung the GPU, see
  `engines/common/rocm.py`),
  and pass through `HSA_OVERRIDE_GFX_VERSION` if the user has it set.
  MIOpen's cache uses `~/.cache/miopen` natively, which is fine.
  `engines/kokoro/engine.py` already falls back to CPU when
  `torch.cuda.is_available()` is false — keep that.
- Known limit, document it: an AMD **APU** exposes `/dev/kfd` too, so
  such a laptop gets the 4.4 GB ROCm runtime even if its iGPU isn't
  supported by the wheel (it then falls back to CPU). Same behaviour as
  today; `KOTOBA_FLAVOR=cpu` is the escape hatch.

### Process lifecycle: `src/procs.js` replaces `src/stack.js`

Same contract shape as `createStack` (`up`, `waitHealthy`, `down`,
`portInUse`, `logs`), injected `spawn` for tests, matching the
injected-functions style of the existing `src/*.js` + `test/*.test.js`.
- Spawn the engine: `<venv>/bin/python -m common.run` with
  `ENGINE_MODULE=engine_kokoro.engine`, `ENGINE_PORT=8101`,
  `HF_HOME`, flavor env above, `PYTHONUNBUFFERED=1`.
- Spawn the API: `<venv>/bin/python -m uvicorn app.main:app --host
  127.0.0.1 --port 8000` with `DATA_DIR`, `MODELS_DIR`, `STATIC_DIR`,
  `HOST_HOME=$HOME`, `ENGINE_URL_KOKORO=http://127.0.0.1:8101`,
  `HF_HOME`, `NLTK_DATA`, `HF_HUB_OFFLINE=1`.
- **Bind to 127.0.0.1, not 0.0.0.0.** `engines/common/run.py` hardcodes
  `0.0.0.0` (fine in a container); add an `ENGINE_HOST` env var
  defaulting to `0.0.0.0` so the Docker flow is unchanged, and pass
  `127.0.0.1` from the app.
- `HOST_HOME`: natively the API sees the real filesystem, so
  `library_scan.resolve_library_path` works with `HOST_HOME=$HOME` as is.
  Verify the "must be under HOST_HOME" rule still makes sense natively
  and leave it unless it breaks something.
- Keep each process's last ~200 log lines in a ring buffer for the
  splash's "Show details" (replaces `compose logs`), and also append to
  `~/.local/share/kotoba/logs/{api,engine}.log` (truncate at start).
- `down`: SIGTERM both, wait up to 10 s, then SIGKILL. Spawn each in its
  own process group (`detached: true`) and kill the group, so uvicorn
  workers die too.
- Stale processes after a crash / `kill -9` of Electron: write
  `runtime/pids.json`; on startup, for each recorded pid that is still
  alive **and** whose `/proc/<pid>/cmdline` matches our venv python,
  kill it. Then the port check (8000 and 8101) uses the existing
  `probePort` approach; a port held by something else is the same
  "Port 8000 is already in use" error as today.
- If either child exits unexpectedly while the app window is up, show
  the error splash with its log tail (today a crashed container just
  makes the UI fail).

### main.js / startup sequence

Replace the Docker checks (`findDocker`, daemon state, permissions,
compose plugin, `imagesPresent`/`pull`) with:
host deps → GPU flavor → runtime ready? (else install, with progress)
→ first-run prefetch → ports → `up` → `waitHealthy` (keep 120 s; the
ROCm first load can be slow) → app window. Shutdown calls `procs.down()`
instead of `stack.down()`. Splash wording: "Downloading Kotoba (first
run only)…" stays; drop every Docker mention.

Dev mode (`!app.isPackaged || KOTOBA_DEV=1`): same native path, but
`PYTHONPATH`/source come from the checkout (`REPO_DIR`) instead of
`resources/python`, and the SPA from `apps/web/dist` (build it if
missing). The runtime venv is shared with the packaged app's location;
that's fine because it's keyed by the requirements hash.

Delete `src/docker.js`, `src/stack.js`, `resources/compose*.yml` and
their tests once the replacements land; drop the `start-docker` IPC
action and the Docker install help.

## Docs and release changes

- New ADR `docs/architecture/decisions/0028-native-desktop-runtime.md`:
  context (above), decision, consequences (host deps, first-run download
  size per flavor, lost container isolation — the CPU image ran with
  `--network none`; natively the processes run as the user, bound to
  127.0.0.1), the lxml decision, the APU limit. Mark ADR 0025 "Amended by
  0028" for its "Docker stays" and "Prebuilt images from GHCR" bullets.
  Update `docs/archive/desktop-app-plan.md`'s Decisions to point at 0028.
- `scripts/release-app.sh`: assemble `resources/python/` and
  `resources/bin/uv`, run `scripts/lock-desktop-runtime.sh --check`
  (fail if the committed requirement files are stale), then `npm run
  dist`. `scripts/check-publishable.sh` must also scan the two
  requirement files for its BLOCKED names.
- **GHCR images are retired (owner decision 2026-10-27).** Delete
  `scripts/release-images.sh` and every reference to it (README,
  desktop-app-plan, `check-publishable.sh`'s header, `install-app.sh`,
  CLAUDE.md, PROGRESS-style docs only where they describe the current
  process; leave historical entries alone). `engines/kokoro/Dockerfile`'s
  `BASE_IMAGE` arg and `KOTOBA_VERSION` label existed only for that
  script: drop them so the Dockerfile is the plain dev build again.
  Deleting the packages on ghcr.io itself is the owner's job (web UI);
  list it under "Needs the owner" in desktop-app-plan.
- `scripts/install-app.sh`: drop the image build; it just installs the
  package.
- README: the install section loses Docker as a prerequisite and gains
  ffmpeg/espeak-ng/tesseract + "AMD GPU: be in the render and video
  groups".
- `CHANGELOG.md` entry. Update `CLAUDE.md` where it describes the
  desktop app's Docker stack.

## Steps (in order, commit after each)

1. `ENGINE_HOST` in `engines/common/run.py` (+ test). Docker flow unchanged.
2. `scripts/lock-desktop-runtime.sh` + committed
   `apps/desktop/resources/python/requirements-{cpu,rocm}.txt`. Prove both
   resolve and install into a throwaway venv, and that the rocm one gives
   `torch.cuda.is_available() == True` on a ROCm host.
3. `src/runtime.js` (venv create/verify/GC, uv progress) + tests.
4. `src/hostdeps.js` + tests.
5. New `src/gpu.js` rules + tests (injected `exists`/`access`).
6. `src/procs.js` + tests (injected spawn; real-process test optional).
7. `main.js` rewired; delete Docker modules, compose files, their tests.
8. `release-app.sh`, packaging (deb/pacman/PKGBUILD deps), `.gitignore`,
   `check-publishable.sh`; delete `release-images.sh` and strip the
   release-only args from `engines/kokoro/Dockerfile`.
9. ADR 0028, ADR 0025 status, desktop-app-plan, README, CHANGELOG,
   CLAUDE.md, THIRD_PARTY_NOTICES.

## Verification (all required, report results honestly)

- `node --test` in `apps/desktop`: green.
- **ROCm host (arch-server, RX 7900):** wipe `~/.local/share/kotoba/runtime`,
  launch the built AppImage with Docker **stopped**. First run installs
  the rocm runtime and opens the app; generate audio for a short book;
  the engine's `/health` reports device `cuda` and nonzero
  `vram_used_mb`. Close the window: `pgrep -f kotoba/runtime` returns
  nothing. Relaunch offline (`unshare -rn` or network off): starts with
  no downloads.
- **ROCm, no permission:** a user not in `render` gets the splash with
  the `usermod` command; "Use CPU instead" works and is remembered.
- **CPU host (the laptop) or `KOTOBA_FLAVOR=cpu`:** same flow; runtime
  dir is the cpu one, download is in the hundreds of MB, not GB.
- **Crash recovery:** `kill -9` the Electron process mid-session, relaunch:
  stale children are killed, app starts normally.
- **Host dep missing:** temporarily hide `ffmpeg` from `PATH`: the
  AppImage shows the install instructions instead of a broken app.
- **Repo Docker flow untouched:** `just up` still works on both hosts.
- Build the deb/pacman with `release-app.sh` and confirm `depends`
  lists the new packages and no Docker.

## Owner decisions (2026-10-27)

1. lxml: plain PyPI wheel is acceptable.
2. Missing tesseract (or ffmpeg, espeak-ng): hard error at startup.
3. GHCR images: retired; `release-images.sh` goes.
