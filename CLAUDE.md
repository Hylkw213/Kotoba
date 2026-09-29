# CLAUDE.md

Repo conventions for `audiobook-generator` (local Speechify). See the
implementation plan for architecture/milestones; this file is the quick
reference for working in the codebase day to day.

## Where things run (laptop vs. arch-server)

The laptop is an **editor only**: it has no GPU and the api suite takes
10+ min there. Everything that executes -- tests, contract/smoke/e2e runs,
anything touching engines or the GPU -- runs on `arch-server`:

- `just remote <recipe>` (`scripts/remote.sh`) mirrors the *working tree*
  (uncommitted edits included, `.gitignore` respected) to the server's
  separate dev checkout `~/aldea/Kotoba-dev` and runs the recipe there,
  output streamed back. `just remote test` is the default "run the
  tests" command; `just remote-shell` for poking around. Never run
  `up`/`dev`/`smoke` this way while the production stack is up (same
  ports) -- that's what `just deploy` is for.
- The **production** instance is the other checkout, `~/aldea/Kotoba`,
  updated only from committed `main` via `just deploy` (push over ssh +
  `just up` + health check), stopped via `just server-down`. See README
  "Deploying to the server".
- This is enforced, not just advised: `just test` / `contract` / `e2e`
  redirect themselves to `just remote <recipe>` when `uname -n` isn't
  `arch-server` but `arch-server` resolves (`scripts/on-server.sh`; on
  anyone else's clone it doesn't, so they run locally), and a `PreToolUse` hook
  (`.claude/settings.json` -> `scripts/claude-guard.sh`) blocks bare
  `pytest` / `vitest` / `npm test` / `docker compose up` / `just smoke|up|dev`
  on the laptop. Prefix a command with `KOTOBA_FORCE_LOCAL=1` to run a
  single quick test file locally on purpose -- that's the only sanctioned
  local execution.
- ffmpeg-dependent api tests *skip* (not fail) when ffmpeg is missing --
  a green run with a large skip count isn't a full run; the server needs
  `ffmpeg`, `nodejs`/`npm` (web tests) and `rsync` installed.

## Server power state: arch-server suspends, it doesn't power off

`arch-server` spends most of its time either fully off (rare) or **suspended**
(`systemctl suspend`, S3) — expect `just deploy`/`just remote <recipe>` to
sometimes need to wake it first, and don't be surprised if it's unreachable
between sessions.

- **Wake it**: `just deploy -- --wake` (Wake-on-LAN, relayed via
  `arch-homelab`, then deploys) — or, for an interactive session, run
  `~/aldea/tailscale/scripts/server-session.sh` from the laptop: wakes it,
  `ssh`es in, and asks (`[Y/n]`, Enter = yes) whether to suspend it again the
  moment that ssh session ends, however it ends.
- **Stop it**: `just server-down -- --poweroff` stops the Kotoba stack, pulls
  the library folder back to the laptop, then **suspends** the server —
  despite the flag's name. This isn't a shortcut or a bug: `arch-server` is
  deliberately configured (2026-09-25) so that suspend is the *only* way it
  goes down — a literal `poweroff`/`halt`/`shutdown` typed on the box itself
  gets silently redirected to suspend too (wrapper scripts + masked systemd
  units, see `~/aldea/tailscale/scripts/server-disable-poweroff.sh`), because
  a real power-off, after sitting off for many hours, sometimes failed to
  come back with Wake-on-LAN — suspend keeps the NIC's standby power live the
  whole time and wakes in well under a minute. `sudo systemctl poweroff`
  needs a password now (only `reboot`/`suspend` are passwordless); don't
  "fix" this by adding it back.
- **Full story, troubleshooting, and every other tailnet/WoL detail**:
  `~/aldea/tailscale/README.md` (a separate repo/machine's docs, not
  checked into this one) — read it before changing anything in
  `scripts/server-down.sh`, `scripts/deploy.sh`, or any script under
  `~/aldea/tailscale/scripts/`. That repo may have its own uncommitted,
  in-flight edits from a concurrent session; check `git status` there before
  touching any file in it.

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

## Repo map (M2 subset — see the plan for the full picture)

