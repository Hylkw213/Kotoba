# CLAUDE.md

Repo conventions for `audiobook-generator` (Kotoba). See the
implementation plan for architecture/milestones; this file is the quick
reference for working in the codebase day to day.

## Running things: locally, in short segments

Everything runs on the laptop now -- tests, the stack, the desktop app.
Nothing redirects to a server any more (the old `scripts/on-server.sh`
redirect and the `claude-guard.sh` hook are gone; ADR 21 is superseded).

- **Test in short segments, not the whole suite.** The full `just test`
  takes under a minute on the laptop (pytest-xdist; the slowest part is
  one textpipe run of `samples/book.pdf`), but while iterating, run only
  what you touched:
  one file (`cd apps/api && uv run pytest tests/test_export.py`), one test
  (`-k name`), `npx vitest run src/components/Foo.test.tsx` for the web.
  Same for anything that synthesizes: use a sentence or two of text, not a
  whole book.
- The laptop has no GPU, so engines run on CPU (`scripts/detect-gpu.sh`
  leaves out the ROCm overlay) -- slow but correct, another reason to keep
  synthesis tests short.
- ffmpeg-dependent api tests *skip* (not fail) when ffmpeg is missing --
  a green run with a large skip count isn't a full run.
- A GPU machine is optional and only used on purpose: `just remote <recipe>`
  (`scripts/remote.sh`, host from `KOTOBA_SERVER`) mirrors the working tree
  to a checkout there and runs a recipe (e.g. the full suite on the GPU), and
  release packages are built on an Arch machine (`scripts/release-app.sh`).
  The maintainer's own setup is in `CLAUDE.local.md` (not in the repo, if
  you have it). There is no always-on server instance: users run the
  desktop app.

## Getting changes into main: the `dev` branch

Changes no longer go to main one PR at a time. They land on the integration
branch `dev`, checked out in its own worktree (`~/Work/Kotoba-dev`;
`git worktree add ../Kotoba-dev dev` if missing) and pushed to GitHub by the
scripts below, and `dev` goes to main in one PR when the maintainer asks for
it. GitHub enforces this: the main ruleset requires the `from-dev` check
(`.github/workflows/source-branch.yml`), which fails every PR into main that
isn't from `dev`, and the `dev` ruleset lets only repo admins push,
force-push or delete `dev`.

- **Start work from `dev`**: `git worktree add -b <branch> ../Kotoba-<name> dev`.
  Only the scripts push `dev`; don't push it yourself and don't open PRs
  for single changes.
- **Finish**: commit on your branch, then `just land <branch> "Title (#issue)"`
  (`scripts/dev-land.sh`). It applies your branch's change on top of `dev`
  as one commit, runs the CI jobs for the files it touched locally
  (`scripts/dev-check.sh`, the same areas and commands as CI) and commits
  only if they pass; on a conflict or a failure `dev` stays as it was
  (`git rebase dev` in your worktree, fix, land again). Lands queue on a
  lock, so sessions can land at the same time. A land pushes `dev` to
  GitHub, then removes your branch, its worktree and its hub preview with
  the preview's data (`--keep` leaves them; anything uncommitted or in use
  stays). Never commit in the `dev` worktree by hand.
- **Name the issue** as `(#N)` in the message: the issue closes as soon as
  the land reaches GitHub (`.github/workflows/close-on-dev.yml`; GitHub
  itself only closes issues from the default branch).
- **Try it**: the hub (`just hub`) shows the `dev` worktree like any other,
  with everything landed so far.
- **To main** (only when the maintainer asks): `just promote` rebases `dev`
  on main, runs every check (`dev-check.sh --all`), pushes `dev`, opens the
  `dev` -> main PR with `Closes #N` for each issue and turns on auto-merge
  (rebase). After it merges, `just promote --sync` puts `dev` back on top
  of main (GitHub rewrites the commits) and force-pushes it.

## Python

- **Python 3.12 inside every container** (`engines/*`, `apps/api`). All
  Dockerfiles are pinned to `python:3.12-slim` (or `FROM
  audiobook-engine-base`, which is).
- **`uv` for everything local** — running tests, one-off scripts, the
  contract test. Don't create ad hoc venvs with `python -m venv`/pip; use
  `uv run --python 3.12 ...` (project-scoped) or `uv run --python 3.12
  --with <dep> ...` (dependency-light one-offs, e.g.
  `scripts/contract-test.sh`).
- Engine containers use plain `pip install` (see `engines/base/Dockerfile`,
  `engines/kokoro/Dockerfile`) — no `uv` inside images, to keep the ROCm
  wheel install straightforward and cacheable.
