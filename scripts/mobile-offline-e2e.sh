#!/usr/bin/env bash
# The phone app as an offline player, end to end: runs
# apps/mobile/integration_test/offline_test.dart on the Linux Flutter build,
# with no computer in reach and two books saved on the "phone". The app gets
# a throwaway data folder (XDG_DATA_HOME), so the dev build's own downloads
# and pairing (~/.local/share/app.kotoba.kotoba_companion) are not touched.
# Needs ffmpeg (makes the audio). Extra args go to `flutter test`.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)

if ! command -v flutter >/dev/null; then
  for d in "${FLUTTER_ROOT:-}" "$HOME/aldea/.scratch/phone-e2e/flutter"; do
    [ -n "$d" ] && [ -x "$d/bin/flutter" ] && export PATH="$d/bin:$PATH" && break
  done
fi
command -v flutter >/dev/null || { echo "flutter not found (set FLUTTER_ROOT)" >&2; exit 1; }
command -v ffmpeg >/dev/null || { echo "ffmpeg not found" >&2; exit 1; }

DATA=$(mktemp -d -t kotoba-offline-e2e.XXXXXX)
trap 'rm -rf "$DATA"' EXIT INT TERM

cd "$ROOT/apps/mobile"
XDG_DATA_HOME="$DATA" flutter test integration_test/offline_test.dart -d linux "$@"
