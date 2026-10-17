# `apps/desktop`

The Electron app that makes Kotoba a normal Linux app: open it, the
Docker stack comes up behind a splash screen, close the window and the
stack goes back down. See
`docs/architecture/decisions/0025-electron-desktop-app.md` for why
Electron and why Docker stays, and `docs/desktop-app-plan.md` for the
full design this was built against.

## Layout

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

`src/*` has no dependency on `electron` — only Node built-ins — so it
runs under plain `node --test` with no Electron runtime involved. All
shell-outs go through an injectable runner, so tests never invoke real
`docker`.

## Running it in dev mode

```sh
npm start
```

This launches the Electron app straight from the source tree
(`electron .`). Dev mode (detected via `KOTOBA_DEV=1`, or simply running
unpackaged from the repo) points the stack at the **repo's own**
`docker-compose.yml` and locally-built images instead of pulling from
GHCR, under its own Compose project name (`kotoba-dev-app`) so it never
collides with either a plain dev checkout (`kotoba`) or a packaged app's
stack (`kotoba-app`).

You need those local images built first — run `just up` once from the
repo root (or `docker compose build`) before `npm start`, the same way
you would for any other repo-based run. `npm start` does not build
images itself.

## Tests

```sh
npm test
```

Runs the `test/*.test.js` suite with `node --test`. These are unit tests
against `src/*` with `docker`/filesystem calls mocked via the injectable
runner — they don't touch a real Docker daemon and are safe to run on
the laptop.

## Building packages

Packaging (AppImage/deb/pacman) and the GHCR image releases are separate
concerns tied together only by version number:

- **`scripts/install-app.sh`** (`just install-app`) builds the images
  locally (`release-images.sh --no-push`), the `.pacman` package, and
  installs it: the way to run the real app on your own machine before
  anything is published. The app skips `docker compose pull` when its
  images are already in the local store, which is what makes that work.
- **`npm run dist`** (or `scripts/release-app.sh`) runs
  `electron-builder` to produce the `.AppImage`, `.deb`, `.pacman` and
  `.tar.gz` under `apps/desktop/dist/`, per `electron-builder.yml`.
- **`scripts/release-aur.sh`** (`just release-aur`) publishes the AUR
  package `kotoba-audiobooks-bin` from `packaging/aur/`, repackaging the
  `.tar.gz` attached to the GitHub release `v<version>` (ADR 27); Arch
  users then install with `yay -S kotoba-audiobooks-bin`.
  `./scripts/release-aur.sh --local` test-builds that package from your
  own `dist/` tar.gz (namcap included when installed) without publishing
  anything.

Every publishing step (`release-images.sh` without `--no-push`,
`release-aur.sh`) first runs `scripts/check-publishable.sh`, which refuses
if AGPL dependencies (PyMuPDF, EbookLib; both removed) ever come back
into the tree (ADR 26).

The executable, `.desktop` id and window class are `kotoba-audiobooks`,
not `kotoba` (an unrelated AUR package has that name); the name users see
is still "Kotoba". `main.js` sets `app.name` for the X11 window class and
keeps the userData directory at `~/.config/Kotoba`.
- **`scripts/release-images.sh`** builds and pushes the
  `kotoba-api`/`kotoba-kokoro:*-cpu`/`kotoba-kokoro:*-rocm` images to
  GHCR.

Both must run on **`arch-server`**, not the laptop: the laptop has no
GPU (can't build or test the ROCm image) and this laptop's network can't
reach GitHub. Build the images first, then the app — an app build embeds
no image content, but its version number is what the running app asks
Docker to pull, so the two need to agree (see below).

## How the app version ties to image versions

The desktop app's `package.json` `version` is the single source of
truth: `src/stack.js` passes it as `KOTOBA_VERSION` into
`resources/compose.yml`, which pulls
`ghcr.io/hylkw213/kotoba-api:<version>` and
`ghcr.io/hylkw213/kotoba-kokoro:<version>-<cpu|rocm>`. A given packaged
app therefore always runs the exact images it was released with — never
`latest`, never a drifted mix. Cutting a release means: bump
`package.json`'s version, run `scripts/release-images.sh` to publish
images at that version tag, then `scripts/release-app.sh` (`npm run
dist`) to build the app that points at them, attach its artifacts to the
GitHub release `v<version>`, and finally `scripts/release-aur.sh`. Dev mode sidesteps this
entirely by using the repo's local images instead of a version tag.