- `apps/api` is intentionally not pip-installed as a package (`[tool.uv]
  package = false` in `apps/api/pyproject.toml`); uvicorn imports
  `app.main:app` via its cwd-relative `sys.path` insertion, both in Docker
  and under `uv run`.

## The engine HTTP contract

Every `engines/*` container speaks the same HTTP contract
(`/health /info /voices /load /unload /synthesize`) via one shared
implementation, `engines/common/server.py`, wrapping a per-engine
`EngineBackend` (`engines/common/backend.py`).

**The wire schema lives in two places that must stay in sync:**

- `engines/common/schemas.py` — the source of truth.
- `apps/api/app/engine_schemas.py` — a verbatim mirror, so the API can
  validate engine responses without importing `engines` (which pulls in
  torch).

Whenever you touch either file, **run `just contract` after** (against a
running engine — defaults to Kokoro on `:8101`) to confirm the contract
still holds end-to-end. If you change the shape of the contract itself,
edit both files identically in the same change.

## Repo map

```
docker-compose.yml   compose.dev.yml   justfile
engines/
  base/               shared ROCm+python3.12 image every engine builds FROM
  common/             the one contract implementation (server/backend/schemas/audio/
                      guard/align/...)
  kokoro/             the default engine (preset voices, native word timings)
  kitten/ zonos/ voxcpm/
                      voice models the user turns on (ADR 38); voxcpm is GPU only
packages/textpipe/    books and documents -> clean text -> chunks (pure Python,
                      CPU-testable)
apps/api/             FastAPI: library, extraction, synthesis scheduler, exports, SSE.
                      Routers use services, never the other way round
apps/web/             React+Vite+TS SPA: library, reader, player, queue, settings
apps/desktop/         Electron app: runs the api + engines natively (no Docker),
                      starts them on open, stops them on close (see below)
apps/mobile/          Flutter phone app; its desktop side is apps/desktop/src/phone
tests/contract/       engine contract test, run against any engines/* container
tests/e2e/            Playwright, against a running stack
docs/architecture/    Structurizr (C4) model + decision records (`just diagrams`)
scripts/              justfile recipe bodies, CI checks, release and packaging
samples/              public-domain PDFs used by textpipe/api tests
```

## UI: atomic design (web and phone)

**Before any UI change, read `docs/ui-atomic-design.md`.** Both apps are
built from shared parts -- atoms (`Button`, `IconButton`) and molecules
(`Modal`) in `apps/web/src/ui/` (phone: `apps/mobile/lib/ui/`) -- and
features are built from those. Anything that looks or behaves the same in
more than one place is **one part, changed in one place**: never copy markup
or CSS into a feature, a feature's CSS on a part is layout only, a new look
is a new variant on the part, and when you find a copy you make it a part
and switch every copy over in the same change. `apps/web/CLAUDE.md` and
`apps/mobile/CLAUDE.md` have the short version, `apps/web/src/ui/README.md`
the catalogue. `apps/web/src/ui/atomic.guard.test.ts` fails the web tests
on copies; its baseline of raw elements per file only ever goes down.

## Desktop app (`apps/desktop`)

The Electron app that packages Kotoba as a normal Linux app: install it,
open it, a splash screen starts the api and the Kokoro engine, close the
window and they stop. No terminal, no tray icon, nothing left running.
Since ADR 28 it uses **no Docker**, and since ADR 30 **no TCP port** (the desktop opens no ports at all; the phone companion connects out to the phone, ADR 32): the api and
engine listen on unix sockets (`$XDG_RUNTIME_DIR/kotoba/{api,engine}.sock`) and
the window loads `kotoba://app`, a custom scheme the main process serves
(web build files, plus `/api/*` proxied over the socket with the launch
token and `Host: kotoba`; `src/scheme.js`). The renderer can't reach any
other network destination. Both run as native processes from a
Python runtime that the bundled `uv` builds on first run in
`~/.local/share/kotoba/runtime/`: a CPU or ROCm flavor
(`src/gpu.js`), from the pinned lock files in `apps/desktop/runtime/`.
Kotoba's own Python source ships in the app and goes on `PYTHONPATH`.
See ADR 25 and ADR 28, `docs/archive/native-desktop-plan.md`, and
`apps/desktop/README.md` for day-to-day developer notes.

