#!/usr/bin/env bash
# Runs the phone app as a Linux Flutter app (`flutter run -d linux`), always
# paired with the Kotoba that is running on this machine (`just dev-app` or
# the installed app).
#
# The pairing side is `apps/desktop/scripts/phone-dev-server.js` against the
# running api's unix socket: it dials the app on 127.0.0.1 like the desktop
# dials a phone, keeps one identity in $DATA (so the pairing survives
# restarts), and its fresh pairing link goes to the app as
# --dart-define=KOTOBA_PAIR_URI, which pairs on startup when needed
# (lib/main.dart `_devAutoPair`). Extra args go to `flutter run`.
#
# The window is a phone screen, 412x915 logical pixels (a common Android
# size, e.g. Pixel 7/8), fixed so it floats instead of tiling; set
# KOTOBA_PHONE_SIZE=WxH for another phone, or KOTOBA_PHONE_SIZE= for a
# normal resizable window.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SOCK=${KOTOBA_API_SOCKET:-${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/kotoba/api.sock}
DATA=${KOTOBA_PHONE_DEV_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/kotoba/phone-linux-dev}

if ! command -v flutter >/dev/null; then
  for d in "${FLUTTER_ROOT:-}" "$HOME/aldea/.scratch/phone-e2e/flutter"; do
    [ -n "$d" ] && [ -x "$d/bin/flutter" ] && export PATH="$d/bin:$PATH" && break
  done
fi
command -v flutter >/dev/null || { echo "flutter not found (set FLUTTER_ROOT)" >&2; exit 1; }

[ -S "$SOCK" ] || { echo "No Kotoba api at $SOCK: start Kotoba (just dev-app) first." >&2; exit 1; }
# The api's launch token, from the process listening on that socket.
TOKEN=
for pid in $(pgrep -f "uvicorn app.main:app --uds $SOCK" || true); do
  TOKEN=$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | sed -n 's/^KOTOBA_API_TOKEN=//p' | head -1)
  [ -n "$TOKEN" ] && break
done

mkdir -p "$DATA"
OUT=$(mktemp)
node "$ROOT/apps/desktop/scripts/phone-dev-server.js" --api-socket "$SOCK" \
  ${TOKEN:+--api-token "$TOKEN"} --data-dir "$DATA" --extra-hosts 127.0.0.1 > "$OUT" 2> "$DATA/phone-dev-server.log" &
PDS=$!
trap 'kill $PDS 2>/dev/null; rm -f "$OUT"' EXIT INT TERM
for _ in $(seq 100); do
  [ -s "$OUT" ] && break
  kill -0 $PDS 2>/dev/null || { cat "$DATA/phone-dev-server.log" >&2; exit 1; }
  sleep 0.1
done
URI=$(sed -n 's/.*"uri":"\([^"]*\)".*/\1/p' "$OUT" | head -1)
[ -n "$URI" ] || { echo "phone-dev-server gave no pairing link" >&2; exit 1; }

export KOTOBA_PHONE_SIZE=${KOTOBA_PHONE_SIZE-412x915}
[ -n "$KOTOBA_PHONE_SIZE" ] || unset KOTOBA_PHONE_SIZE
cd "$ROOT/apps/mobile"
flutter run -d linux --dart-define=KOTOBA_PAIR_URI="$URI" "$@"
