#!/usr/bin/env bash
# Build Kotoba from this checkout and install it as a desktop app (Arch):
# afterwards it's "Kotoba" in the app launcher, like any other app.
#
#     ./scripts/install-app.sh                  # build images + package, install
#     ./scripts/install-app.sh --skip-images    # reuse the images already built
#     ./scripts/install-app.sh --no-install     # build only, print the package path
#
# Also the update command: re-run it after pulling or changing code.
#
# Steps:
#   1. Images: scripts/release-images.sh --no-push for the api and this
#      machine's Kokoro flavor (rocm when /dev/kfd exists, else cpu). The
#      app finds them in the local image store and never needs GHCR.
#      Docker's build cache makes a re-run fast when little changed.
#   2. Package: electron-builder's pacman target in apps/desktop.
#   3. Install: `sudo pacman -U`, the only step that needs sudo.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SKIP_IMAGES=0
INSTALL=1
while [ $# -gt 0 ]; do
    case "$1" in
        --skip-images) SKIP_IMAGES=1 ;;
        --no-install) INSTALL=0 ;;
        -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

command -v docker >/dev/null || die "docker isn't installed (sudo pacman -S docker docker-compose docker-buildx)"
docker info >/dev/null 2>&1 || die "can't reach the Docker daemon: is it running, and are you in the docker group?"
command -v npm >/dev/null || die "npm isn't installed (sudo pacman -S npm), it's needed to build the app"
if [ "$INSTALL" = 1 ]; then
    command -v pacman >/dev/null || die "not an Arch system; use --no-install and install the package yourself"
fi

VERSION=$(python3 -c 'import json; print(json.load(open("apps/desktop/package.json"))["version"])')
FLAVOR=$([ -e /dev/kfd ] && echo rocm || echo cpu)
PACKAGE="apps/desktop/dist/Kotoba-${VERSION}-x86_64.pacman"

# The installed app would be running on the images we're about to replace.
if docker compose -p kotoba-app ps -q 2>/dev/null | grep -q .; then
    die "Kotoba is running; close it first"
fi

if [ "$SKIP_IMAGES" = 0 ]; then
    say "Building images for version $VERSION ($FLAVOR); the first build takes a while"
    ./scripts/release-images.sh --no-push --no-latest --only api
    ./scripts/release-images.sh --no-push --no-latest --only "$FLAVOR"
else
    for image in "ghcr.io/hylkw213/kotoba-api:$VERSION" "ghcr.io/hylkw213/kotoba-kokoro:$VERSION-$FLAVOR"; do
        docker image inspect "$image" >/dev/null 2>&1 \
            || die "$image isn't built yet; run without --skip-images"
    done
    say "Reusing the existing $VERSION images"
fi

say "Building the app package"
(
    cd apps/desktop
    [ -d node_modules ] || npm ci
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
if pacman -Qi kotoba 2>/dev/null | grep -q 'Hylkw213/Kotoba'; then
    say "Removing the old 'kotoba' package (renamed to kotoba-audiobooks)"
    sudo pacman -R --noconfirm kotoba
fi
sudo pacman -U --noconfirm "$PACKAGE"

cat <<EOF

  Kotoba $VERSION is installed. Open it from your app launcher.
  Closing its window stops everything; your data is in ~/.local/share/kotoba.
  To update after changing code: ./scripts/install-app.sh

EOF
