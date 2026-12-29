#!/usr/bin/env bash
# Starts the computer side for the live download tests, in a folder of its
# own (books, models and settings): an api on 127.0.0.1:18777 with a fake
# engine on 18801 (API_PORT, ENGINE_PORT; the tests then need KOTOBA_LIVE_API
# and a KOTOBA_LIVE_PHONE port of their own). Ctrl+C stops both.
#   apps/mobile/test_chaos/live_up.sh <empty folder>
#   cd apps/mobile
#   export KOTOBA_LIVE_DATA=<that folder>/data
#   flutter test test_chaos/live_downloads_test.dart
#   SEED=1 ROUNDS=5 flutter test test_chaos/live_storm_test.dart
set -euo pipefail
mkdir -p "$1"/{data,home,logs,models}
R=$(realpath "$1")
API_PORT=${API_PORT:-18777} ENGINE_PORT=${ENGINE_PORT:-18801}
cd "$(dirname "$0")/../../api"
PY=$PWD/.venv/bin/python
export HOME=$R/home DATA_DIR=$R/data MODELS_DIR=$R/models HF_HOME=$R/models/hf NLTK_DATA=$R/models/nltk HF_HUB_OFFLINE=1
export GPU_VRAM_BUDGET_MB=999999 FAKE_SYNTH_DELAY_S=${DELAY:-0.05} KOTOBA_LOG_DIR=$R/logs
export KOTOBA_ENGINES=kokoro KOTOBA_DEVICE=cpu KOTOBA_ALLOWED_HOSTS=kotoba ENGINE_URL_KOKORO=http://127.0.0.1:$ENGINE_PORT
"$PY" -m uvicorn tests.chaos.fake_engine_server:app --host 127.0.0.1 --port "$ENGINE_PORT" --log-level warning &
engine=$! api=
trap 'kill $engine $api 2>/dev/null' EXIT
trap exit INT TERM
"$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT" &
api=$!
wait $api
