# Plan: Kotoba as a desktop app (Electron)

Status: in progress, started 2026-09-29. Branch `easy-install`.

## Goal

Someone relatively tech-savvy, on **Linux, macOS or Windows**, installs
Kotoba like any other app and never touches a repo, a terminal or a build:

1. Install Docker (Docker Desktop on Mac/Windows, Docker Engine on Linux).
2. Download and run the installer: `.dmg`, `.exe` or `.AppImage`/`.deb`.
3. Open **Kotoba**. A window shows "Starting…", then the app.
4. **Close the window: everything stops.** No background processes, no
   tray icon, nothing started at login.

The proof of concept (`apps/desktop/main.js` + `splash.html`, commit on
this branch) showed the approach works: 10 s from click to a working app
on a CPU-only laptop, and `docker compose down` on close.

## Decisions

- **Electron, not Tauri.** Playback is MediaSource + WebM/Opus. Tauri
  uses the OS webview (Safari's WebKit on macOS, WebKitGTK on Linux),
  where that support is patchy or needs extra GStreamer plugins. Electron
  ships Chromium, so playback behaves exactly like in Chrome everywhere.
  The cost is ~100 MB, which is small next to the images.
- **Docker stays.** The engines need torch (ROCm/CPU); bundling that
  natively per OS is the pain Docker removes. Docker is a documented
  prerequisite, and the app detects it and says what to do if it's
  missing or stopped.
- **Prebuilt images from GHCR.** Users pull and never build. Images:
  - `ghcr.io/hylkw213/kotoba-api:<version>`: linux/amd64 + linux/arm64
  - `ghcr.io/hylkw213/kotoba-kokoro:<version>-cpu`: linux/amd64 + linux/arm64
  - `ghcr.io/hylkw213/kotoba-kokoro:<version>-rocm`: linux/amd64 only
  - `<version>` = the desktop app's `package.json` version, so an app
    always runs the images it was released with.
- **GPU:** ROCm on Linux when `/dev/kfd` exists; CPU everywhere else
  (macOS, Windows, Linux without an AMD GPU). NVIDIA/CUDA is a later
  phase, out of scope here.
- **Only Kokoro in the app** for now: one `engine-kokoro` container (no
  replica pool, no Chatterbox/Qwen3-TTS/TADA). The big engines stay a
  repo/server feature.
- **Per-user data**, not in a repo: Electron's
  `app.getPath("userData")`/`data` and `/models`. On Linux that's
  `~/.config/Kotoba`, on macOS `~/Library/Application Support/Kotoba`, on
  Windows `%APPDATA%\Kotoba`.
- **Compose project name `kotoba-app`**, so it never collides with a dev
  checkout's stack (`kotoba`, `kotoba-install`, ...). Port 8000 is still
  shared, so the app refuses to start (with a clear message) if 8000 is
  taken.
- **The repo workflow is unchanged.** `just up`, tests and `just deploy`
  keep working as before. `install.sh` stays as the Linux/dev route.

## Architecture of `apps/desktop`

```
apps/desktop/
  package.json            electron + electron-builder, scripts: start, test, dist
  electron-builder.yml    packaging: AppImage+deb, dmg (x64+arm64), nsis
  build/                  icons (icon.png 1024x1024, generated per-OS formats)
  main.js                 Electron main process: window, splash, lifecycle
  splash.html             "Starting…" screen, progress, error states
  preload.js              exposes a tiny status API to splash.html only
  src/docker.js           find docker, check daemon, start Docker Desktop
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
// findDocker() -> Promise<string|null>          path of the docker CLI; checks PATH plus the
//                                                usual Docker Desktop locations on mac/windows
// daemonStatus(docker) -> Promise<"running"|"stopped"|"no-permission">
// startDockerDesktop() -> Promise<boolean>       mac: `open -a Docker`; win: start "Docker Desktop.exe";
//                                                linux: false (never sudo from the app)
// waitForDaemon(docker, timeoutMs, onStatus) -> Promise<boolean>
// composeAvailable(docker) -> Promise<boolean>   `docker compose version`

// src/gpu.js
// detect({platform, exists, statGid, getentGid}) -> {flavor: "rocm"|"cpu", videoGid?, renderGid?}
//   rocm only when platform === "linux" and /dev/kfd exists

// src/paths.js
// resolvePaths({userDataDir, resourcesDir}) -> {dataDir, modelsDir, composeFile, rocmOverlay}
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
      ENGINE_URLS_KOKORO: http://engine-kokoro:8101
  engine-kokoro:
    image: ghcr.io/hylkw213/kotoba-kokoro:${KOTOBA_VERSION}-${KOTOBA_FLAVOR}
    volumes: ["${KOTOBA_MODELS_DIR}:/models"]
    environment:
      HF_HOME: /models/hf
      ENGINE_DEVICE: ${KOTOBA_DEVICE:-cpu}
```

### Lifecycle in `main.js`

1. Single-instance lock (a second launch focuses the window).
2. Splash: find docker → daemon running? (else offer "Start Docker
   Desktop" on mac/win, or show the Linux fix) → compose available? →
   port 8000 free? → first run or version change: `pull` with progress →
   `up` → `waitHealthy` → load `http://127.0.0.1:8000`.
3. Every failure is a splash error state with a readable message, a
   "Retry" button and "Show details" (the last command output), never a
   silent hang.
4. Close window / Cmd-Q / SIGINT / SIGTERM / SIGHUP: splash "Stopping…",
   `down`, exit. Runs once.
5. Crash safety: on start, if our project's containers are already
   running (a previous kill -9), reuse them rather than failing.
6. External links open in the system browser.

## Workstreams (parallel, disjoint files)

| # | Workstream | Owns (only these files) |
|---|---|---|
| 1 | Desktop runtime modules | `apps/desktop/src/*`, `apps/desktop/resources/*`, `apps/desktop/test/*` |
| 2 | Desktop main process + UI | `apps/desktop/main.js`, `apps/desktop/splash.html`, `apps/desktop/preload.js` |
| 3 | Packaging | `apps/desktop/package.json`, `apps/desktop/electron-builder.yml`, `apps/desktop/build/*`, `.github/workflows/desktop.yml` |
| 4 | Release images | `engines/base/Dockerfile`, `engines/kokoro/Dockerfile`, `apps/api/Dockerfile`, `scripts/release-images.sh`, `justfile`, `.github/workflows/images.yml`, `docker-compose.yml` |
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
- `electron-builder --linux AppImage` on arch-server (the laptop can't
  reach GitHub); start the AppImage against local images.

## Needs the owner (can't be done by agents)

- A GitHub token with `write:packages` on arch-server, and the decision
  to make the images public (the repo can stay private).
- A Mac and a Windows machine to test the installers.
- Code signing (Apple Developer account / Windows certificate). Later:
  unsigned installers work, with a warning at first launch.

## Known limits (documented, not fixed in this plan)

- **Library import on Windows:** the api resolves library paths under the
  host home, which in the container is a Linux path. Mac and Linux work
  (same path inside and out); Windows needs a path translation. Later.
- **Speed on Mac/Windows** is CPU-only.
- **NVIDIA** support is a later phase (CUDA image + `--gpus all`).
