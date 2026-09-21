#!/usr/bin/env bash
# Exit 0 if this shell is on the Kotoba server (arch-server), 1 otherwise.
#
# The laptop is an editor only (see CLAUDE.md "Where things run"), so the
# justfile's execution recipes (test / contract / e2e) call this and, when
# it says "not the server", hand themselves over to scripts/remote.sh
# instead of running here:
#
#     ./scripts/on-server.sh || exec ./scripts/remote.sh test
#
# Escape hatch for a deliberate local run (one quick test file, no ssh):
#
#     KOTOBA_FORCE_LOCAL=1 just test
#
# Overridable via env:
#   KOTOBA_SERVER_HOSTNAME   what `uname -n` says on the server (default arch-server)
set -euo pipefail

if [ -n "${KOTOBA_FORCE_LOCAL:-}" ]; then
    exit 0
fi
[ "$(uname -n)" = "${KOTOBA_SERVER_HOSTNAME:-arch-server}" ]
