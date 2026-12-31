# Development

How to run Kotoba from source, the day-to-day recipes, and how the tests
are organised. `CLAUDE.md` in the repo root holds the working conventions
in more detail.

## Build and install the app from a clone (Arch)

Until release packages are published, build the desktop app yourself. From
a clone:

```sh
./scripts/install-app.sh      # or: just install-app
```

It builds the `.pacman` package, then installs it with `yay -U`. Afterwards
Kotoba is in your app launcher. Re-run it after changing code
(`--no-install` only builds). Needs npm.

To update to a newer version later:

```sh
./scripts/update-app.sh       # or: just update-app
```

It builds the latest `origin/main` (or a branch/commit you name) in a
separate clean checkout, so uncommitted work in your clone doesn't end up in
the app. It closes Kotoba if it's open, installs, and reopens it, and does
nothing when that version is already installed.

## Running from source: the Docker stack

The Docker/compose stack is the developer route; users run the desktop app.

```sh
yay -S --needed docker docker-compose docker-buildx just git
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
newgrp docker          # or log out and back in

git clone https://github.com/Hylkw213/Kotoba.git
cd Kotoba
just up
```

The first `just up` takes 10-30 minutes because it builds the images: about
21 GB with an AMD GPU, a few GB without one. After that it starts in
seconds. If anything is missing, it stops and tells you what to fix. Run
`just doctor` to see that check on its own.

