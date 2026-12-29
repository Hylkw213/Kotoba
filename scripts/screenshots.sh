#!/usr/bin/env bash
# Regenerates the README pictures in docs/images/ (screenshots in light and
# dark, and demo.gif): the reader while it plays, Listen mode, the library,
# and a language book with its translation beside it.
#
#   scripts/screenshots.sh
#
# Runs the real api and Kokoro engine on loopback ports (8000, 8101) from
# the desktop app's Python runtime (~/.local/share/kotoba/runtime: open the
# desktop app once to create it) with a throwaway data directory, so your
# own library is never touched. The books are public-domain editions by
# Standard Ebooks (CC0, with covers), fetched from GitHub once into
# ~/.cache/kotoba-screenshots, and the Don Quixote pair from samples/. It
# drives the web build (apps/web/dist, built first) with Playwright.
# Synthesis runs on the CPU. Needs ffmpeg for the GIF; optipng, if
# installed, shrinks the PNGs. The first run downloads the model that matches
# two editions (485 MB) into the app's own models, unless it is there.
#
# Without the desktop app: KOTOBA_SHOTS_PYTHON (a Python with
# apps/desktop/runtime/requirements-cpu.txt), KOTOBA_SHOTS_MODELS (a folder
# with hf/ in it) and KOTOBA_SHOTS_CHROMIUM (a browser other than
# Playwright's own).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${XDG_DATA_HOME:-$HOME/.local/share}/kotoba"
PY="${KOTOBA_SHOTS_PYTHON:-$(ls -d "$RUNTIME"/runtime/venv-*/bin/python 2>/dev/null | head -1 || true)}"
[ -x "$PY" ] || { echo "no desktop runtime in $RUNTIME/runtime: open the Kotoba app once first" >&2; exit 1; }
MODELS="${KOTOBA_SHOTS_MODELS:-$RUNTIME/models}"
[ -d "$MODELS/hf" ] || { echo "no Kokoro model in $MODELS: play any book in the app once first" >&2; exit 1; }
for port in 8000 8101; do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then echo "port $port is in use" >&2; exit 1; fi
done

work=$(mktemp -d)
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT
shots() { uv run -q --no-project --python 3.12 --with playwright python -I "$ROOT/scripts/screenshots.py" "$@"; }

echo "==> building the web app"
(cd "$ROOT/apps/web" && npm run build >/dev/null)

mkdir -p "$work/src" "$work/data" "$work/books"
ln -s "$ROOT/apps/api/app" "$work/src/app"
ln -s "$ROOT/engines/common" "$work/src/common"
ln -s "$ROOT/engines/kokoro" "$work/src/engine_kokoro"
ln -s "$ROOT/packages/textpipe/textpipe" "$work/src/textpipe"

echo "==> fetching public-domain books from Standard Ebooks"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/kotoba-screenshots"
mkdir -p "$cache"
fetching=()
for book in lewis-carroll_alices-adventures-in-wonderland_john-tenniel mary-shelley_frankenstein \
    bram-stoker_dracula herman-melville_moby-dick jane-austen_pride-and-prejudice \
    arthur-conan-doyle_the-adventures-of-sherlock-holmes oscar-wilde_the-picture-of-dorian-gray \
    h-g-wells_the-time-machine charles-dickens_a-christmas-carol \
    robert-louis-stevenson_the-strange-case-of-dr-jekyll-and-mr-hyde; do
    [ -f "$cache/$book/src/epub/content.opf" ] && continue
    rm -rf "${cache:?}/$book"
    { git clone -q --depth 1 --filter=blob:none --sparse "https://github.com/standardebooks/$book" "$cache/$book" \
        && git -C "$cache/$book" sparse-checkout set src; } &
    fetching+=($!)
done
for p in "${fetching[@]}"; do wait "$p"; done
shots books "$cache" "$work/books"
# Read in first, so that they come last in the library: they have no covers.
cp "$ROOT/samples/quijote-es.epub" "$work/books/0-quijote-es.epub"
cp "$ROOT/samples/quixote-en.epub" "$work/books/0-quixote-en.epub"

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
mkdir -p "$ROOT/docs/images" "$work/frames"
shots shoot "$ROOT/docs/images" "$work/frames" \
    || { tail -20 "$work/api.log" "$work/engine.log" >&2; echo "(if Chromium is missing: uv run --with playwright playwright install chromium)" >&2; exit 1; }
ffmpeg -v error -y -f concat -safe 0 -i "$work/frames/list.txt" \
    -vf "fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" \
    "$ROOT/docs/images/demo.gif"
command -v optipng >/dev/null && optipng -quiet -o2 "$ROOT"/docs/images/*.png
ls -l "$ROOT/docs/images"
