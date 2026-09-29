#!/usr/bin/env bash
# Pre-pull model weights for every buildable engine into ./models/hf, so
# `HF_HUB_OFFLINE=1` can be set afterwards (see plan's "Risks -> Model
# downloads"). Skips engines whose image hasn't been built yet.
#
# M0-M4: only engine-kokoro is buildable/runnable, so this only prefetched
# Kokoro's ~0.3 GB. M6 added engine-qwen3tts (CustomVoice checkpoint +
# the forced-aligner's wav2vec2-base-960h).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
mkdir -p models/hf

ENGINES=(engine-kokoro engine-qwen3tts)

for svc in "${ENGINES[@]}"; do
    module=""
    case "$svc" in
        # ENGINE_MODULE follows the package-shadowing fix (PROGRESS.md bug
        # #1): each Dockerfile COPYs engines/<name> to /app/engine_<name>,
        # so the importable module is `engine_<name>.engine`, not
        # `<name>.engine` (which would shadow/collide with the pip package
        # of the same name, e.g. `kokoro`).
        engine-kokoro) module="engine_kokoro.engine" ;;
        engine-qwen3tts) module="engine_qwen3tts.engine" ;;
    esac
    echo "==> prefetching weights for $svc ($module)"
    docker compose run --rm -e ENGINE_MODULE="$module" "$svc" \
        python -m common.prefetch
done

echo "==> done. Consider setting HF_HUB_OFFLINE=1 in .env now."
