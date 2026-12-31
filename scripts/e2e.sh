#!/usr/bin/env bash
# The browser tests (tests/e2e): the web app in a headless Chromium, on an api
# with an empty library and a fake voice that they start themselves.
#
#   scripts/e2e.sh [pytest args...]
#
#   BASE_URL           test a stack that already runs there instead, with its
#                      own voice (like http://localhost:8000 after `just up`)
#   E2E_TIMEOUT_SCALE  multiplies every wait (8 for a real voice on a CPU)
#
# Chromium, once: uv run --python 3.12 --with playwright==1.66.1 playwright install chromium
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

if [ -z "${BASE_URL:-}" ]; then
    (cd apps/web && { [ -d node_modules ] || npm ci --silent; } && npx vite build --logLevel error)
    (cd apps/api && uv sync --quiet --python 3.12)
fi
exec uv run --no-project --python 3.12 --with pytest --with playwright==1.66.1 pytest tests/e2e "$@"
