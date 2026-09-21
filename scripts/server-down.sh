#!/usr/bin/env bash
# Stop Kotoba on the server, first pulling the library folder back to this
# laptop so books/sidecars added or changed on the server side aren't left
# behind (see scripts/library-sync.sh). Counterpart of scripts/deploy.sh.
#
#   ./scripts/server-down.sh              # pull library, `just down` on the server
#   ./scripts/server-down.sh --poweroff   # ...then power the server off
#   ./scripts/server-down.sh --no-library # skip the library pull
#
# Overridable via env (see deploy.sh / library-sync.sh for the rest):
#   KOTOBA_SERVER       ssh host        (default you@build-host)
#   KOTOBA_SERVER_DIR   repo path there (default aldea/Kotoba)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SERVER="${KOTOBA_SERVER:-you@build-host}"
SERVER_DIR="${KOTOBA_SERVER_DIR:-aldea/Kotoba}"

POWEROFF=0
LIBRARY=1
for arg in "$@"; do
    case "$arg" in
        --) ;;  # `just server-down -- --poweroff` passes the bare -- through
        --poweroff) POWEROFF=1 ;;
        --no-library) LIBRARY=0 ;;
        -h|--help)
            sed -n '2,12p' "$0"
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

# NOPASSWD sudo exists on the server for `systemctl poweroff` only (see
# ~/aldea/tailscale/README.md); fall back to an interactive prompt if not.
echo "==> powering off $SERVER"
if ! ssh_server "sudo -n systemctl poweroff" 2>/dev/null; then
    ssh -t "$SERVER" "sudo systemctl poweroff"
fi
printf 'waiting for it to go down'
for _ in $(seq 1 12); do
    ssh -o BatchMode=yes -o ConnectTimeout=2 "$SERVER" true 2>/dev/null || { echo; echo "==> server is down. Wake + redeploy with: just deploy -- --wake"; exit 0; }
    printf '.'; sleep 3
done
echo; echo "still answering after 36s — check it manually" >&2
exit 1