GPU detection and the Docker/CPU notes are in
[configuration](configuration.md#gpu-sourcedocker-stack).

### What `just up` does

In this order:

- **Checks the host** (`just doctor`, which you can also run on its own) and
  stops with a fix-it hint if Docker, Compose, permissions, disk or ports
  aren't right.
- **Configures `.env`**: GPU or CPU mode and your GPU device groups. All of
  this is detected automatically.
- **Builds the images.** The first build downloads torch: about 21 GB of
  image with a GPU, a few GB on CPU. Allow 10-30 minutes, depending on your
  connection. Later runs reuse the cache.
- **Starts the app** and waits until it answers.

Then drop a PDF or EPUB into http://localhost:8000 and press play once it's
extracted. The first playback downloads the Kokoro voice model (~0.3 GB)
from Hugging Face and loads it, which takes under a minute.

The api container bind-mounts your home directory so the library-folder
import can read ebooks from anywhere under it (see `docker-compose.yml`).

### Other distros

Not tested yet. Any Linux with Docker Engine, the Compose v2 plugin and
[`just`](https://github.com/casey/just) should work. Install those and git
with your package manager, then `git clone` + `just up` as above. On
Debian/Ubuntu that means Docker from
https://docs.docker.com/engine/install/ and `sudo apt install just`. No
`just`? Then `./scripts/up.sh` does the same as `just up`.

### Uninstalling the source stack

Run `just down`, then `docker image rm $(docker images 'audiobook-*' -q)`,
then delete the folder. `data/` and `models/` are written by containers
running as root, so delete those with `sudo rm -rf data models` first.

## Recipes

Run `just --list` for everything. The common ones:

| Command | What it does |
|---|---|
| `just up` | Start the stack (builds whatever changed first) |
| `just down` | Stop |
| `just logs` | Follow the logs |
| `just doctor` | Check this machine is set up right |
| `git pull && just up` | Update |
| `just dev` | api with source mounted + `uvicorn --reload`; engine-kokoro unchanged |
| `just dev-app` | Desktop app with live reload (Vite HMR, `uvicorn --reload`, electronmon) |
| `just models` | Pre-pull model weights into `./models/hf` |
| `just test` | All test suites (slow) |
| `just contract [url]` | Engine HTTP contract test (default Kokoro on `:8101`) |
| `just e2e` | Browser E2E suite |
| `just smoke` | End-to-end compose-up + health + synth check |
| `just prune` | Reclaim disk space under `./data` |
| `just diagrams` / `just diagrams-check` | Serve / parse-check the architecture model |
| `just install-app` / `just update-app` | Build and install the desktop app (Arch) |
| `just mobile-test` / `just mobile-apk` | Phone companion tests / release APK |
| `just install-overlay` | Install the Omarchy screen-overlay plugin (shows the sentence being read; `--uninstall` removes it) |

## Dev loop

- **Frontend**: run the API as above and the Vite dev server separately
  (`cd apps/web && npm install && npm run dev`). Its dev server proxies
  `/api` to `localhost:8000` (see `apps/web/vite.config.ts`).
- **Desktop app**: `just dev-app`, or `cd apps/desktop && npm start` to run
  this checkout's Python source and `apps/web/dist` (build it first; needs
  `uv` on PATH). Details in [apps/desktop/README.md](../apps/desktop/README.md).
- **Python**: use `uv` (`uv run --python 3.12 ...`); Python 3.12 is the
  target everywhere.

## Tests

Test in short segments while iterating: the full `just test` takes 10+
minutes. Run only what you touched:

```sh
cd apps/api && uv run pytest tests/test_export.py      # one file
cd apps/api && uv run pytest -k name                    # one test
cd apps/web && npx vitest run src/components/Foo.test.tsx
cd apps/desktop && npm test                             # node --test
```

The suites:

- `just test`: `packages/textpipe` pytest, `apps/api` pytest, the engines'
  pytest, `apps/web` `npm run test`.
- `scripts/engine-tests.sh`: only the engines' own tests (`engines/*/tests`),
  with fakes: no model, torch or GPU.
- `just contract [url]`: the engine HTTP contract suite against any running
  `engines/*` container. Defaults to Kokoro on `:8101`. Run it after
  touching `engines/common/schemas.py` or `apps/api/app/engine_schemas.py`
  (the two must stay identical).
- `just e2e`: the browser tests (Playwright, headless Chromium): adding a book,
  playing it with the words highlighted, chapters, the keyboard, search and an
  MP3 export. They build the web app and start their own api, on an empty
  library with a fake voice: no Docker or model. `BASE_URL=http://localhost:8000`
  uses a stack that already runs, and its voice; on a slow CPU add
  `E2E_TIMEOUT_SCALE=8`, which multiplies every wait. CI runs them too.
- `just smoke`: end-to-end: brings up `api` + `engine-kokoro`, uploads
  `samples/outline.pdf`, polls extraction, synthesizes the first chunk,
  `ffprobe`-asserts it's valid Opus audio with a word-level sidecar, then
  cleans the doc up. Can also run against an already-running server:
  `API_URL=http://localhost:8010 ENGINE_URL=http://localhost:8101
  ./scripts/smoke.sh`.
- `just prune [--yes] [--export-days N] [--data-dir DIR]`: reclaims disk
  space under `./data`: orphaned doc directories, stale audio (old speed
  variants, and voices no longer in use by any document), stale sidecars
  (after a re-extraction changes chunk text), and exports older than
  `--export-days` (default 30). **Dry-run by default**: prints what it would
  delete and the total bytes reclaimed; pass `--yes` to actually delete.
  Safe to run anytime the stack is up or down (it only touches files and
  the SQLite DB directly, no HTTP calls). Data written by the containers is
  root-owned; if deletions fail due to permission errors, run `sudo just
  prune --yes` or `docker compose exec api sh -c 'rm -rf /data/docs/<id>'`.
- `just mobile-test`: the Flutter app's tests.

The synthesis tests are slow on CPU; use a sentence or two of text, not a
whole book. ffmpeg-dependent api tests *skip* (not fail) when ffmpeg is
missing, so a green run with many skips is not a full run.

## README screenshots

The pictures in `docs/images/` (screenshots in light and dark, shown by the
README to match the visitor's GitHub theme, and `demo.gif`) come from
`scripts/screenshots.sh`. Rerun it after a visible UI change and commit what it
wrote. It runs the real api and Kokoro engine from the desktop app's runtime
with a throwaway data directory and a library of public-domain books (Standard
Ebooks, from GitHub, and the Don Quixote pair in `samples/`). With Playwright it
captures the reader while it plays, Listen mode, the library, a language book
beside its translation, and the demo. It takes a few minutes on the CPU. The
top of the script says how to run it without the desktop app.

The phone's pictures in the README are the Play Store's,
`apps/mobile/play/screenshots/` (see the README there).

## Repository layout

```
docker-compose.yml   compose.dev.yml   compose.gpu.yml   justfile
engines/
  base/               shared ROCm+python3.12 image every engine builds FROM
  common/             the one engine-contract implementation (server/backend/schemas/audio/...)
  kokoro/             the engine (preset voices, native word timings)
packages/textpipe/    PDF/EPUB -> clean text -> chunks (pure Python)
apps/api/             FastAPI: documents, engines, settings, exports, SSE
apps/web/             React + Vite + TypeScript reader
apps/desktop/         Electron app: runs the api + Kokoro natively
apps/mobile/          Flutter Android phone companion
tests/contract/       engine contract test
docs/architecture/    Structurizr (C4) model + decision records
scripts/              recipe bodies (contract-test.sh, smoke.sh, up.sh, ...)
samples/              public-domain PDFs used by tests
```

For the architecture rather than the file list, `docs/architecture/` holds a
Structurizr (C4) model of the whole system: context, containers,
components, the end-to-end flows, the development deployment environment,
and the decision records covering why things are the way they are. `just
diagrams` renders it on http://localhost:8080;
[docs/architecture/README.md](architecture/README.md) says what each view
answers.

## Maintainer notes

These are for maintainers with a separate GPU build machine; contributors
can ignore them.

**Running tests on a remote GPU machine (optional).** Tests run locally by
default (`just test`, or better one file at a time while iterating). When
you want a remote GPU box instead, `just remote <recipe>`
(`scripts/remote.sh`) runs any recipe there against a snapshot of your
current working tree (uncommitted changes included; `.gitignore`
respected, so no `node_modules`/`.venv`/`data`), in a separate dev checkout
on that machine. First run bootstraps `apps/web`'s `npm ci`; `uv` handles
the Python side on demand.

```sh
just remote test        # full suite on the remote machine (~3 min vs 10+ on a laptop)
just remote contract    # engine contract test against the remote's kokoro
just remote-shell       # ssh into the dev checkout
```

The remote needs `ffmpeg` (else the audio tests *skip*), `nodejs`+`npm`
(web tests) and `rsync` (exact incremental mirror; without it a tar
snapshot is used and stale files aren't removed): `yay -S --needed nodejs
npm ffmpeg rsync`. Don't run `up`/`dev`/`smoke` through `just remote` while
something else already holds `127.0.0.1:8000`/`:8101` on that machine.

Release packages (`scripts/release-app.sh`, `just release-aur`) are built
on that machine too; see `docs/archive/desktop-app-plan.md`. When lock files change
(textpipe, api or Kokoro dependencies), rerun
`scripts/lock-desktop-runtime.sh` and commit `apps/desktop/runtime/`;
`release-app.sh` refuses stale ones.
