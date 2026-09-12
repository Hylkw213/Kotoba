#!/usr/bin/env bash
# Pre-pull model weights for every buildable engine into ./models/hf, so
# `HF_HUB_OFFLINE=1` can be set afterwards (see plan's "Risks -> Model
# downloads"). Skips engines whose image hasn't been built yet.
#
# M0: only engine-kokoro is buildable/runnable, so this only prefetches
# Kokoro's ~0.3 GB. Extend the ENGINES list below as M5/M6 land.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
mkdir -p models/hf models/voices

ENGINES=(engine-kokoro)
# ENGINES+=(engine-chatterbox engine-qwen3tts)   # once M5/M6 land
# ENGINES+=(engine-tada)                          # profile: experimental

for svc in "${ENGINES[@]}"; do
    module=""
    case "$svc" in
        engine-kokoro) module="kokoro.engine" ;;
        engine-chatterbox) module="chatterbox.engine" ;;
        engine-qwen3tts) module="qwen3tts.engine" ;;
        engine-tada) module="tada.engine" ;;
    esac
    echo "==> prefetching weights for $svc ($module)"
    docker compose run --rm -e ENGINE_MODULE="$module" "$svc" \
        python -m common.prefetch
done

echo "==> done. Consider setting HF_HUB_OFFLINE=1 in .env now."
