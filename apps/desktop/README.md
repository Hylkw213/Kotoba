# `apps/desktop`

The Electron app that makes Kotoba a normal Linux app: open it, the api
and the Kokoro engine start behind a splash screen, close the window and
they stop. It uses no Docker (ADR 28): both run as native processes from
a Python runtime the bundled `uv` builds on first run. See
`docs/architecture/decisions/0025-electron-desktop-app.md` for why
Electron, `0028-native-desktop-runtime.md` for why it's native, and
`docs/native-desktop-plan.md` for the design.

## Layout

```
apps/desktop/
  package.json            electron + electron-builder, scripts: start, test, dist
  electron-builder.yml    packaging: AppImage, deb, pacman, tar.gz (x64)
  build/                  icon (icon.png 512x512) + .desktop metadata
  main.js                 Electron main process: window, splash, lifecycle
  splash.html             "Starting…" screen, progress, error states
  preload.js              exposes a tiny status API to splash.html only
  src/run.js              spawn-and-collect helper, `which`
  src/hostdeps.js         ffmpeg / espeak-ng / tesseract present? install command per distro
  src/gpu.js              pick flavor: rocm | cpu | rocm-no-access
  src/paths.js            data/models/runtime dirs, where the Python source lives
  src/runtime.js          build/verify/clean up the uv venv for a flavor
  src/procs.js            start/stop the engine + api, stale-process cleanup, logs
  runtime/                pinned, hashed lock files (scripts/lock-desktop-runtime.sh)
  resources/              generated, gitignored (scripts/assemble-desktop-resources.sh)
  test/*.test.js          node:test unit tests (spawn/fs injected)
```

`src/*` has no dependency on `electron`, only Node built-ins, so it runs
under plain `node --test` with no Electron runtime involved. Every spawn
goes through an injected function, so tests never start a real process.

## How a launch goes

1. **Host programs**: ffmpeg, espeak-ng and tesseract with English data
   must be on PATH. If one is missing, the app shows the install command
   for your distro.
2. **Flavor**: `rocm` when `/dev/kfd` and a `/dev/dri/renderD*` node are
   both openable by the user, else `cpu`. If an AMD GPU is there but not
   accessible, the app shows the `usermod -aG render,video` fix and a
   "Use CPU instead" button. That choice is remembered in
   `~/.config/Kotoba/settings.json`. `KOTOBA_FLAVOR=cpu|rocm` overrides
   all of this.
3. **Runtime**: `~/.local/share/kotoba/runtime/venv-<flavor>-<hash>/`,
   built by `uv` from `runtime/requirements-<flavor>.txt` plus
   `requirements-nodeps.txt` (kokoro itself, `--no-deps`). It's only
   rebuilt when the lock files change. Other venvs and uv's cache are
   deleted after a successful build.
4. **Models**: the api's sentence-splitter and NLTK data are fetched once
   into `~/.local/share/kotoba/models`. Kokoro's weights come on first use,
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

## Running it in dev mode

```sh
(cd ../web && npm ci && npm run build)   # once, and after web changes
npm start
```

Unpackaged (or with `KOTOBA_DEV=1`), the app runs this checkout's Python
source, symlinked into `runtime/dev-src/`, so Python edits apply on the
next launch. It serves `apps/web/dist` and builds the runtime with the
`uv` on your PATH. The runtime itself is the same one a packaged build
uses.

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
