# `apps/desktop`

The Electron app that makes Kotoba a normal Linux app: open it, the
window and the api start together (ADR 57) and the Kokoro engine after them
(ADR 56), close the window and they stop. It uses no Docker (ADR 28): both run as native processes from
a Python runtime the bundled `uv` builds on first run. See
`docs/architecture/decisions/0025-electron-desktop-app.md` for why
Electron, `0028-native-desktop-runtime.md` for why it's native, and
`docs/archive/native-desktop-plan.md` for the design. ADR 31
(`0031-keep-electron-tauri-is-a-separate-decision.md`) records why it stays
Electron.

## Layout

```
apps/desktop/
  package.json            electron + electron-builder, scripts: start, test, dist
  electron-builder.yml    packaging: AppImage, deb, pacman, tar.gz (x64)
  build/                  icon (icon.png 512x512), the Linux launcher and its packaging hook
  main.js                 Electron main process: window, splash, lifecycle
  splash.html             start errors, and progress after Retry
  preload.js              exposes a tiny status API to splash.html only
  src/run.js              spawn-and-collect helper, `which`
  src/earlyapi.js         takes over the api that the launcher started early
  src/hostdeps.js         ffmpeg / espeak-ng / tesseract present? install command per distro
  src/gpu.js              pick flavor: cuda | rocm | cpu | rocm-no-access
  src/paths.js            data/models/runtime dirs, where the Python source lives
  src/runtime.js          build/verify/clean up the uv venv for a flavor
  src/wheels.js           resumable downloads of the giant wheels (torch, triton, nvidia-*)
  src/progress.js         one 0..1 fraction for what is being installed
  src/startplan.js        what a start runs on, and what it leaves for later (ADR 58)
  src/latersetup.js       downloads the voice behind the open window
  src/setupmodels.js      the text models' part of it
  src/procs.js            start/stop the engine + api, stale-process cleanup, logs
  src/engines.js          runs the engine processes the api asks for
  src/enginelist.js       which engines there are, and their names
  src/enginepackages.js   installs what voice models need on a CPU
  runtime/                pinned, hashed lock files (scripts/lock-desktop-runtime.sh)
  resources/              generated, gitignored (scripts/assemble-desktop-resources.sh)
  test/*.test.js          node:test unit tests (spawn/fs injected)
```

`src/*` has no dependency on `electron`, only Node built-ins, so it runs
under plain `node --test` with no Electron runtime involved. Every spawn
goes through an injected function, so tests never start a real process.

## Engine processes

The launch starts ONE Kokoro engine and the api. Every other engine process
is `src/engines.js`'s (ADR 54): every 3 s it asks the api what should run
(`GET /api/engines/processes`) and makes it so. The api decides, this only
does it.

- **Voice models** run while something needs them (ADR 38). On a CPU their
  Python packages are installed first (`src/enginepackages.js`).
