#!/usr/bin/env bash
# Build Kotoba from this checkout and install it as a desktop app (Arch):
# afterwards it's "Kotoba" in the app launcher, like any other app.
#
#     ./scripts/install-app.sh                  # build the package, install it
#     ./scripts/install-app.sh --no-install     # build only, print the package path
#
# Re-run it after changing code. To update to the latest *committed*
# version instead (clean build, closes and reopens the app):
# scripts/update-app.sh.
#
# Steps:
#   1. Resources: scripts/assemble-desktop-resources.sh (Python source,
#      web app, uv) -- the app builds its Python runtime itself on first
#      launch (ADR 0028).
#   2. Package: electron-builder's pacman target in apps/desktop.
#   3. Install: `yay -U`, the only step that needs sudo.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

INSTALL=1
while [ $# -gt 0 ]; do
    case "$1" in
        --no-install) INSTALL=0 ;;
        -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

command -v npm >/dev/null || die "npm isn't installed (yay -S npm), it's needed to build the app"
if [ "$INSTALL" = 1 ]; then
    command -v yay >/dev/null || die "yay isn't installed; use --no-install and install the package yourself"
fi

VERSION=$(python3 -c 'import json; print(json.load(open("apps/desktop/package.json"))["version"])')
PACKAGE="apps/desktop/dist/Kotoba-${VERSION}-x86_64.pacman"

# The installed app would be running from the files we're about to replace.
if pgrep -f '/kotoba/runtime/venv-' >/dev/null; then
    die "Kotoba is running; close it first"
fi

say "Assembling the app's resources"
./scripts/assemble-desktop-resources.sh

say "Building the app package"
(
    cd apps/desktop
    # Also when node_modules is there: update-app.sh keeps it between versions,
    # and the app would be packaged with the Electron of the first one.
    npm ci
    rm -rf dist
    npx electron-builder --linux pacman
)
[ -f "$PACKAGE" ] || die "expected $PACKAGE, but the build didn't produce it"

if [ "$INSTALL" = 0 ]; then
    say "Built $PACKAGE"
    exit 0
fi

say "Installing (asks for your sudo password)"
# Before 0.2.0 this package was called "kotoba", the name of an unrelated
# AUR package; it's kotoba-audiobooks now (ADR 0027). Remove the old one,
# but only if it's ours (its URL points at this repo).
if yay -Qi kotoba 2>/dev/null | grep -q 'Hylkw213/Kotoba'; then
    say "Removing the old 'kotoba' package (renamed to kotoba-audiobooks)"
    yay -R --noconfirm kotoba
fi
yay -U --noconfirm "$PACKAGE"
# What's installed is now this working tree, not the commit
# scripts/update-app.sh last installed.
rm -f "${XDG_CACHE_HOME:-$HOME/.cache}/kotoba-build/installed"

cat <<EOF

  Kotoba $VERSION is installed. Open it from your app launcher.
  Closing its window stops everything; your data is in ~/.local/share/kotoba.
  To update: ./scripts/update-app.sh (latest main) or re-run this script

EOF
