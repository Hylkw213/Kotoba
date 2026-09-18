#!/usr/bin/env bash
# Run the browser E2E suite (tests/e2e) against a running stack.
#
# Usage: scripts/e2e.sh [pytest args...]
#   BASE_URL          stack to test against (default http://localhost:8000)
#   E2E_ENGINES       set to 1 to also run the slow Chatterbox/Qwen3-TTS and
#                     voice-upload tests (skipped by default)
#   E2E_TIMEOUT_SCALE multiplier for all timeouts (default 1; set to 8 on
#                     CPU-only hosts, ~2.5x realtime synthesis)
#
# Deliberately dependency-light: uses `uv run` with inline deps (pytest,
# playwright) so no project venv is needed, matching
# scripts/contract-test.sh. Chromium itself is a one-time
# `playwright install chromium` away -- the suite skips cleanly with that
# hint if it isn't installed yet.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

exec uv run --python 3.12 --with pytest --with playwright \
    pytest "$REPO_ROOT/tests/e2e" -v "$@"