- **More processes of one engine** work on one book together, on a GPU only
  (`apps/api/app/services/engine_scaler.py` counts them, from free video
  memory and the queue; "Engines per book" in Settings fixes the number).
  They are called `engine-2`, `engine-kitten-2`, ... (lowest free number, up
  to 24, only with >= 1.5 GB free RAM). One joins the api's pool with
  `PUT /api/engines/<id>/pool` once it answers `/health`. To remove one, the
  api is told first (it gives the engine's part of the book back), then the
  process is stopped.

`src/enginelist.js` lists the engines and their names. `procs.down()` stops
every process when the window closes.

## The `kotoba` command

Every start (Linux only) puts the `kotoba` command and a skill for coding agents
in place and opens a second socket for it, `agent.sock` (ADR 55).
`src/agent/server.js` lists what the socket lets through: looking things up
always, changing them only with `{"write": true}` in `agent.json` next to
`settings.json` (read on every request). `agentInstalled` in `settings.json` is
what was put in place, so what the user deletes stays away.
`agent/kotoba.py` is the command and `agent/skill/SKILL.md` the skill, both
copied to `~/.local/share/kotoba/agent/`. Without
the desktop app, against a worktree in the hub or a plain api:

```bash
KOTOBA_URL=http://<name>.localhost:7000 python3 apps/desktop/agent/kotoba.py books list
```

A new action needs its route in `ALLOWLIST`, a subcommand, and a line in the
skill if an agent wouldn't find it with `--help`.

## How a launch goes

In the Linux packages `kotoba-audiobooks` is a script (`build/launcher.sh`, put
there by `build/after-pack.js`) that starts Electron, `kotoba-audiobooks-app`,
and at the same moment the api's Python, which loads its code and waits for
`src/earlyapi.js` to say what to run. `npm start` has no launcher: there, and
whenever the early one can't be used, the app starts the api itself.

The api is started before Electron is ready, and the window opens without
waiting for it: what the page asks `/api/*` waits in the scheme handler
(`apiReady`) until the api answers, and the page shows the library as it was
last time (`apps/web/src/lib/lastLibrary.ts`). `splash.html` only appears when a
start fails. The program check below comes once the books are there, except on
Windows and in a first run, where it goes first. See ADR 57.

1. **Host programs**: ffmpeg, espeak-ng and tesseract with English data
   must be on PATH. If one is missing, the app shows the install command
   for your distro.
2. **Flavor**: `cuda` when the proprietary NVIDIA driver is loaded
   (`/proc/driver/nvidia/version`; **untested on real hardware**, see the
   top-level README), else `rocm` when `/dev/kfd` and a `/dev/dri/renderD*`
   node are both openable by the user, else `cpu`. If an AMD GPU is there but not
   accessible, the app shows the `usermod -aG render,video` fix and a
   "Use CPU instead" button. The user can also pick the flavor in the web
   app's Settings > Performance > "Speech engine runs on" (auto/cpu/rocm/cuda,
   `window.kotobaDesktop.compute` in `app-preload.js`; applies on the next
   start). Both are stored as `computeDevice` in
   `~/.config/Kotoba/settings.json` (an older `preferCpu: true` reads as
   "cpu"). A GPU choice the machine doesn't have runs on the CPU instead,
   with a warning dialog on each launch until "Don't show this again" is
   ticked (`hideCpuFallbackWarning`). `KOTOBA_FLAVOR=cpu|rocm|cuda` overrides all of this.
   A new user's first start is always `cpu`, for a small download
   (`src/gpusetup.js`): it saves `computeDevice: "cpu"` and `gpuOffer`. From
   the second start on the web app offers the GPU, whose runtime is then
   installed next to the CPU's while the app runs (`gpuDownload` in
   settings.json until it is done; it resumes at the next start).