```
docker-compose.yml   compose.dev.yml   justfile
engines/
  base/               shared ROCm+python3.12 image every engine builds FROM
  common/             the one contract implementation (server/backend/schemas/audio/...)
  kokoro/             the only engine actually implemented in M0
  chatterbox/ qwen3tts/ tada/   Dockerfiles staged for M5/M6, not yet built
packages/textpipe/    PDF -> clean text -> chunks (pure Python, CPU-testable; M1)
apps/api/             FastAPI: /api/health, /api/engines, /api/docs/* + SSE (M2);
                      multi-stage Dockerfile builds apps/web into its static dir
apps/web/             React+Vite+TS SPA: upload/library/reader (M2); playback is
                      a disabled placeholder until M3
apps/desktop/         Electron app: pulls prebuilt GHCR images, starts the stack
                      on open, stops it on close (see below)
tests/contract/       engine contract test, run against any engines/* container
docs/architecture/    Structurizr (C4) model + decision records (`just diagrams`)
scripts/              justfile recipe bodies (contract-test.sh, smoke.sh, download-models.sh)
samples/              public-domain PDFs used by textpipe/api tests
```

## Desktop app (`apps/desktop`)

The Electron app that packages Kotoba as a normal Linux app: install it,
open it, a splash screen brings the Docker stack up, close the window and
it goes back down — no terminal, no tray icon, nothing left running. It
pulls prebuilt `linux/amd64` images from GHCR rather than building
anything, versioned to its own `package.json`. See
`docs/architecture/decisions/0025-electron-desktop-app.md` and
`docs/desktop-app-plan.md` for the design, `apps/desktop/README.md` for
day-to-day developer notes.

- **This is the one thing in the repo meant to run on the laptop.**
  Everything above ("Where things run") is about server-side execution —
  tests, engines, the GPU. The desktop app itself is a thin Electron
  shell with no GPU or heavy Python dependency of its own; it just drives
  `docker compose` the way a person would. Run and develop it locally
  (`cd apps/desktop && npm start`); it talks to whatever Docker stack is
  configured (the repo's local images in dev mode, GHCR images in a
  packaged build).
- **Tests**: `cd apps/desktop && npm test` (`node --test`) — unit tests
  against `src/*` with `docker`/filesystem calls mocked through an
  injectable runner, no real Docker daemon needed. These are laptop-safe,
  unlike the rest of the suite.
- **Releases are still built on `arch-server`, not the laptop or CI**:
  `scripts/release-images.sh` publishes the GHCR images (the ROCm one is
  too large for GitHub Actions' free runners), and
  `scripts/release-app.sh` / `npm run dist` builds the
  AppImage/deb/pacman packages there too, since the laptop can't build or
  test the ROCm image and can't reach GitHub.

## Extraction pipeline (M1 + M2)

`apps/api/app/services/extraction.py` runs `textpipe.pipeline.run` in a
`ProcessPoolExecutor` (module-level pool, created in the app lifespan) so a
slow PDF doesn't block the event loop. `textpipe`'s `progress_cb` is a
plain sync callback invoked *inside the worker process*; it's bridged back
to the API's asyncio loop via a `multiprocessing.Manager().Queue()` plus a
drain thread (`loop.run_in_executor` + `call_soon_threadsafe`) — see that
file's docstring before changing the progress-reporting shape.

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
  `VIDEO_GID`/`RENDER_GID` (read by the overlay's `group_add`) and, if
  absent, `KOKORO_REPLICAS` (6 on GPU, 1 on CPU) into `.env`.
- `engine-base` (compose profile `build`) builds the shared
  `audiobook-engine-base` image; `just build-base` runs it, and `just up`
  (`scripts/up.sh`: `scripts/doctor.sh` preflight, base build, start
  `KOKORO_REPLICAS` Kokoro containers, wait for `/api/health`) builds it
  too -- compose itself has no "build this other image first" primitive.
- All ports are bound to `127.0.0.1` — no auth, single-user assumption per
  the plan.

## Tests

- `just contract [url]` — engine HTTP contract, works against any
  `engines/*` container.
- `just test` — runs `packages/textpipe` tests (once they exist) and
  `apps/api` tests.
- `just smoke` — end-to-end compose-up + health + synth check.
