#!/usr/bin/env bash
# Builds the Linux desktop-app artifacts (AppImage, .deb, .pacman, and the
# .tar.gz the AUR package repackages) with electron-builder and prints
# where they landed. Attach them to the GitHub release v<version>, then run
# scripts/release-aur.sh. The Windows installer has its own script,
# scripts/build-windows-app.sh (ADR 0037).
#
# Meant to run on arch-server, not the laptop: electron-builder needs to
# fetch its own helper binaries (electron, 7za, the AppImage runtime, ...)
# from GitHub on first use, and the laptop's VPN blocks GitHub. Run this
# over `./scripts/remote.sh` or an interactive `server-session.sh`/ssh
# shell -- see CLAUDE.md "Where things run".
#
#   ./scripts/release-app.sh            # npm ci + npm run dist
#   ./scripts/release-app.sh --pack     # npm ci + npm run pack (unpacked
#                                        # dir only, faster, for smoke-testing)
#
# Before building it checks the runtime lock files are current
# (scripts/lock-desktop-runtime.sh --check) and publishable
# (scripts/check-publishable.sh), then assembles apps/desktop/resources/
# (scripts/assemble-desktop-resources.sh: Python source, web app, uv).
#
# Doesn't touch git, docker, or ssh -- it only builds apps/desktop.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DESKTOP_DIR="$REPO_ROOT/apps/desktop"

TARGET=dist
case "${1:-}" in
    -h|--help)
        sed -n '2,24p' "$0"
        exit 0
        ;;
    --pack) TARGET=pack ;;
    "") ;;
    *)
        echo "FAIL: unknown argument $1 (--pack, or nothing for the real dist build)" >&2
        exit 1
        ;;
esac

echo "==> checking the runtime lock files"
"$REPO_ROOT/scripts/lock-desktop-runtime.sh" --check
"$REPO_ROOT/scripts/check-publishable.sh"

echo "==> assembling apps/desktop/resources"
"$REPO_ROOT/scripts/assemble-desktop-resources.sh"

cd "$DESKTOP_DIR"

echo "==> npm ci (apps/desktop)"
npm ci

echo "==> npm run $TARGET"
npm run "$TARGET"

echo "==> artifacts:"
find dist -maxdepth 1 -type f \( -name '*.AppImage' -o -name '*.deb' -o -name '*.pacman' -o -name '*.tar.gz' \) -print 2>/dev/null \
    || echo "  (none matched -- check dist/linux-unpacked for a --pack build, or the electron-builder output above for errors)"
