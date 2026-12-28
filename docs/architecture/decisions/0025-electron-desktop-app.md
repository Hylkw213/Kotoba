# 25. Electron desktop app as the main way to use Kotoba

Date: 2026-09-29

## Status

Proposed. Amended by ADR 28 (2026-10-27): the app runs natively, and the
"Docker stays" and "Prebuilt images from GHCR" decisions below no longer
apply.

## Context

Installation was `curl | bash` into a git clone, then `just up`: install
Docker/Compose/just/git, build ~21 GB of images, wait 10-30 minutes, open a
browser tab. That's a fine route for a developer or a server, but it asks
a normal user to run a shell script, own a git checkout, and keep a
terminal concept in their head ("is the stack still running?"). There's no
icon to click and no way to just close the thing.

The goal is an app: install like any other Linux app, open it, use it,
close it and everything stops — no background processes, no tray icon,
nothing started at login. A proof of concept (`apps/desktop/main.js` +
`splash.html`) showed the shape works: ~10 s from click to a working app
on a CPU-only laptop, `docker compose down` on window close.

## Decision

Build `apps/desktop`, an Electron app, and make it the primary way to run
Kotoba, documented first in the README. Key choices:

- **Electron, not Tauri.** Playback depends on MediaSource + WebM/Opus
  (ADR 9). Tauri uses the OS webview — WebKitGTK on Linux — where that
  needs GStreamer plugins a user may not have installed. Electron ships
  Chromium, so playback behaves exactly as it does in Chrome on every
  machine, at the cost of a larger app (~100 MB), which is small next to
  the images it manages.
- **Docker stays.** The engines need torch (ROCm or CPU); bundling that
  natively per distro is exactly the pain Docker already solves. Docker
  Engine is a documented prerequisite — the app detects it and tells the
  user what to do if it's missing, stopped, or the user isn't in the
  `docker` group.
- **Prebuilt images from GHCR, never built locally.** `kotoba-api`,
  `kotoba-kokoro:<version>-cpu` and `-rocm`, all `linux/amd64`. `<version>`
  is the desktop app's own `package.json` version, so a given app build
  always runs the images it shipped with — no drift between app and
  stack.
- **Linux x86_64 only.** No Windows, macOS or ARM builds, images, or code
  paths. Nothing in the design precludes them later; nothing is built for
  them now.
- **GPU auto-detected, same rule as the repo path**: ROCm when `/dev/kfd`
  exists (ADR 22), else CPU. NVIDIA/CUDA is a later phase.
- **Only Kokoro ships in the app.** One `engine-kokoro` container, no
  replica pool (Chatterbox and TADA were removed on 2026-09-28, Qwen3-TTS
  on 2026-10-28).
- **The stack lives only while the window is open.** Close the window
  (or Ctrl-Q, or SIGTERM) and the app runs `docker compose down` before
  exiting. There's no tray icon and nothing survives the window closing,
  by design — this is the point of the app over the repo route.
- **Per-user data outside any repo**: `~/.local/share/kotoba/data` and
  `~/.local/share/kotoba/models` (respecting `XDG_DATA_HOME`), not a
  checkout's `data/`/`models/`.
- **A dedicated Compose project name, `kotoba-app`**, so the app's stack
  never collides with a dev checkout's (`kotoba`, `kotoba-install`, ...).
  Port 8000 is still shared process-wide, so the app refuses to start
  with a clear message if something else already holds it.
- **The repo workflow is unchanged.** `just up`, the test suite and
  `just deploy` keep working exactly as before; `install.sh` stays as the
  developer/server route, documented second in the README.

## Consequences

- Docker Engine is still required — this removes the git/build/terminal
  parts of the old route, not the Docker dependency itself. A user who
  doesn't have Docker still has to install it (the app says how).
- First run pulls images over the network instead of building them; no
  build step, but still a wait proportional to image size and the user's
  connection.
- Background generation (`Generate all`) and exports only happen while
  the app is open, since the stack stops on close. This is a deliberate
  trade against the old always-on server/repo model, not an oversight —
  someone who wants unattended background synthesis still wants the
  server route (`just deploy` to `arch-server`), not the desktop app.
- The app itself is small (~100 MB, mostly Chromium) next to the images
  it pulls (~21 GB for a ROCm build); the app's size is not the
  bottleneck for install time.
- Releases are built on `arch-server`, not GitHub Actions: the ROCm image
  is too large for Actions' free-tier runners, and one build host keeps
  the process simple. `scripts/release-images.sh` publishes the GHCR
  images; `scripts/release-app.sh` (or `npm run dist`) builds the
  AppImage/deb/pacman packages, plus (since 2026-10-16) the tar.gz that
  `scripts/release-aur.sh` publishes to the AUR as
  `kotoba-audiobooks-bin` (ADR 27).
- Two parallel install routes now exist (desktop app vs. `install.sh` +
  `just up`) and both have to keep working — the README documents both,
  desktop first.
- **2026-09-29**: once the desktop app was the only supported way to use
  Kotoba, the install/deploy surface it replaced was removed rather than
  kept as a second, unused path: `install.sh`, the always-on server
  instance on `arch-server` (`scripts/deploy.sh`, `scripts/server-down.sh`,
  `scripts/library-sync.sh`, `just deploy`/`server-down`/`library-sync`,
  the persistent `tailscale serve` mapping), and the Kokoro replica pool
  *as deployed* (`engine-kokoro-2..6`, `KOKORO_REPLICAS`,
  `ENGINE_URLS_KOKORO` — the pool-aware code stays, see ADR 11's status
  note). The Kubernetes/minikube path and the finished `spikes/` proof of
  concept came out in the same change, unrelated to this decision but for
  the same reason: nothing exercised them anymore. `just up` / `just dev`,
  and `arch-server` as a build/test machine (`just remote`,
  `scripts/release-images.sh`, `scripts/release-app.sh`), are unaffected.
  See the CHANGELOG's 2026-09-29 entry.

- **2026-10-16**: distribution and licensing are decided in two
  follow-ups. ADR 26: Kotoba is PolyForm Noncommercial, so the AGPL
  PyMuPDF has to go, and nothing (images, releases, AUR) is published
  until it has; 0.1.0 is never published, 0.2.0 was tagged while the
  repo was still private, and 0.3.0 is the first public version. ADR 27: on Arch the app is the AUR package
  `kotoba-audiobooks-bin`, and the executable, `.desktop` id and
  WM_CLASS are renamed `kotoba-audiobooks` (the AUR's `kotoba` is an
  unrelated dictionary). The AUR package declares Docker as a
  dependency, unlike the deb/AppImage, where the "the app detects it
  and tells the user" fallback above still applies.

- **2026-10-27**: ADR 28 drops Docker from the desktop app. The ROCm
  torch wheel bundles the ROCm userspace, so the engine and api run as
  native processes from a Python runtime that the bundled `uv` builds on
  first run. The GHCR images and `scripts/release-images.sh` are retired,
  and the AUR package depends on ffmpeg/espeak-ng/tesseract instead of
  Docker.

## Source

`apps/desktop/`, `docs/archive/desktop-app-plan.md`

- **2026-12-08**: the first public release is **0.1.0** after all. The
  repository was recreated with a scrubbed history before going public,
  the old 0.2.0 tag and release were dropped, and versions restart at
  0.1.0. The PyMuPDF-era 0.1.0 builds mentioned above were never
  published and are not this 0.1.0: those were built from pre-ADR-26
  source; this one is built from the AGPL tree (ADR 34) with no PyMuPDF.
