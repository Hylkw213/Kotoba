#!/usr/bin/env bash
# Pre-pull model weights for every buildable engine into ./models/hf, so
# `HF_HUB_OFFLINE=1` can be set afterwards (see plan's "Risks -> Model
# downloads"). Skips engines whose image hasn't been built yet.
#
# M0-M4: only engine-kokoro is buildable/runnable, so this only prefetched
# Kokoro's ~0.3 GB. M5 added engine-chatterbox (Turbo checkpoint + the
# forced-aligner's wav2vec2-base-960h, see engines/chatterbox/engine.py's
# `prefetch()`). M6 adds engine-qwen3tts (CustomVoice checkpoint) and
# engine-tada (behind the `experimental` compose profile — TADA is
# smoke-test-only per the plan, so its prefetch runs separately with
# `--profile experimental` and a failure there doesn't abort the script).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
mkdir -p models/hf models/voices

ENGINES=(engine-kokoro engine-chatterbox engine-qwen3tts)

for svc in "${ENGINES[@]}"; do
    module=""
    case "$svc" in
        # ENGINE_MODULE follows the package-shadowing fix (PROGRESS.md bug
        # #1): each Dockerfile COPYs engines/<name> to /app/engine_<name>,
        # so the importable module is `engine_<name>.engine`, not
        # `<name>.engine` (which would shadow/collide with the pip package
        # of the same name, e.g. `kokoro`, `chatterbox`).
        engine-kokoro) module="engine_kokoro.engine" ;;
        engine-chatterbox) module="engine_chatterbox.engine" ;;
        engine-qwen3tts) module="engine_qwen3tts.engine" ;;
    esac
    echo "==> prefetching weights for $svc ($module)"
    docker compose run --rm -e ENGINE_MODULE="$module" "$svc" \
        python -m common.prefetch
done

# TADA is behind the `experimental` compose profile and is unverified on
# AMD/ROCm (plan: "smoke test only") — prefetch it too if its image has
# been built, but don't let a failure here abort prefetching every other
# (verified) engine above.
if docker image inspect audiobook-engine-tada >/dev/null 2>&1; then
    echo "==> prefetching weights for engine-tada (engine_tada.engine) [experimental]"
    if ! docker compose --profile experimental run --rm -e ENGINE_MODULE="engine_tada.engine" \
        engine-tada python -m common.prefetch; then
        echo "==> WARNING: engine-tada prefetch failed (see PROGRESS.md M6 section) — continuing"
    fi
else
    echo "==> skipping engine-tada prefetch (audiobook-engine-tada image not built; run 'docker compose --profile experimental build engine-tada' first)"
fi

echo "==> done. Consider setting HF_HUB_OFFLINE=1 in .env now."
