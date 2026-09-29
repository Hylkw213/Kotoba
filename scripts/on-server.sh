#!/usr/bin/env bash
# Exit 0 if this shell should run the project itself: it is the Kotoba
# server (arch-server), or it's a machine that has no such server at all.
# Exit 1 on the maintainer's laptop.
#
# The laptop is an editor only (see CLAUDE.md "Where things run"), so the
# justfile's execution recipes (test / contract / e2e) call this and, when
# it says "not the server", hand themselves over to scripts/remote.sh
# instead of running here:
#
#     ./scripts/on-server.sh || exec ./scripts/remote.sh test
#
# That split only exists where the server's hostname resolves (it's on the
# maintainer's tailnet). On anyone else's clone it doesn't, and everything
# runs locally.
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
SERVER_HOSTNAME="${KOTOBA_SERVER_HOSTNAME:-arch-server}"
[ "$(uname -n)" = "$SERVER_HOSTNAME" ] && exit 0
getent hosts "$SERVER_HOSTNAME" >/dev/null 2>&1 && exit 1
exit 0
