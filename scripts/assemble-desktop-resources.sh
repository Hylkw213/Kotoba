#!/usr/bin/env bash
# Fills apps/desktop/resources/ (generated, gitignored) with what the
# packaged desktop app runs natively (ADR 0028); electron-builder.yml's
# extraResources ships it as ${process.resourcesPath}/resources:
#
#   python/<pkg>      Kotoba's Python source, one PYTHONPATH entry: the
#                     packages listed in apps/desktop/src/paths.js
#                     (PYTHON_PACKAGES), tests left out, compiled
#   python/static/    the built web app (apps/web, npm run build)
#   runtime/*.txt     the lock files (scripts/lock-desktop-runtime.sh)
#   bin/uv            pinned static uv, checksum-verified (bin/uv.exe with
#                     --windows, for the Windows build, ADR 0037)
#   tools/            --windows only: ffmpeg, espeak-ng, tesseract
#                     (scripts/fetch-windows-tools.sh)
#
# Run by scripts/release-app.sh; safe to run on its own to inspect the
# result. Needs network the first time (npm ci, the uv download).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO_ROOT/apps/desktop/resources"

# uv's static (musl) build, so it runs on any x86_64 distro. Bump both
# together; the checksum is the release's own .sha256 file.
UV_VERSION=0.12.10
UV_SHA256=848d0e261119e5b8f35db10164635e46a48bec29ceb1f8ec14a6fc76004973ee
UV_URL="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-musl.tar.gz"
# The Windows build's uv (same version; checksum from the same release).
UV_WIN_SHA256=f65744f94072152b1f86ba2aace4d01f1124d9a8ecb235805039e3718c36cac2
UV_WIN_URL="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-pc-windows-msvc.zip"

WINDOWS=0
case "${1:-}" in
    -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    --windows) WINDOWS=1 ;;
    "") ;;
    *) echo "FAIL: unknown argument $1 (--help for usage)" >&2; exit 1 ;;
esac

rm -rf "$OUT"
mkdir -p "$OUT/python" "$OUT/runtime" "$OUT/bin"

echo "==> python source"
# name<TAB>repo-relative dir, straight from paths.js so the list lives in
# one place.
node -e 'for (const [k, v] of Object.entries(require(process.argv[1]).PYTHON_PACKAGES)) console.log(`${k}\t${v}`)' \
    "$REPO_ROOT/apps/desktop/src/paths.js" |
while IFS=$'\t' read -r name rel; do
    mkdir -p "$OUT/python/$name"
    (cd "$REPO_ROOT/$rel" && tar --exclude='./tests' --exclude='__pycache__' --exclude='*.pyc' \
        --exclude='.nltk_data' --exclude='Dockerfile' -cf - .) | tar -xf - -C "$OUT/python/$name"
done
# Data files the engine needs at synthesis time, and textpipe at import. A clean checkout (CI) has
# only what git tracks, so fail here rather than ship an engine that 500s
# on the first proper name (cmudict.dict was once gitignored by accident).
for f in engine_kokoro/data/cmudict.dict engine_kokoro/data/CMUDICT-LICENSE \
         textpipe/data/english_words.txt textpipe/data/CMUDICT-LICENSE \
         engine_voxcpm/voices/narrator_f.flac engine_voxcpm/voices/narrator_m.flac \
         engine_voxcpm/voices/narrator_f_gb.flac engine_voxcpm/voices/narrator_m_gb.flac \
         engine_zonos/voices.npz; do
    [ -s "$OUT/python/$f" ] || { echo "FAIL: $f is missing from the assembled python source (is it committed?)" >&2; exit 1; }
done

# The installed app can't write next to its source (/opt, /usr/lib, an AppImage),
# so without these Python would compile all of it again at every start.
# `unchecked-hash`: valid whatever the files' times become while packaging.
echo "==> compiled python"
uv run --no-project --python 3.12 python -m compileall -q -j 0 --invalidation-mode unchecked-hash "$OUT/python"

echo "==> web app (apps/web)"
(cd "$REPO_ROOT/apps/web" && npm ci && npm run build)
cp -r "$REPO_ROOT/apps/web/dist" "$OUT/python/static"

echo "==> lock files"
cp "$REPO_ROOT"/apps/desktop/runtime/requirements-*.txt "$OUT/runtime/"

echo "==> uv $UV_VERSION"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
if [ "$WINDOWS" -eq 1 ]; then
    curl -fsSL "$UV_WIN_URL" -o "$tmp/uv.zip"
    echo "$UV_WIN_SHA256  $tmp/uv.zip" | sha256sum -c --quiet -
    unzip -q -o "$tmp/uv.zip" uv.exe -d "$OUT/bin"
    "$REPO_ROOT/scripts/fetch-windows-tools.sh" "$OUT/tools"
else
    curl -fsSL "$UV_URL" -o "$tmp/uv.tar.gz"
    echo "$UV_SHA256  $tmp/uv.tar.gz" | sha256sum -c --quiet -
    tar -xzf "$tmp/uv.tar.gz" -C "$tmp"
    install -m755 "$tmp/uv-x86_64-unknown-linux-musl/uv" "$OUT/bin/uv"
    "$OUT/bin/uv" --version
fi

echo "==> assembled apps/desktop/resources ($(du -sh "$OUT" | cut -f1))"
