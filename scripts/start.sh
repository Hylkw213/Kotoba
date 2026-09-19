#!/usr/bin/env bash
# Startup script: brings up the api + Kokoro engine (the verified M0 pair).
# Equivalent to `just up` but standalone (no `just` required).
#
#   ./scripts/start.sh                # build base image + up api & engine-kokoro
#   ./scripts/start.sh --no-build     # skip the engine-base build, just up
#   ./scripts/start.sh --all-engines  # also bring up chatterbox + qwen3tts
#   ./scripts/start.sh --tada         # also bring up engine-tada (experimental)
#   ./scripts/start.sh --no-wait      # don't block on health checks
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

NO_BUILD=0
NO_WAIT=0
ENGINES=(engine-kokoro)

for arg in "$@"; do
    case "$arg" in
        --no-build) NO_BUILD=1 ;;
        --no-wait) NO_WAIT=1 ;;
        --all-engines)
            ENGINES+=(engine-chatterbox engine-qwen3tts)
            ;;
        --tada)
            ENGINES+=(engine-tada)
            ;;
        -h|--help)
            sed -n '2,9p' "$0"
            exit 0
            ;;
        *)
            echo "unknown arg: $arg (--help for usage)" >&2
            exit 1
            ;;
    esac
done

if [ "$NO_BUILD" -eq 0 ]; then
    echo "==> detecting GPU and building shared engine-base image"
    ./scripts/detect-gpu.sh
    docker compose build engine-base
else
    echo "==> detecting GPU (sets COMPOSE_FILE in .env)"
    ./scripts/detect-gpu.sh
fi

# Engines come up first and are confirmed healthy before the api starts:
# the api's startup lifespan reaches out to its engines to warm the default
# one, and a rebootstrapping engine (e.g. mid-rebuild) is momentarily
# unresolvable by name — the api then bails on startup. Sequencing avoids that.
ENGINES_HEALTHY=()
for eng in "${ENGINES[@]}"; do
    echo "==> bringing up $eng"
    docker compose up -d --build "$eng"
    case "$eng" in
        engine-kokoro) URL=http://localhost:8101 ;;
        engine-chatterbox) URL=http://localhost:8102 ;;
        engine-qwen3tts) URL=http://localhost:8103 ;;
        engine-tada) URL=http://localhost:8104 ;;
    esac
    echo "==> waiting for $eng /health on $URL"
    for _ in $(seq 1 60); do
        if curl -sf "$URL/health" >/dev/null; then
            ENGINES_HEALTHY+=("$URL")
            break
        fi
        sleep 2
    done
    if ! curl -sf "$URL/health" >/dev/null; then
        echo "FAIL: $eng did not become healthy on $URL (see \`docker compose logs $eng\`)" >&2
        exit 1
    fi
done

echo "==> bringing up api"
docker compose up -d api

if [ "$NO_WAIT" -eq 1 ]; then
    echo "==> api:    http://localhost:8000"
    echo "==> log:    docker compose logs -f"
    exit 0
fi

echo "==> waiting for api /api/health"
API_OK=0
for _ in $(seq 1 30); do
    if curl -sf http://localhost:8000/api/health >/dev/null; then
        API_OK=1
        break
    fi
    sleep 2
done
if [ "$API_OK" -ne 1 ]; then
    echo "FAIL: api did not become healthy on :8000 (see \`docker compose logs api\`)" >&2
    exit 1
fi

echo "==> api:    http://localhost:8000"
echo "==> eng:    ${ENGINES_HEALTHY[*]}"
echo "==> up:     docker compose ps"
echo "==> log:    docker compose logs -f"