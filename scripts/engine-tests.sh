#!/usr/bin/env bash
# The engines' own unit tests (engines/*/tests), on the package versions the
# desktop app ships for the CPU. No model is loaded; the two tests that need
# torch skip, since it isn't in that list.
#
#   scripts/engine-tests.sh [pytest args...]
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
exec uv run --no-project --python 3.12 \
    --with-requirements apps/desktop/runtime/requirements-cpu.txt --with pytest \
    pytest engines "$@"
