# Local Speechify — task runner. `just --list` to see everything.

# Build the shared engines/base image. Every engine Dockerfile is `FROM
# audiobook-engine-base`, and compose has no native way to express "build
# this other image first" — so `up` depends on this recipe instead.
#
# Also runs scripts/detect-gpu.sh first, which writes the right
# COMPOSE_FILE into .env (base compose file only on a CPU-only host like a
# laptop with just integrated graphics; base + compose.gpu.yml on a ROCm
# host) so every `docker compose` call below — and any bare one a script
# or README command makes — picks up the right engine device config
# automatically.
build-base:
    ./scripts/detect-gpu.sh
    docker compose build engine-base

# Check this host has what Kotoba needs (docker, compose, GPU, disk, ports).
doctor:
    ./scripts/doctor.sh

# Bring up the api + Kokoro from source, then wait until
# http://localhost:8000 answers. Runs `doctor` and the base-image build
# first. The developer route; users run the desktop app. See scripts/up.sh.
up:
    ./scripts/up.sh

down:
    docker compose down

# api with source mounted + uvicorn --reload; engine-kokoro unchanged.
dev: build-base
    docker compose up -d --build engine-kokoro
    docker compose -f docker-compose.yml -f compose.dev.yml up --build api

# Runs whichever of these test suites currently exist (packages/textpipe
# lands in M1; apps/api tests grow milestone by milestone).
#
# On the laptop this hands itself to `just remote test` (the laptop is an
# editor only -- no GPU, no ffmpeg, 10+ min suite); the body below only
# runs on arch-server. `KOTOBA_FORCE_LOCAL=1 just test` overrides. Same
# for `contract` and `e2e`; see scripts/on-server.sh.
test:
    #!/usr/bin/env bash
    set -euo pipefail
    ./scripts/on-server.sh || exec ./scripts/remote.sh test
    if [ -d packages/textpipe ]; then
        (cd packages/textpipe && uv run --python 3.12 pytest)
    else
        echo "skip: packages/textpipe not present yet"
    fi
    if [ -d apps/api/tests ]; then
        (cd apps/api && uv run pytest tests)
    fi
    if [ -f apps/web/package.json ]; then
        (cd apps/web && npm run test)
    fi

# Pre-pull model weights into ./models/hf.
models:
    ./scripts/download-models.sh

# End-to-end smoke test (compose up, health checks, one synth).
smoke:
    ./scripts/smoke.sh

# Engine HTTP contract test. `just contract` defaults to Kokoro on 8101;
# `just contract http://localhost:8102` for another engine.
contract url="http://localhost:8101":
    #!/usr/bin/env bash
    set -euo pipefail
    ./scripts/on-server.sh || exec ./scripts/remote.sh contract {{url}}
    exec ./scripts/contract-test.sh {{url}}

# Browser E2E suite (tests/e2e) against a running stack (BASE_URL, default
# http://localhost:8000). Skips cleanly if the api isn't up or chromium
# isn't installed. `E2E_ENGINES=1 just e2e` also runs the slow
# Chatterbox/Qwen3-TTS + voice-upload tests.
e2e *ARGS:
    #!/usr/bin/env bash
    set -euo pipefail
    ./scripts/on-server.sh || exec ./scripts/remote.sh e2e {{ARGS}}
    exec ./scripts/e2e.sh {{ARGS}}

logs:
    docker compose logs -f

# Reclaim disk space: orphaned doc dirs, stale audio (old speed variants /
# voices no longer in use), stale sidecars, old exports. Dry-run by
# default — pass `--yes` to actually delete. `just prune -- --export-days 7`
# for a shorter export retention.
prune *ARGS:
    ./scripts/prune.sh {{ARGS}}

# The C4 architecture model in docs/architecture/, rendered by Structurizr
# (the consolidated image, not the retired `structurizr/lite`): diagrams,
# the prose sections and the decision records, all from
# workspace.dsl. It writes its own workspace.json/.structurizr/ next to the
# DSL (both gitignored) and REFUSES TO START if it can't -- hence `--user`,
# which also keeps those files yours rather than root's. Port 8080 doesn't
# collide with the app on 8000, and this needs no GPU and starts no engine
# -- so unlike `up`/`dev`/`smoke`, this one belongs on the laptop.
# Serve the architecture docs on http://localhost:8080 (Ctrl-C to stop).
diagrams:
    docker run --rm -p 8080:8080 --user "$(id -u):$(id -g)" \
        -v {{justfile_directory()}}/docs/architecture:/usr/local/structurizr \
        structurizr/structurizr local

# The equivalent of `just contract` for the docs: a bad identifier or a
# view referencing something that moved fails here, instead of silently
# rendering an empty diagram.
# Parse-check docs/architecture/workspace.dsl after editing the model.
diagrams-check:
    docker run --rm --user "$(id -u):$(id -g)" \
        -v {{justfile_directory()}}/docs/architecture:/usr/local/structurizr \
        structurizr/structurizr validate -w /usr/local/structurizr/workspace.dsl

# Run any recipe on arch-server against a snapshot of this working tree
# (uncommitted edits included) in the separate ~/aldea/Kotoba-dev checkout
# there -- `just remote test`, `just remote contract`, `just remote e2e`.
# For a full suite on real hardware; see scripts/remote.sh and CLAUDE.md.
remote *ARGS:
    ./scripts/remote.sh {{ARGS}}

# Interactive shell in the server's dev checkout (after syncing to it).
remote-shell:
    ./scripts/remote.sh --shell

# Build (and push) the desktop app's GHCR images: kotoba-api, kotoba-kokoro
# (-cpu/-rocm). Run on arch-server (the rocm image is ~21 GB). `just
# release-images -- --no-push` to build/tag only; see
# scripts/release-images.sh for --version/--only/--no-latest.
release-images *ARGS:
    ./scripts/release-images.sh {{ARGS}}
