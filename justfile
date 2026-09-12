# Local Speechify — task runner. `just --list` to see everything.

# Build the shared engines/base image. Every engine Dockerfile is `FROM
# audiobook-engine-base`, and compose has no native way to express "build
# this other image first" — so `up` depends on this recipe instead.
build-base:
    docker compose build engine-base

# Bring up the api + Kokoro engine (the only two verified in M0).
up: build-base
    docker compose up -d --build api engine-kokoro

down:
    docker compose down

# api with source mounted + uvicorn --reload; engine-kokoro unchanged.
dev: build-base
    docker compose up -d --build engine-kokoro
    docker compose -f docker-compose.yml -f compose.dev.yml up --build api

# Runs whichever of these test suites currently exist (packages/textpipe
# lands in M1; apps/api tests grow milestone by milestone).
test:
    #!/usr/bin/env bash
    set -euo pipefail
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
    ./scripts/contract-test.sh {{url}}

logs:
    docker compose logs -f
