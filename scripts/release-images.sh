#!/usr/bin/env bash
# Build (and by default push) the three GHCR images the desktop app pulls
# instead of building from source — see docs/desktop-app-plan.md's
# "Decisions": ghcr.io/hylkw213/kotoba-api, ghcr.io/hylkw213/kotoba-kokoro
# (-cpu and -rocm variants), all linux/amd64 only.
#
# Meant to run on arch-server (the rocm image is ~21 GB; this laptop's VPN
# also blocks GitHub/HF anyway). Builds `audiobook-engine-base` twice, once
# per torch wheel index (mirrors docker-compose.yml's default and
# compose.gpu.yml's override — see engines/base/Dockerfile), tagged
# `:cpu`/`:rocm` locally so both can exist at once; the kokoro image is
# built FROM each in turn via engines/kokoro/Dockerfile's BASE_IMAGE arg.
# The api image doesn't depend on engine-base at all (apps/api/Dockerfile
# is a standalone python:3.12-slim build).
#
#   ./scripts/release-images.sh                 # build every image, then push
#   ./scripts/release-images.sh --no-push       # build + tag only
#   ./scripts/release-images.sh --version 0.2.0 # override the version tag
#   ./scripts/release-images.sh --only rocm      # just the kokoro rocm image
#   ./scripts/release-images.sh --no-latest      # skip the floating latest* tags
#
# Pushing refuses to start while a dependency that can't ship under
# Kotoba's license is still in the tree (scripts/check-publishable.sh:
# PyMuPDF, EbookLib -- ADR 0026); --no-push builds aren't affected.
#
# Version defaults to apps/desktop/package.json's "version", so a released
# app build always pulls the images it shipped with (see the plan).
#
# Also tags latest / latest-cpu / latest-rocm alongside the versioned tag
# (skip with --no-latest): the desktop app only ever pins exact
# KOTOBA_VERSION tags (resources/compose.yml), so a floating latest here is
# purely a convenience for browsing GHCR or pulling by hand — it can't
# cause the app to run an untested image.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

GHCR_REPO="ghcr.io/hylkw213"
CPU_TORCH_INDEX="https://download.pytorch.org/whl/cpu"
ROCM_TORCH_INDEX="https://download.pytorch.org/whl/rocm6.4"

PUSH=1
ONLY="all"
LATEST=1
VERSION=""

usage() { sed -n '2,27p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
    case "$1" in
        --no-push) PUSH=0; shift ;;
        --no-latest) LATEST=0; shift ;;
        --version) VERSION="$2"; shift 2 ;;
        --version=*) VERSION="${1#*=}"; shift ;;
        --only) ONLY="$2"; shift 2 ;;
        --only=*) ONLY="${1#*=}"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown argument: $1 (--help for usage)" >&2; exit 1 ;;
    esac
done

case "$ONLY" in
    all|api|cpu|rocm) ;;
    *) echo "FAIL: --only must be one of api|cpu|rocm (got '$ONLY')" >&2; exit 1 ;;
esac

if [ -z "$VERSION" ]; then
    VERSION="$(python3 -c "import json; print(json.load(open('apps/desktop/package.json'))['version'])")"
fi
echo "==> version: $VERSION  only: $ONLY  push: $PUSH  latest tags: $LATEST"

# Fail fast, before spending 20+ minutes building, if we're about to push
# something that can't be published under Kotoba's license (AGPL PyMuPDF
# etc., see scripts/check-publishable.sh and ADR 0026), or without being
# logged in — rather than a cryptic denied-at-the-end error. --no-push
# builds stay local, so they skip the license guard.
if [ "$PUSH" -eq 1 ]; then
    ./scripts/check-publishable.sh
    CFG="${DOCKER_CONFIG:-$HOME/.docker}/config.json"
    if [ ! -f "$CFG" ] || ! grep -q '"ghcr.io"' "$CFG" 2>/dev/null; then
        echo "FAIL: not logged in to ghcr.io. Run:" >&2
        echo "      echo \$GHCR_TOKEN | docker login ghcr.io -u <github-username> --password-stdin" >&2
        echo "      (token needs write:packages)" >&2
        exit 1
    fi
fi

# buildx (BuildKit) when available, for an explicit --platform; plain
# `docker build` otherwise (fine on arch-server itself, which is amd64).
BUILD=(docker build)
if docker buildx version >/dev/null 2>&1; then
    BUILD=(docker buildx build --load)
fi
build() { "${BUILD[@]}" --platform linux/amd64 "$@"; }

TO_PUSH=()

build_base() {  # build_base FLAVOR TORCH_INDEX_URL
    local flavor="$1" index="$2"
    echo "==> building audiobook-engine-base:$flavor (torch index: $index)"
    build -f engines/base/Dockerfile --build-arg "TORCH_INDEX_URL=$index" \
        -t "audiobook-engine-base:$flavor" .
}

build_kokoro() {  # build_kokoro FLAVOR
    # Two statements: `local a=1 b=$a` expands $a before assigning it.
    local flavor="$1"
    local tag="$GHCR_REPO/kotoba-kokoro:$VERSION-$flavor"
    echo "==> building $tag"
    local tags=(-t "$tag")
    [ "$LATEST" -eq 1 ] && tags+=(-t "$GHCR_REPO/kotoba-kokoro:latest-$flavor")
    build -f engines/kokoro/Dockerfile \
        --build-arg "BASE_IMAGE=audiobook-engine-base:$flavor" \
        --build-arg "KOTOBA_VERSION=$VERSION" \
        "${tags[@]}" .
    TO_PUSH+=("$tag")
    # An `if`, not `[ ... ] && ...`: as a function's last command a false
    # test would be its return status, and set -e would stop the script.
    if [ "$LATEST" -eq 1 ]; then TO_PUSH+=("$GHCR_REPO/kotoba-kokoro:latest-$flavor"); fi
}

if [ "$ONLY" = "all" ] || [ "$ONLY" = "api" ]; then
    tag="$GHCR_REPO/kotoba-api:$VERSION"
    echo "==> building $tag"
    tags=(-t "$tag")
    [ "$LATEST" -eq 1 ] && tags+=(-t "$GHCR_REPO/kotoba-api:latest")
    build -f apps/api/Dockerfile --build-arg "KOTOBA_VERSION=$VERSION" "${tags[@]}" .
    TO_PUSH+=("$tag")
    [ "$LATEST" -eq 1 ] && TO_PUSH+=("$GHCR_REPO/kotoba-api:latest")
fi

if [ "$ONLY" = "all" ] || [ "$ONLY" = "cpu" ]; then
    build_base cpu "$CPU_TORCH_INDEX"
    build_kokoro cpu
fi

if [ "$ONLY" = "all" ] || [ "$ONLY" = "rocm" ]; then
    build_base rocm "$ROCM_TORCH_INDEX"
    build_kokoro rocm
fi

if [ "$PUSH" -eq 0 ]; then
    echo "==> --no-push: built and tagged only. Tags:"
    printf '  %s\n' "${TO_PUSH[@]}"
    exit 0
fi

echo "==> pushing ${#TO_PUSH[@]} tag(s)"
for tag in "${TO_PUSH[@]}"; do
    docker push "$tag"
done
echo "==> done: $VERSION pushed to $GHCR_REPO"
