#!/usr/bin/env bash
# Detects whether this host has a ROCm-capable AMD GPU — specifically,
# whether /dev/kfd (the kernel fusion driver node every engines/* container
# needs for GPU compute) exists — and updates the project's .env so every
# subsequent `docker compose ...` invocation (justfile, scripts/*.sh, and
# the manual commands in README.md) picks the right compose files without
# needing its own -f flags: compose auto-loads COMPOSE_FILE from .env.
#
# Run standalone to check/update .env, or let `just build-base` call it.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Informational output goes to stderr so `MODE=$(./scripts/detect-gpu.sh)`
# reliably captures just "gpu" or "cpu" on stdout.
if [ -e /dev/kfd ]; then
    MODE="gpu"
    COMPOSE_FILES="docker-compose.yml:compose.gpu.yml"
    echo "==> GPU detected (/dev/kfd present) — engines will use the ROCm overlay (compose.gpu.yml)." >&2
else
    MODE="cpu"
    COMPOSE_FILES="docker-compose.yml"
    echo "==> No /dev/kfd on this host — engines will run CPU-only (no GPU overlay). This will be slow; Kokoro is the only engine light enough to be worth trying on CPU." >&2
fi

if [ ! -f .env ]; then
    cp .env.example .env
fi

# Idempotent: drop any existing COMPOSE_FILE= line, then set the current one.
grep -v '^COMPOSE_FILE=' .env > .env.tmp || true
{
    cat .env.tmp
    echo "COMPOSE_FILE=${COMPOSE_FILES}"
} > .env
rm -f .env.tmp

echo "$MODE"
