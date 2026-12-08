#!/usr/bin/env bash
# Regenerates the README screenshots in docs/images/ (light and dark):
# the reader while it plays, Listen mode, and the library.
#
#   scripts/screenshots.sh
#
# Runs the real api and Kokoro engine on loopback ports (8000, 8101) from
# the desktop app's Python runtime (~/.local/share/kotoba/runtime: open the
# desktop app once to create it) with a throwaway data directory, so your
# own library is never touched. It imports a few public-domain Project
# Gutenberg EPUBs (they have covers), plays the start of Alice's Adventures
# in Wonderland, and drives the web build (apps/web/dist, built first) with
# Playwright. Synthesis runs on the CPU: about a minute in total.
# optipng, if installed, shrinks the PNGs.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${XDG_DATA_HOME:-$HOME/.local/share}/kotoba"
PY=$(ls -d "$RUNTIME"/runtime/venv-*/bin/python 2>/dev/null | head -1 || true)
[ -x "$PY" ] || { echo "no desktop runtime in $RUNTIME/runtime: open the Kotoba app once first" >&2; exit 1; }
MODELS="$RUNTIME/models"
[ -d "$MODELS/hf" ] || { echo "no Kokoro model in $MODELS: play any book in the app once first" >&2; exit 1; }
for port in 8000 8101; do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then echo "port $port is in use" >&2; exit 1; fi
done

work=$(mktemp -d)
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT

echo "==> building the web app"
(cd "$ROOT/apps/web" && npm run build >/dev/null)

mkdir -p "$work/src" "$work/data" "$work/books"
ln -s "$ROOT/apps/api/app" "$work/src/app"
ln -s "$ROOT/engines/common" "$work/src/common"
ln -s "$ROOT/engines/kokoro" "$work/src/engine_kokoro"
ln -s "$ROOT/packages/textpipe/textpipe" "$work/src/textpipe"

echo "==> downloading public-domain books from Project Gutenberg"
# Frankenstein, Alice, Sherlock Holmes, Moby Dick, Dracula, Jekyll and Hyde
for id in 84 11 1661 2701 345 43; do
    curl -sfL -o "$work/books/$id.epub" "https://www.gutenberg.org/ebooks/$id.epub3.images"
    sleep 1
done

echo "==> starting the engine and the api"
export PYTHONPATH="$work/src" HF_HOME="$MODELS/hf" HF_HUB_OFFLINE=1 NLTK_DATA="$MODELS/nltk_data"
ENGINE_MODULE=engine_kokoro.engine ENGINE_HOST=127.0.0.1 ENGINE_PORT=8101 ENGINE_DEVICE=cpu \
    "$PY" -m common.run >"$work/engine.log" 2>&1 &
pids+=($!)
(cd "$work" && DATA_DIR="$work/data" MODELS_DIR="$MODELS" STATIC_DIR="$ROOT/apps/web/dist" \
    HOST_HOME="$work" ENGINE_URL_KOKORO=http://127.0.0.1:8101 \
    exec "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 >"$work/api.log" 2>&1) &
pids+=($!)
for _ in $(seq 1 90); do curl -sf http://127.0.0.1:8000/api/health >/dev/null && break; sleep 1; done
curl -sf http://127.0.0.1:8000/api/health >/dev/null || { cat "$work/api.log" >&2; exit 1; }
curl -sf -X PUT -H 'Content-Type: application/json' \
    -d "{\"library_folder_path\": \"$work/books\"}" http://127.0.0.1:8000/api/settings >/dev/null

echo "==> taking screenshots"
mkdir -p "$ROOT/docs/images"
uv run --python 3.12 --with playwright python -I "$ROOT/scripts/screenshots.py" "$ROOT/docs/images" \
    || { echo "(if Chromium is missing: uv run --with playwright playwright install chromium)" >&2; exit 1; }
command -v optipng >/dev/null && optipng -quiet -o2 "$ROOT"/docs/images/*.png
ls -l "$ROOT/docs/images"
