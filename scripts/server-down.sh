#!/usr/bin/env bash
# Stop Kotoba on the server, first pulling the library folder back to this
# laptop so books/sidecars added or changed on the server side aren't left
# behind (see scripts/library-sync.sh). Counterpart of scripts/deploy.sh.
#
#   ./scripts/server-down.sh              # pull library, `just down` on the server
#   ./scripts/server-down.sh --poweroff   # ...then suspend the server (see below)
#   ./scripts/server-down.sh --no-library # skip the library pull
#
# --poweroff is a misnomer kept for backward compatibility (`just server-down
# -- --poweroff` muscle memory) -- as of 2026-09-25 arch-server is
# deliberately set up to SUSPEND (systemctl suspend, S3) rather than power
# off on every path, including a literal `poweroff` typed on the box itself
# (see ~/aldea/tailscale/README.md's "Sleeping arch-server instead of
# shutting it down" / "Making poweroff itself suspend instead" sections for
# the full story -- short version: a real power-off, after sitting off for
# many hours, sometimes didn't come back with Wake-on-LAN; suspend keeps
# standby power to the NIC the whole time, wakes in ~20-60s, and still cuts
# draw to a few watts). This script no longer runs `systemctl poweroff`
# itself -- it hands off to the tailscale repo's own `server-sleep.sh`,
# which already solved a real race between the ssh connection and the
# suspend freeze (see that repo's README) rather than re-solving it here.
#
# Overridable via env (see deploy.sh / library-sync.sh for the rest):
#   KOTOBA_SERVER       ssh host        (default you@build-host)
#   KOTOBA_SERVER_DIR   repo path there (default aldea/Kotoba)
#   KOTOBA_SLEEP_CMD     command for --poweroff
#                       (default ~/aldea/tailscale/scripts/server-sleep.sh)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SERVER="${KOTOBA_SERVER:-you@build-host}"
SERVER_DIR="${KOTOBA_SERVER_DIR:-aldea/Kotoba}"
SLEEP_CMD="${KOTOBA_SLEEP_CMD:-$HOME/aldea/tailscale/scripts/server-sleep.sh}"

POWEROFF=0
LIBRARY=1
for arg in "$@"; do
    case "$arg" in
        --) ;;  # `just server-down -- --poweroff` passes the bare -- through
        --poweroff) POWEROFF=1 ;;
        --no-library) LIBRARY=0 ;;
        -h|--help)
            sed -n '2,28p' "$0"
            exit 0
            ;;
        *)
            echo "unknown arg: $arg (--help for usage)" >&2
            exit 1
            ;;
    esac
done

ssh_server() { ssh -o BatchMode=yes -o ConnectTimeout=5 "$SERVER" "$@"; }

echo "==> checking ssh to $SERVER"
if ! ssh_server true; then
    echo "$SERVER not reachable — already off?" >&2
    exit 1
fi

if [ "$LIBRARY" -eq 1 ]; then
    ./scripts/library-sync.sh pull
fi

echo "==> stopping the stack on the server"
ssh_server "cd $SERVER_DIR && just down"

if [ "$POWEROFF" -eq 0 ]; then
    echo "==> stack stopped; server still on. Restart with: just deploy"
    exit 0
fi

if [ ! -x "$SLEEP_CMD" ]; then
    echo "FAIL: sleep command not found/executable: $SLEEP_CMD (set KOTOBA_SLEEP_CMD)" >&2
    exit 1
fi
echo "==> suspending $SERVER ($SLEEP_CMD) -- redeploy wakes it: just deploy -- --wake"
"$SLEEP_CMD"
