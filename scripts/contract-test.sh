#!/usr/bin/env bash
# Run the engine HTTP contract test suite against a running engine.
#
# Usage: scripts/contract-test.sh [engine-url]
#   defaults to http://localhost:8101 (engine-kokoro)
#
# Deliberately dependency-light: uses `uv run` with inline deps so no
# project venv / pyproject install is needed to check any engine image.
set -euo pipefail

ENGINE_URL="${1:-http://localhost:8101}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

exec uv run --python 3.12 --with pytest --with httpx --with numpy \
    pytest "$REPO_ROOT/tests/contract" --engine-url "$ENGINE_URL" -v
