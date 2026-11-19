#!/usr/bin/env bash
# Desktop app in dev mode where every save applies by itself: Vite HMR for
# apps/web, `uvicorn --reload` for the api and textpipe, and electronmon
# restarting the Electron main process (apps/desktop). The engine is not
# reloaded (that would drop its loaded model). See apps/desktop/README.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VITE_HOST=127.0.0.1
VITE_PORT=5173

for cmd in uv npm; do
  command -v "$cmd" >/dev/null || { echo "dev-app: $cmd isn't installed" >&2; exit 1; }
done

for dir in apps/web apps/desktop; do
  [ -d "$ROOT/$dir/node_modules" ] || (cd "$ROOT/$dir" && npm ci)
done

# Own process group (setsid) for Vite and for electronmon, so the trap can
# take down npm, vite, electron and anything they spawned in one go. That also
# means a terminal Ctrl-C no longer reaches them directly: the INT/TERM trap
# below is the one teardown path, whether the signal came from the terminal,
# an IDE stop button or `pkill -f dev-app.sh`.
setsid bash -c 'cd "$1" && exec npm run dev' _ "$ROOT/apps/web" &
VITE_PID=$!
APP_PID=
cleanup() {
  trap - EXIT INT TERM
  local pid
  # Vite gets a group TERM: nothing in its tree needs a graceful shutdown.
  kill -TERM -- "-$VITE_PID" 2>/dev/null || true
  # The app gets a pid-level TERM, NOT a group one. A group TERM also hits
  # Chromium's GPU helper, and Electron's main process then aborts ("GPU
  # process isn't usable. Goodbye.") in the middle of its graceful shutdown,
  # before the api/engine SIGKILL fallback and socket cleanup run. $APP_PID is
  # the npm process itself (setsid's wrapper exec's npm); npm forwards TERM to
  # electronmon, whose handler SIGINTs only the Electron main pid, which stops
  # the api + engine gracefully and quits.
  [ -n "$APP_PID" ] && { kill -TERM "$APP_PID" 2>/dev/null || true; }
  # Wait up to ~15 s for both groups to empty rather than KILLing.
  local _
  for _ in $(seq 1 150); do
    local alive=0
    for pid in "$VITE_PID" "$APP_PID"; do
      [ -n "$pid" ] && kill -0 -- "-$pid" 2>/dev/null && alive=1
    done
    [ "$alive" = 0 ] && return 0
    sleep 0.1
  done
  echo "dev-app: gave up waiting for the dev processes to stop" >&2
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "dev-app: waiting for Vite on $VITE_HOST:$VITE_PORT..."
for _ in $(seq 1 60); do
  if (exec 3<>"/dev/tcp/$VITE_HOST/$VITE_PORT") 2>/dev/null; then
    ready=1
    break
  fi
  kill -0 "$VITE_PID" 2>/dev/null || { echo "dev-app: Vite exited (port $VITE_PORT busy?)" >&2; exit 1; }
  sleep 0.5
done
[ "${ready:-}" = 1 ] || { echo "dev-app: Vite didn't come up within 30 s" >&2; exit 1; }

# electronmon in the background (wait is interruptible by the traps above; a
# foreground child would defer them until it exits). Its output still goes to
# this terminal. When it exits by itself (window closed) its status is ours
# and the EXIT trap stops Vite.
setsid bash -c 'cd "$1" && exec env KOTOBA_DEV=1 KOTOBA_DEV_VITE="$2" npm run dev' \
  _ "$ROOT/apps/desktop" "http://$VITE_HOST:$VITE_PORT" &
APP_PID=$!
rc=0
wait "$APP_PID" || rc=$?
exit "$rc"