3. **Runtime**: `~/.local/share/kotoba/runtime/venv-<flavor>-<hash>/`,
   built by `uv` from `runtime/requirements-<flavor>.txt` plus
   `requirements-nodeps.txt` (kokoro itself, `--no-deps`; GPU flavors only).
   It's only rebuilt when the lock files change. Other venvs, uv's cache and
   `downloads/` are deleted after a successful build.

   **What is missing never keeps anyone from reading** (ADR 58,
   `src/startplan.js`). The window opens at once. The api starts from a small
   runtime of its own (`venv-reader-<hash>`, `requirements-reader.txt`: 44
   packages, seconds), and books can be opened, added and read. The voice's
   runtime and the text models are then installed behind the window
   (`src/latersetup.js`), and the api is told when they are there (`PUT
   /api/setup`), without a restart. A graphics card's runtime comes last
   (`src/gpusetup.js`); until it is there the CPU does the work. The page
   shows a line at the top (`SetupNotice.tsx`, fed through
   `kotobaDesktop.setup`), and the library asks for the books folder
   (`FirstBooks.tsx`). Only a failure before any book can be opened is a
   popup (`SetupDialog.tsx`).

   **On Windows** the popup covers the app until everything is installed, as
   before: the engine starts before the api there (ADR 37).

   One bar covers the packages and the text models, by their bytes. uv names
   a package only once it is whole, so on Linux the CPU runtime's bar also
   follows what uv has written (`watchWritten` in `src/runtime.js`); the
   models' progress is read off the files on disk (`src/setupmodels.js`).
   The maintainer's worktree hub (not in this repo) plays all this without
   the download, with its **First start**.

   **Resuming**: closing the app during setup loses (almost) nothing.
   The giant wheels (torch is 6.2 GB for ROCm) are fetched by
   `src/wheels.js` with HTTP Range requests into
   `runtime/downloads/<wheel>.part`, matched by sha256 against the lock
   file on the PyTorch index, and handed to `uv` as hashed `file://`
   requirements; the next launch continues each `.part` from its last
   byte. Everything else comes through `uv`, whose cache keeps every wheel
   it finished, and a half-built venv is synced in place (rebuilt once
   only if it then fails the smoke import). If the index can't be reached,
   `uv` downloads those wheels itself, as before (not resumable).

   **Shrinking (ROCm)**: the ROCm torch wheel carries GPU kernels for every
   AMD chip it supports (~16 GB installed). After the install,
   `src/rocmprune.js` deletes the per-chip kernel files (hipBLASLt,
   rocBLAS, hipSPARSELt, aotriton) for chips that aren't in
   `/sys/class/kfd/kfd/topology` (plus `HSA_OVERRIDE_GFX_VERSION`'s), and
   triton, which nothing uses: ~7.5 GB freed. The chips kept go in
   `venv-<key>/.kotoba-gpu-targets`; a new GPU makes the venv not ready, so
   it's rebuilt. A venv installed before this existed is shrunk in place on
   the next start (`runtime.shrink()`).
   **Voice models on a CPU** (ADR 43): the CPU runtime has no PyTorch. What
   the models other than Kokoro need is in `requirements-cpu-models.txt` and
   goes into `runtime/models-cpu-<hash>/` when the first one is turned on
   (`createModelPackages`, started by `src/enginepackages.js`). Only their
   engines get that folder, on `PYTHONPATH`. The app tells the api how far it
   is (`PUT /api/engines/packages`), which shows it in Settings. Both lock
   files come from one resolution, so they can't disagree on a version.
4. **Models**: the api's sentence-splitter and NLTK data are fetched once
   into `~/.local/share/kotoba/models` (huggingface_hub resumes its own
   partial files). Kokoro's weights come on first use,
   as before.
5. **Processes**: the engine and the api, each in its own process group
   and each listening on a **unix socket** (`api.sock`, `engine.sock`),
   not a TCP port. The sockets live in `$XDG_RUNTIME_DIR/kotoba/` (else
   `run/` next to `data/` and `runtime/`; falls back to
   `/tmp/kotoba-<uid>/` if the path would pass Linux's 108-byte limit), in
   a directory created 0700. Stale socket files are removed before start.
   Logs go to `~/.local/share/kotoba/logs/{engine,api}.log`. Pids go to
   `runtime/pids.json`, so a run that crashed is cleaned up on the next
   launch.
6. **Window**: the UI is not served over HTTP. The main process registers
   the `kotoba://app` scheme (`src/scheme.js`): `/api/*` is proxied over
   `api.sock` (streaming, so uploads, Range requests and SSE work), every
   other path is a file from the web build (`apps/web/dist` in dev,
   `resources/python/static` packaged) with a fallback to `index.html`.
   The app window uses its own session (`persist:kotoba-app`) that cancels
   every request not going to `kotoba://app/` (plus `blob:`, `data:` and
   DevTools), so the page cannot reach any other network destination.

Each launch generates a random token (`src/security.js`, 32 bytes hex)
and passes it to the api as `KOTOBA_API_TOKEN` and to both processes as
`ENGINE_TOKEN`. The scheme handler adds `Authorization: Bearer <token>` to
every proxied request, sets `Host: kotoba` (the processes get
`KOTOBA_ALLOWED_HOSTS=kotoba` / `ENGINE_ALLOWED_HOSTS=kotoba`) and drops
`Origin`/`Sec-Fetch-*`; the page never sees the token. `/api/health` stays
open for the startup poll, which also goes over the socket. Only http(s)
links are handed to the system browser, and in-window navigation is
limited to the app and `splash.html`. Nothing in the desktop app uses TCP;
a bare `uv run uvicorn` and the compose stack still do. See ADR 29 and
ADR 30.

Because the app origin changed from `http://127.0.0.1:8000` to
`kotoba://app`, localStorage from earlier versions (UI preferences) is not
carried over.

### Reaching the api by hand (curl)

The token is in the api process's environment; the socket is
`$XDG_RUNTIME_DIR/kotoba/api.sock` (or `run/api.sock` next to `data/`
when `XDG_RUNTIME_DIR` is unset):

```sh
pid=$(pgrep -f 'uvicorn app.main:app --uds')
tok=$(tr '\0' '\n' < /proc/$pid/environ | sed -n 's/^KOTOBA_API_TOKEN=//p')
curl --unix-socket "$XDG_RUNTIME_DIR/kotoba/api.sock" \
  -H 'Host: kotoba' -H "Authorization: Bearer $tok" http://x/api/engines
```

`/api/health` needs no token but still needs a `Host` the guard accepts
(`kotoba`, `127.0.0.1` or `localhost`). The engine's socket works the same
way (`engine.sock`, token from the engine process's `ENGINE_TOKEN`).

Closing the window SIGTERMs both process groups and SIGKILLs them after
10 s.

## Kokoro on ONNX Runtime (CPU), and groundwork for NPUs

On the CPU flavor the engine runs Kokoro on ONNX Runtime instead of PyTorch
(`engines/kokoro/onnx_model.py`, ADR 41); GPUs use PyTorch. It's the same
Kokoro v1.0 model (the `onnx-community/Kokoro-82M-v1.0-ONNX-timestamped`
export, pinned), so voices, blends and word timings are unchanged.
`engine.log` says which one is in use ("Kokoro ONNX session on ..."). The
325 MB model is downloaded on first use. After that a PyTorch model left by
an older version is deleted.

In this mode the engine needs neither PyTorch nor the `kokoro` package: text
to phonemes and word timings are in `engines/kokoro/frontend.py`, and voice
packs are read by `engines/kokoro/voice_pack.py`. The CPU runtime has neither
(ADR 43).

```sh
KOKORO_RUNTIME=onnx kotoba-audiobooks           # ONNX Runtime on a GPU flavor too
KOKORO_ONNX_MODEL=fp32|fp16|quantized|uint8     # default fp32; 8-bit differs audibly more
KOKORO_ONNX_PROVIDERS=VitisAIExecutionProvider  # accelerators to try, in order; CPU is always the fallback
KOKORO_ONNX_THREADS=8                           # default: physical cores
```

It is also the way onto NPUs, but **none is tested**. The plain
`onnxruntime` wheel only has the CPU provider. An NPU needs the vendor's
build in the runtime instead: AMD Ryzen AI uses `VitisAIExecutionProvider`
from the Ryzen AI software (and usually a model quantized with its own
tools), Intel Core Ultra uses `OpenVINOExecutionProvider` from
`onnxruntime-openvino`, and Windows can use `DmlExecutionProvider` from
`onnxruntime-directml`. Making one of those work means a new runtime
flavor (lock file + `src/gpu.js` detection) and testing on that hardware.
Unavailable providers are skipped with a warning in `engine.log`.

## Running it in dev mode

```sh
just dev-app        # from the repo root; Ctrl-C stops everything
```

Every save applies by itself:

- `apps/web/src/**`: Vite hot module reloading inside the app window, no
  rebuild, no reload (about instantly).
- `apps/api/app/**` and `packages/textpipe/textpipe/**`: `uvicorn --reload`
  restarts the api (a second or two; the window keeps its page). A reload
  drops open connections (the live SSE stream) after 1 s; the page
  reconnects by itself.
- `apps/desktop/main.js`, `preload.js`, `app-preload.js`, `splash.html`,
  `src/*.js`: electronmon restarts the Electron main process, which stops
  and restarts the api and engine too.
- electronmon watches everything it can (user `patterns` in `package.json`
  only add to its default `**/*`), so `patterns` there is negations only.
  Watched: the main-process files it discovers via `require` (`main.js`,
  `src/*.js`) plus the html/preload files. Ignored: `test/`,
  `node_modules/`, `dist/`, `resources/`, `runtime/`, `build/`, `*.md`,
  `package.json`, `package-lock.json`, `electron-builder.yml`, `.eslint*`.
- The engine does **not** auto-reload, because a restart drops the loaded
  model. Restart the app after changing `engines/**`.

The script (`scripts/dev-app.sh`) starts Vite on `127.0.0.1:5173`, then
runs `KOTOBA_DEV=1 KOTOBA_DEV_VITE=http://127.0.0.1:5173 npm run dev` here.
With `KOTOBA_DEV_VITE` set, the `kotoba://app` scheme handler forwards
non-api requests to Vite instead of serving `apps/web/dist`, and the
renderer may additionally reach that one origin (HTTP and the HMR
websocket). Dev mode runs this checkout's Python source, symlinked into
`runtime/dev-src/`, and builds the runtime with the `uv` on your PATH; the
runtime itself is the same one a packaged build uses.

Without Vite (`npm start`, after `(cd ../web && npm ci && npm run build)`)
it serves the prebuilt `apps/web/dist` and nothing reloads. `just
install-app` is for testing the packaged app, not for day-to-day work.

### DevTools and renderer log

Release builds disable DevTools (Ctrl+Shift+I does nothing); Ctrl+R reload
still works. Launch with `KOTOBA_DEVTOOLS=1` to enable them (dev mode always
has them). Renderer console warnings/errors, renderer crashes, hangs and
preload errors are appended to `renderer.log` in the app's logs dir (next to
`api.log`/`engine.log`; rotated to `renderer.log.1` past 2 MB).

### Opening files from the file manager

"Open with > Kotoba" passes the files on the command line (`src/openfiles.js`).
They wait until the api answers, also during first-run setup, and are then
imported like an upload; the first one opens. A second start hands its files
to the running app and quits. `POST /api/docs?reuse=true` returns the book
that was already made from the same file, unless it's in the Trash. The file
types are listed in four places that a test keeps in step:
`electron-builder.yml`, `build/installer.nsh`,
`packaging/aur/kotoba-audiobooks.desktop` and `src/openfiles.js`. Kotoba never
makes itself the default app. In dev mode: `npm start -- /path/to/book.epub`.

### Screen overlay (Omarchy)

Settings -> Playback -> "Show text overlay on screen" (off by
default, desktop app only) shows the sentence being read at the top of the
screen over other apps. The renderer calls `kotobaDesktop.setOverlay`
(`app-preload.js`), `main.js` validates it and `src/overlay.js` writes
`$XDG_RUNTIME_DIR/kotoba/now-reading.json` (hidden again on quit). Drawing
it is an Omarchy shell plugin: `scripts/install-omarchy-overlay.sh`, see
`integrations/omarchy/kotoba.overlay/README.md`.

## Phone companion

The desktop never listens on a port. The phone companion (ADR 32, contract in
`docs/phone-companion-plan.md`) works the other way round: the phone listens
on TCP 47800-47803 while its app is open, and the main process (`src/phone/`)
connects out to it, running a pinned self-signed TLS server and an allowlist
`/api/*` proxy over each dialed socket. The service starts once the api is up
and runs until the app quits; the Phone panel in the web app
(`window.kotobaDesktop.phone`) is only for pairing, status, revoking and
"send to phone". It finds paired phones by retrying their last address and by
sweeping the local private subnets. State lives in `<userData>/phone/`
(`identity.json`, `devices.json`, `inbox.json`, all 0600); deleting
`identity.json` un-pairs every phone.

To try it without Electron, against a running api socket:

```sh
node scripts/phone-dev-server.js --api-socket <api.sock> [--api-token <t>] --data-dir <dir>
```

It prints one JSON line, `{"uri":"kotoba-pair:?v=2&..."}`, logs status
events to stderr and stops on SIGINT/SIGTERM.

### Dev hooks (emulator testing, dev mode only)

Ignored in a packaged app. `KOTOBA_PHONE_EXTRA_HOSTS=127.0.0.1[,host...]`
adds hosts to the dialer's sweep, so an Android emulator reachable through
`adb forward tcp:47800 tcp:47800` is found like a LAN phone. `kill -USR2
<electron pid>` creates a pairing (same as the Phone panel) and logs
`[phone] dev pairing uri: kotoba-pair:?...`, which can be pasted into the
phone's "paste link" field.

## Tests

```sh
npm test
```

## Building packages

- **`scripts/install-app.sh`** (`just install-app`) builds the `.pacman`
  package and installs it, so you can run the real app on your own
  machine before anything is published.
- **`scripts/update-app.sh`** (`just update-app [ref]`) updates that
  installed app to the latest committed `origin/main`, or any ref: it
  builds in a clean worktree at `~/.cache/kotoba-build/checkout` with that
  version's own `install-app.sh`, closes and reopens a running Kotoba, and
  skips the build when that commit is already installed.
- **`scripts/release-app.sh`** checks that the lock files are current and
  publishable, assembles `resources/`, and runs `electron-builder` to
  produce the `.AppImage`, `.deb`, `.pacman` and `.tar.gz` under
  `apps/desktop/dist/`.
- **`scripts/release-aur.sh`** (`just release-aur`) publishes the AUR
  package `kotoba-audiobooks-bin` from `packaging/aur/`. It repackages the
  `.tar.gz` attached to the GitHub release `v<version>` (ADR 27).
  `./scripts/release-aur.sh --local` test-builds that package from your
  own `dist/` tar.gz without publishing anything.

When textpipe's, the api's or Kokoro's Python dependencies change, rerun
`scripts/lock-desktop-runtime.sh` and commit `runtime/`. `release-app.sh`
refuses stale lock files. `scripts/check-publishable.sh` also scans them
for dependencies that can't ship under Kotoba's license (ADR 26).

The executable, `.desktop` id and window class are `kotoba-audiobooks`,
not `kotoba` (an unrelated AUR package has that name). The name users see
is still "Kotoba". `main.js` sets `app.name` for the X11 window class and
keeps the userData directory at `~/.config/Kotoba`.

## Windows (CPU only, ADR 0037)

`scripts/build-windows-app.sh` builds
`dist/Kotoba-<version>-windows-x64-setup.exe` on Linux. It needs `wine`
(and `cabextract`, to take Microsoft's C++ runtime out of `vc_redist`),
because electron-builder uses it to write the icon and version into the
`.exe`. The installer is per-user (no admin prompt) and unsigned, so
SmartScreen asks "Run anyway" the first time. What differs from Linux:

- The api and engine listen on two fresh loopback ports per launch, not on
  unix sockets (`src/endpoint.js`). Every request except health needs the
  launch token.
- Data, models, runtime and logs live in `%LOCALAPPDATA%\Kotoba`.
- ffmpeg, espeak-ng and tesseract are bundled (`scripts/fetch-windows-tools.sh`),
  and so is Microsoft's C++ runtime (`tools/vcruntime`): a fresh Windows
  lacks it and ONNX Runtime's DLLs need it. `src/runtime.js` copies it next to the
  runtime's `python.exe`, since extension modules don't search PATH.
  The build puts the few DLLs `espeak-ng.exe` needs next to it as well.
- The runtime is always the CPU flavor (`runtime/requirements-cpu-windows.txt`).
- Closing the app asks the api to exit (`POST /api/shutdown`), then
  `taskkill /T /F` whatever is left.

The unit tests cover the Windows branches on Linux (`test/windows.test.js`,
with `platform: "win32"` injected).
