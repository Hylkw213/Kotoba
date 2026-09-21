#!/usr/bin/env bash
# Deploy the current `main` to the Kotoba server (arch-server on the tailnet).
#
# The GitHub repo is private and the server has no GitHub key, so the
# server's clone is updated by pushing to it directly over SSH (its repo has
# `receive.denyCurrentBranch=updateInstead`, so the push also updates the
# checked-out worktree). Then `just up` runs there and we wait for the api
# to answer on the tailnet URL.
#
#   ./scripts/deploy.sh            # push main + `just up` on the server
#   ./scripts/deploy.sh --wake     # wake the server first (WoL via arch-homelab)
#   ./scripts/deploy.sh --no-up    # push only, don't restart the stack
#   ./scripts/deploy.sh --no-library  # skip the library folder push
#   ./scripts/deploy.sh --status   # just show what's running on the server
#
# Before `just up` the ebook library folder is pushed laptop -> server
# (scripts/library-sync.sh push) so the Library tab sees the latest books
# and KOReader sidecars. scripts/server-down.sh pulls it back the other way.
#
# Overridable via env:
#   KOTOBA_SERVER       ssh host        (default you@build-host)
#   KOTOBA_SERVER_DIR   repo path there (default aldea/Kotoba)
#   KOTOBA_SERVER_URL   tailnet URL     (default https://build-host.example.ts.net)
#   KOTOBA_WAKE_CMD     command for --wake
#                       (default ~/aldea/tailscale/scripts/server-wake.sh)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SERVER="${KOTOBA_SERVER:-you@build-host}"
SERVER_DIR="${KOTOBA_SERVER_DIR:-aldea/Kotoba}"
SERVER_URL="${KOTOBA_SERVER_URL:-https://build-host.example.ts.net}"
WAKE_CMD="${KOTOBA_WAKE_CMD:-$HOME/aldea/tailscale/scripts/server-wake.sh}"
BRANCH=main

WAKE=0
UP=1
LIBRARY=1
STATUS_ONLY=0
for arg in "$@"; do
    case "$arg" in
        --) ;;  # `just deploy -- --wake` passes the bare -- through
        --wake) WAKE=1 ;;
        --no-up) UP=0 ;;
        --no-library) LIBRARY=0 ;;
        --status) STATUS_ONLY=1 ;;
        -h|--help)
            sed -n '2,25p' "$0"
            exit 0
            ;;
        *)
            echo "unknown arg: $arg (--help for usage)" >&2
            exit 1
            ;;
    esac
done

ssh_server() { ssh -o BatchMode=yes -o ConnectTimeout=5 "$SERVER" "$@"; }

if [ "$WAKE" -eq 1 ]; then
    echo "==> waking server ($WAKE_CMD)"
    if [ ! -x "$WAKE_CMD" ]; then
        echo "FAIL: wake command not found/executable: $WAKE_CMD (set KOTOBA_WAKE_CMD)" >&2
        exit 1
    fi
    "$WAKE_CMD"
fi

echo "==> checking ssh to $SERVER"
if ! ssh_server true; then
    echo "FAIL: cannot reach $SERVER over ssh. Is it powered on? Try \`$0 --wake\`." >&2
    exit 1
fi

if [ "$STATUS_ONLY" -eq 1 ]; then
    ssh_server "cd $SERVER_DIR && git log --oneline -1 && docker compose ps && tailscale serve status"
    exit 0
fi

# Refuse to deploy a dirty or non-main checkout by accident: what gets
# pushed is the committed `main`, so uncommitted edits would silently not
# make it to the server.
if [ "$(git branch --show-current)" != "$BRANCH" ]; then
    echo "FAIL: on branch '$(git branch --show-current)', deploy pushes '$BRANCH' — switch first" >&2
    exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "WARN: uncommitted changes below are NOT deployed (only committed $BRANCH is pushed):" >&2
    git status --short --untracked-files=no >&2
fi

echo "==> pushing $BRANCH to $SERVER:$SERVER_DIR"
# updateInstead refuses when the server's worktree is dirty; surface that
# clearly instead of a bare git error.
if ! git push "$SERVER:$SERVER_DIR" "$BRANCH"; then
    echo "FAIL: push rejected. If the server worktree is dirty, inspect with:" >&2
    echo "      ssh $SERVER 'cd $SERVER_DIR && git status'" >&2
    exit 1
fi
ssh_server "cd $SERVER_DIR && git log --oneline -1"

if [ "$UP" -eq 0 ]; then
    echo "==> --no-up: pushed only, stack not restarted"
    exit 0
fi

if [ "$LIBRARY" -eq 1 ]; then
    ./scripts/library-sync.sh push
fi

echo "==> running 'just up' on the server (first run builds the ~21 GB base image; be patient)"
ssh_server "cd $SERVER_DIR && just up"

echo "==> waiting for api /api/health on the server"
API_OK=0
for _ in $(seq 1 60); do
    if ssh_server "curl -sf http://127.0.0.1:8000/api/health >/dev/null"; then
        API_OK=1
        break
    fi
    sleep 3
done
if [ "$API_OK" -ne 1 ]; then
    echo "FAIL: api not healthy on the server (ssh $SERVER 'cd $SERVER_DIR && docker compose logs api')" >&2
    exit 1
fi

# Tailscale Serve (tailnet-only; Funnel deliberately off) is persistent
# server-side, so we only verify it's still there and warn if not.
if ! ssh_server "tailscale serve status 2>/dev/null | grep -q 127.0.0.1:8000"; then
    echo "WARN: Tailscale Serve for :8000 not found on the server. Re-enable with:" >&2
    echo "      ssh $SERVER 'tailscale serve --bg --https=443 http://127.0.0.1:8000'" >&2
fi

echo "==> checking $SERVER_URL from this machine"
if curl -sf --max-time 10 "$SERVER_URL/api/health" >/dev/null; then
    echo "==> deployed: $SERVER_URL"
else
    echo "WARN: api healthy on the server but $SERVER_URL/api/health did not answer from here" >&2
    echo "      (tailscale up on this machine? \`tailscale status\`)" >&2
fi
echo "==> status: $0 --status"
echo "==> logs:   ssh $SERVER 'cd $SERVER_DIR && docker compose logs -f'"
