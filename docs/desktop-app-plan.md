# Plan: Kotoba as a desktop app (Electron)

Status: in progress, started 2026-09-29. Branch `easy-install`.

> **2026-10-27: the Docker parts of this plan are superseded.** The app
> now runs the api and Kokoro natively, with no Docker and no GHCR images
> (ADR 28, `docs/native-desktop-plan.md`). The Docker-era module
> contracts below (`src/docker.js`, `src/stack.js`, compose files) no
> longer exist. They're kept as a record. "Needs the owner" below is
> current.

## Goal

The desktop app is **the main way to use Kotoba**. Someone relatively
tech-savvy on **Linux (x86_64)** installs it like any other app and never
touches a repo, a terminal or a build:

1. Install Docker Engine (the app says how if it's missing).
2. Download the `.AppImage` (any distro), or install the `.deb`
   package, or on Arch `yay -S kotoba-audiobooks-bin` from the AUR
   (ADR 27).
3. Open **Kotoba**. A window shows "Starting…", then the app.
4. **Close the window: everything stops.** No background processes, no
   tray icon, nothing started at login.

The proof of concept (`apps/desktop/main.js` + `splash.html`, commit on
this branch) showed the approach works: 10 s from click to a working app
on a CPU-only laptop, and `docker compose down` on close.

## Decisions

- **Scope: Linux x86_64 only.** No Windows, macOS or ARM builds, images
  or code paths. Nothing should preclude them later, but don't write any.
- **Electron, not Tauri.** Playback is MediaSource + WebM/Opus. Tauri
  uses the OS webview (WebKitGTK on Linux), where that support needs
  extra GStreamer plugins the user may not have. Electron
  ships Chromium, so playback behaves exactly like in Chrome everywhere.
  The cost is ~100 MB, which is small next to the images.
- **Docker stays.** The engines need torch (ROCm/CPU); bundling that
  natively per OS is the pain Docker removes. Docker is a documented
  prerequisite, and the app detects it and says what to do if it's
  missing or stopped.
- **Prebuilt images from GHCR.** Users pull and never build. Images:
  - `ghcr.io/hylkw213/kotoba-api:<version>`
  - `ghcr.io/hylkw213/kotoba-kokoro:<version>-cpu`
  - `ghcr.io/hylkw213/kotoba-kokoro:<version>-rocm`
  - all linux/amd64 only.
  - `<version>` = the desktop app's `package.json` version, so an app
    always runs the images it was released with.
- **GPU:** ROCm when `/dev/kfd` exists, otherwise CPU. NVIDIA/CUDA is a later
  phase, out of scope here.
- **Only Kokoro in the app** for now: one `engine-kokoro` container (no
  replica pool, no Qwen3-TTS). Qwen3-TTS stays a repo-only feature.
- **Per-user data**, not in a repo: `~/.local/share/kotoba/data` and
  `~/.local/share/kotoba/models` (respecting `XDG_DATA_HOME`).
- **Compose project name `kotoba-app`**, so it never collides with a dev
  checkout's stack (`kotoba`, `kotoba-install`, ...). Port 8000 is still
  shared, so the app refuses to start (with a clear message) if 8000 is
  taken.
- **The repo route (`just up`) is unchanged** for development and for
  engines beyond Kokoro. `install.sh` and the always-on server instance
  (`just deploy`) do not survive this — once the desktop app is the
  supported way to use Kotoba, users get the app and developers clone +
  `just up` (see the CHANGELOG's 2026-09-29 entry).

## Architecture of `apps/desktop`

```
apps/desktop/
  package.json            electron + electron-builder, scripts: start, test, dist
  electron-builder.yml    packaging: AppImage, deb, pacman, tar.gz (x64)
  build/                  icon (icon.png 512x512) + .desktop metadata
  main.js                 Electron main process: window, splash, lifecycle
  splash.html             "Starting…" screen, progress, error states
  preload.js              exposes a tiny status API to splash.html only
  src/docker.js           find docker, check daemon, offer to start it
  src/gpu.js              pick flavor (rocm|cpu), video/render GIDs on Linux
  src/paths.js            data/models dirs, bundled compose file paths
  src/stack.js            compose lifecycle: pull, up, health, down
  resources/compose.yml       image-based stack for the app
  resources/compose.rocm.yml  ROCm overlay (devices, group_add, env)
  test/*.test.js          node:test unit tests (spawn/fs mocked)
```

### Module contracts (the agents build against these)

All modules are CommonJS, no dependencies beyond Node and Electron
(`src/*` must not require `electron`, so they're testable with plain
`node --test`). Commands go through an injectable runner, so tests never
run real docker.

```js
// src/docker.js
// run(cmd, args, {env, cwd, onLine}) -> Promise<{code, out}>   (spawn wrapper; onLine streams stdout+stderr lines)
// findDocker() -> Promise<string|null>          path of the docker CLI on PATH
// daemonStatus(docker) -> Promise<"running"|"stopped"|"no-permission">
//                                                no-permission = socket exists but user isn't in the docker group
// startDaemon() -> Promise<boolean>              `pkexec systemctl start docker` (graphical password
//                                                prompt); false if pkexec is missing or the user cancels
// waitForDaemon(docker, timeoutMs, onStatus) -> Promise<boolean>
// composeAvailable(docker) -> Promise<boolean>   `docker compose version`

// src/gpu.js
// detect({exists, statGid, getentGid}) -> {flavor: "rocm"|"cpu", videoGid?, renderGid?}
//   rocm when /dev/kfd exists

// src/paths.js
// resolvePaths({env, homeDir, resourcesDir}) -> {dataDir, modelsDir, composeFile, rocmOverlay}
//   base dir: $XDG_DATA_HOME/kotoba, else ~/.local/share/kotoba
//   creates dataDir/modelsDir if missing

// src/stack.js
// createStack({docker, version, flavor, gpu, paths, dev, repoDir, run}) -> {
//   pull(onProgress)        docker compose pull; progress lines to onProgress(text)
//   up()                    docker compose up -d (no build) for api + engine-kokoro
//   waitHealthy(timeoutMs)  polls http://127.0.0.1:8000/api/health
//   down()                  docker compose down
//   portInUse()             true if something other than our stack holds 127.0.0.1:8000
// }
//   Compose env: KOTOBA_VERSION, KOTOBA_FLAVOR, KOTOBA_DATA_DIR, KOTOBA_MODELS_DIR,
//   KOTOBA_HOME (host home, for the library import), VIDEO_GID, RENDER_GID,
//   project name "kotoba-app" (-p).
//   dev = true (KOTOBA_DEV=1 or running unpackaged from the repo): uses the repo's
//   docker-compose.yml with the local images instead, like the POC, project "kotoba-dev-app".
```

### `resources/compose.yml` (sketch)

```yaml
name: kotoba-app
services:
  api:
    image: ghcr.io/hylkw213/kotoba-api:${KOTOBA_VERSION}
    ports: ["127.0.0.1:8000:8000"]
    volumes:
      - ${KOTOBA_DATA_DIR}:/data
      - ${KOTOBA_MODELS_DIR}:/models
      - ${KOTOBA_HOME}:${KOTOBA_HOME}:rw   # library import; see "Known limits"
    environment:
      DATA_DIR: /data
      MODELS_DIR: /models
      HOST_HOME: ${KOTOBA_HOME}
  engine-kokoro:
    image: ghcr.io/hylkw213/kotoba-kokoro:${KOTOBA_VERSION}-${KOTOBA_FLAVOR}
    volumes: ["${KOTOBA_MODELS_DIR}:/models"]
    environment:
      HF_HOME: /models/hf
      ENGINE_DEVICE: ${KOTOBA_DEVICE:-cpu}
```

### Lifecycle in `main.js`

1. Single-instance lock (a second launch focuses the window).
2. Splash: find docker (else: how to install it) → daemon running? (else
   a "Start Docker" button → `startDaemon`; not in the docker group → the
   `usermod` fix and "log out and back in") → compose available? →
   port 8000 free? → first run or version change: `pull` with progress →
   `up` → `waitHealthy` → load `http://127.0.0.1:8000`.
3. Every failure is a splash error state with a readable message, a
   "Retry" button and "Show details" (the last command output), never a
   silent hang.
4. Close window / Ctrl-Q / SIGINT / SIGTERM / SIGHUP: splash "Stopping…",
   `down`, exit. Runs once.
5. Crash safety: on start, if our project's containers are already
   running (a previous kill -9), reuse them rather than failing.
6. External links open in the system browser.

## Workstreams (parallel, disjoint files)

| # | Workstream | Owns (only these files) |
|---|---|---|
| 1 | Desktop runtime modules | `apps/desktop/src/*`, `apps/desktop/resources/*`, `apps/desktop/test/*` |
| 2 | Desktop main process + UI | `apps/desktop/main.js`, `apps/desktop/splash.html`, `apps/desktop/preload.js` |
| 3 | Packaging | `apps/desktop/package.json`, `apps/desktop/package-lock.json`, `apps/desktop/electron-builder.yml`, `apps/desktop/build/*`, `scripts/release-app.sh` |
| 4 | Release images | `engines/base/Dockerfile`, `engines/kokoro/Dockerfile`, `apps/api/Dockerfile`, `scripts/release-images.sh`, `justfile`, `docker-compose.yml` |
| 5 | Docs | `README.md`, `CHANGELOG.md`, `CLAUDE.md`, `docs/architecture/decisions/0025-electron-desktop-app.md`, `apps/desktop/README.md` |

Workstream 2 builds against workstream 1's contracts above, not its
code. If a contract turns out wrong, the agent reports it instead of
editing the other side.

## Constraints for everyone

- Work in `/home/you/aldea/Kotoba-install` (branch `easy-install`).
  **Don't commit, push, or touch git state**; the lead reviews and commits.
- **Edit only your own files.** Anything else you need changed goes in
  your final report.
- This laptop's VPN blocks GitHub (github.com, objects.githubusercontent,
  raw.githubusercontent), Hugging Face's CDN and the Arch mirrors. npm and
  PyPI work. Don't try to work around it and don't ssh to arch-server (it
  needs an interactive Tailscale approval). Say what you couldn't verify.
- The Electron binary is already in `apps/desktop/node_modules`
  (v44.4.5). Don't reinstall or upgrade it. `npm install` of other
  packages is fine.
- Don't run `docker compose up`/`down` against the dev stacks, and don't
  start the app in a way that leaves containers running. Unit tests mock
  docker.
- Match the repo's style: comments explain why, not what.

## Verification (the lead does this after the agents)

- `node --test` in `apps/desktop`: all green.
- Launch the app on the laptop in dev mode: splash → app → close → no
  containers left (as in the POC).
- The error paths by hand: Docker stopped, port 8000 taken.
- On arch-server: `scripts/release-images.sh --no-push` builds all three
  images; the kokoro CPU image synthesizes with `--network none`.
- `scripts/release-app.sh` (or `npm run dist`) on arch-server builds the
  AppImage/deb/pacman (the laptop can't reach GitHub); start the AppImage
  against local images.
- Releases are built on arch-server, not GitHub Actions: the ROCm image
  (~21 GB) doesn't fit on Actions' free runners, and one build host keeps
  it simple.

## Needs the owner (can't be done by agents)

Going public is decided (2026-10-16, ADRs 26 and 27): public GitHub
releases and the AUR package `kotoba-audiobooks-bin` (the GHCR images
were retired on 2026-10-27, ADR 28). The owner does it. The PyMuPDF and EbookLib swaps have landed
(2026-10-17; `scripts/check-publishable.sh` passes and keeps blocking
them), and the second, 51-PDF regression corpus run passed with a go
from the owner (2026-10-18). What's left is the owner's:

- Make the GitHub repo public.
- Delete the GHCR packages `kotoba-api` and `kotoba-kokoro` (GitHub web
  UI, Packages): nothing uses them since ADR 28.
- Create the GitHub release `v<version>` and attach the AppImage, `.deb`,
  `.pacman` and `.tar.gz` from `release-app.sh`.
- Create an AUR account and add arch-server's SSH key to it, then run
  `scripts/release-aur.sh` (it asks before pushing).

## Known limits (documented, not fixed in this plan)

- **NVIDIA** support is a later phase (since ADR 28: a third runtime
  lock file with a CUDA torch backend).
- **Windows, macOS, ARM**: not planned.
