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

# set_env KEY VALUE: idempotently replace (or append) KEY=VALUE in .env.
set_env() {
    grep -v "^$1=" .env > .env.tmp || true
    { cat .env.tmp; echo "$1=$2"; } > .env
    rm -f .env.tmp
}

set_env COMPOSE_FILE "$COMPOSE_FILES"

if [ "$MODE" = "gpu" ]; then
    # compose.gpu.yml's group_add needs this host's numeric GIDs for the
    # groups that own /dev/dri (video) and /dev/kfd (render) -- they differ
    # between distros, so detect them rather than hardcode. Prefer the
    # named groups; fall back to whatever group owns the device node.
    gid_of() {  # gid_of GROUP DEVICE-GLOB
        local gid dev
        gid=$(getent group "$1" | cut -d: -f3)
        if [ -z "$gid" ]; then
            for dev in $2; do
                [ -e "$dev" ] && gid=$(stat -c %g "$dev") && break
            done
        fi
        echo "${gid:-0}"
    }
    VIDEO_GID=$(gid_of video '/dev/dri/card*')
    RENDER_GID=$(gid_of render '/dev/kfd')
    set_env VIDEO_GID "$VIDEO_GID"
    set_env RENDER_GID "$RENDER_GID"
    echo "==> GPU device groups: video=$VIDEO_GID render=$RENDER_GID (written to .env)." >&2
fi

# How many Kokoro containers `just up` starts (engine-kokoro plus
# engine-kokoro-2..N, see docker-compose.yml). Only written when absent, so
# a hand-edited value survives: 6 on a GPU host (the M12 replica pool), 1
# on CPU, where every extra replica is another full model in RAM.
if ! grep -q '^KOKORO_REPLICAS=' .env; then
    if [ "$MODE" = "gpu" ]; then set_env KOKORO_REPLICAS 6; else set_env KOKORO_REPLICAS 1; fi
fi

echo "$MODE"