- **Dev loop**: `just dev-app` runs the app with live reload -- Vite HMR
  for `apps/web`, `uvicorn --reload` for the api/textpipe, electronmon for
  the Electron main process (the engine isn't reloaded). Details in
  `apps/desktop/README.md`.
- **Handing a change to the maintainer to test: always through the
  worktree hub.** Don't open the Electron app, `just dev-app` or a dev
  server for them. From inside your worktree run
  `scripts/hub/hub up --title "…" --summary "…"` (`--issue N` too when
  there is one). It starts the hub if needed, saves your brief, starts
  your worktree at `http://<name>.localhost:7000` and prints the address:
  give the maintainer that address. For a web or api change, first run
  `scripts/hub/hub check`: it opens every page and book in a hidden browser
  and fails if one crashes. The title is one line saying what
  this version is; the summary says what changed and why, for someone
  who hasn't read the code. Each worktree's app starts with five test books
  in its library from `samples/`: a novel PDF (*Dr. Jekyll and Mr. Hyde*),
  a two-column paper, a scanned page (OCR) and two EPUBs. Rerun `hub up` (or `hub note`, which starts
  nothing) when the change changes. The maintainer answers in the
  conversation, not through the hub. If your branch predates the hub,
  run the main checkout's `scripts/hub/hub` from your worktree. For a
  phone change, also give `http://<name>.localhost:7000/__hub/phone`: the
  worktree's phone app on the hub's Android emulator, paired with its
  desktop app, hot-reloaded on save. Not covered, so the real app is still
  right for: Electron-only features (folder picker, phone pairing, updates,
  overlay), engine changes. First-run setup: the hub's **First start** button. Details: `scripts/hub/README.md`.
- **Dev mode** (`cd apps/desktop && npm start`) runs this checkout's
  Python source (symlinked into the runtime dir's `dev-src/`) and
  `apps/web/dist` (build it first). It needs `uv` on PATH.
- **Tests**: `cd apps/desktop && npm test` (`node --test`). These are unit
  tests against `src/*` with spawn/filesystem calls injected, so no
  process is started.
- **Lock files**: when textpipe's or the api's dependencies change, or
  Kokoro's (`engines/kokoro/Dockerfile`), rerun
  `scripts/lock-desktop-runtime.sh` and commit `apps/desktop/runtime/`.
  `release-app.sh` refuses stale ones (`--check`).
- **Host programs**: ffmpeg, espeak-ng and tesseract (+ English data)
  come from the distro. The packages depend on them; the AppImage checks
  at startup (`src/hostdeps.js`).
- **Windows** (ADR 37, CPU only): `scripts/build-windows-app.sh` builds a
  per-user NSIS installer on Linux (needs wine). There the api/engine use
  token-guarded loopback ports instead of sockets (`src/endpoint.js`);
  every `platform`-dependent branch is unit-tested with `platform: "win32"`
  injected (`test/windows.test.js`).
- **Releases**: `scripts/release-app.sh` builds the AppImage/deb/pacman/
  tar.gz (it assembles `apps/desktop/resources/`, which is generated and
  gitignored). There are no GHCR images any more.

## Extraction pipeline

`apps/api/app/services/extraction.py` runs `textpipe.pipeline.run` in a
`ProcessPoolExecutor` (`extraction_pool.py`: made by the first import, gone
again when idle) so a slow PDF doesn't block the event loop. `textpipe`'s `progress_cb` is a
plain sync callback invoked *inside the worker process*; it's bridged back
to the API's asyncio loop via a `multiprocessing.Manager().Queue()` plus a
drain thread (`loop.run_in_executor` + `call_soon_threadsafe`) — see that
file's docstring before changing the progress-reporting shape.

What the api starts and stops, in order, is `apps/api/app/startup.py`:
register the stop next to the start. No two services may import each other,
also not from inside a function (`tests/test_import_circles.py`): move what
both need to a module below them, or pass a callback in.

`apps/api/pyproject.toml` depends on `textpipe` via
`[tool.uv.sources] textpipe = { path = "../../packages/textpipe", editable
= true }`. If `uv sync` ever produces a `textpipe` install with no
importable module (silently missing `_editable_impl_textpipe.pth` in
`.venv/lib/python3.12/site-packages/` — this has happened after touching
`packages/textpipe/pyproject.toml` while an old build was cached), delete
`apps/api/uv.lock` and `apps/api/.venv` and re-run `uv sync`.

## Testing SSE endpoints

`httpx.AsyncClient` + `ASGITransport` (and Starlette's `TestClient`, in
this environment's package versions) fully buffer a request's response
before returning it — fine for normal JSON endpoints, but incompatible
with an intentionally endless SSE stream (`GET /api/docs/{id}/events`,
`GET /api/events`), which will hang forever waiting for a response that
never completes. `apps/api/tests/conftest.py::read_sse` drives the ASGI
app callable directly instead, reading `send()` messages as they arrive
and cancelling the app task once enough events have been seen — use it
(not `client.stream(...)`) for any new SSE test.

## Compose / GPU

- `docker-compose.yml` is CPU-safe by default; `x-engine-common` anchor
  carries GPU-neutral settings. ROCm-specific settings (`/dev/kfd`, `/dev/dri`,
  `group_add`, `MIOPEN_FIND_MODE=FAST`, etc.) live in the opt-in overlay
  `compose.gpu.yml`. `scripts/detect-gpu.sh` checks for `/dev/kfd` and
  automatically includes the overlay (via `COMPOSE_FILE` in `.env`) on a ROCm
  host, or omits it on CPU-only machines. It also writes the host's
  `VIDEO_GID`/`RENDER_GID` (read by the overlay's `group_add`) into `.env`.
- `engine-base` (compose profile `build`) builds the shared
  `audiobook-engine-base` image; `just build-base` runs it, and `just up`
  (`scripts/up.sh`: `scripts/doctor.sh` preflight, base build, start the
  Kokoro container, wait for `/api/health`) builds it
  too -- compose itself has no "build this other image first" primitive.
- All ports are bound to `127.0.0.1`, single-user. Since ADR 29 the api and
  engine also reject any `Host` that isn't `127.0.0.1`/`localhost` (421), any
  cross-site `Origin`/`Sec-Fetch-Site` (403), and -- when `KOTOBA_API_TOKEN` /
  `ENGINE_TOKEN` are set, which the desktop app does with a fresh random
  token per launch -- any `/api/*` request (engine: any path) except the
  health endpoint without `Authorization: Bearer <token>` (401). With the
  vars unset (plain `uv run`, compose, tests) only the Host/Origin checks
  apply and the api logs a dev-mode warning. Tests and curl must use
  `127.0.0.1`/`localhost` as host, unless the hostname is listed in
  `KOTOBA_ALLOWED_HOSTS` (api) / `ENGINE_ALLOWED_HOSTS` (engine), comma
  separated; compose sets `ENGINE_ALLOWED_HOSTS=engine-kokoro` because the
  api reaches the engine by that name.
- **The ports above are the compose / `uv run` path only.** The desktop app
  (ADR 30) binds none: the api runs `uvicorn --uds <path>`, and
  `ENGINE_UDS` sets the engine's socket (honored by `engines/common/run.py`;
  the api's `EngineManager` then uses an httpx unix-socket transport). To
  curl the desktop app's api, see `apps/desktop/README.md`.

## Tests

- `just contract [url]` — engine HTTP contract, works against any
  `engines/*` container.
- `just test` — runs the `packages/textpipe`, `apps/api` and `apps/web` tests.
- `just types` — pyright, ruff and the desktop's TypeScript check; CI runs
  them in the `api`, `textpipe` and `desktop` jobs. An exception names its
  rule and says why: `# pyright: ignore[rule] -- reason`.
- `just generate-phone-fixtures` — after a change to an api answer the phone
  reads: rewrites `apps/mobile/test/fixtures/api/`, which the phone's
  `api_contract_test.dart` parses. An api test fails when they are stale.
- `just smoke` — end-to-end compose-up + health + synth check.

## Releases: picking the version

When asked to cut a release, choose the bump yourself; don't ask which
number to use. The rules are in `CONTRIBUTING.md` ("Versions and
releases"). Look at `scripts/release.sh --notes Unreleased` (the entries
in `changelog.d/` and under `## Unreleased` in `CHANGELOG.md`) and at
`git log $(git describe --tags --abbrev=0 --match 'v*')..origin/main`:

- anything breaking (old library/settings/exports unreadable, a feature
  removed, a manual step on upgrade): `major`, but while the version is
  `0.x` use `minor` instead. Never go to `1.0.0` unless the maintainer
  says so.
- otherwise any new feature or visible behavior change: `minor`.
- otherwise (fixes, docs, dependency updates): `patch`.

If those notes are empty or don't cover what's on `main`, add the missing
entries as files in `changelog.d/` first (in a PR; see its README). Then run
`scripts/release.sh <major|minor|patch>` on a clean `main` that matches
`origin/main`, and say which bump you chose and why. Stop at the draft
release: the maintainer tries the packages and publishes it.
