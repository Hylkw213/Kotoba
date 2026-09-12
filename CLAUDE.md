# CLAUDE.md

Repo conventions for `audiobook-generator` (local Speechify). See the
implementation plan for architecture/milestones; this file is the quick
reference for working in the codebase day to day.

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

## Repo map (M0 subset — see the plan for the full picture)

```
docker-compose.yml   compose.dev.yml   justfile
engines/
  base/               shared ROCm+python3.12 image every engine builds FROM
  common/             the one contract implementation (server/backend/schemas/audio/...)
  kokoro/             the only engine actually implemented in M0
  chatterbox/ qwen3tts/ tada/   Dockerfiles staged for M5/M6, not yet built
apps/api/             FastAPI app: /api/health, /api/engines (+ placeholder static UI)
tests/contract/       engine contract test, run against any engines/* container
scripts/              justfile recipe bodies (contract-test.sh, smoke.sh, download-models.sh)
```

`packages/textpipe/` and `samples/` are owned by a separate workstream
(M1) — don't assume they exist yet.

## Compose / GPU

- `x-rocm` anchor in `docker-compose.yml` carries every ROCm-specific
  setting (`/dev/kfd`, `/dev/dri`, `group_add`, `MIOPEN_FIND_MODE=FAST`,
  etc.) — mix it into any new GPU service with `<<: *x-rocm` rather than
  repeating those keys.
- `engine-base` (compose profile `build`) builds the shared
  `audiobook-engine-base` image; `just build-base` runs it, and `just up`
  depends on that recipe (compose itself has no "build this other image
  first" primitive).
- All ports are bound to `127.0.0.1` — no auth, single-user assumption per
  the plan.

## Tests

- `just contract [url]` — engine HTTP contract, works against any
  `engines/*` container.
- `just test` — runs `packages/textpipe` tests (once they exist) and
  `apps/api` tests.
- `just smoke` — end-to-end compose-up + health + synth check.
