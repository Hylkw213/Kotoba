# Kotoba — task runner. `just --list` to see everything.

# Build the shared engines/base image. Every engine Dockerfile is `FROM
# audiobook-engine-base`, and compose has no native way to express "build
# this other image first" — so `up` depends on this recipe instead.
#
# Also runs scripts/detect-gpu.sh first, which writes the right
# COMPOSE_FILE into .env (base compose file only on a CPU-only host like a
# laptop with just integrated graphics; base + compose.gpu.yml on a ROCm
# host) so every `docker compose` call below — and any bare one a script
# or README command makes — picks up the right engine device config
# automatically.
build-base:
    ./scripts/detect-gpu.sh
    docker compose build engine-base

# Check this host has what Kotoba needs (docker, compose, GPU, disk, ports).
doctor:
    ./scripts/doctor.sh

# Bring up the api + Kokoro from source, then wait until
# http://localhost:8000 answers. Runs `doctor` and the base-image build
# first. The developer route; users run the desktop app. See scripts/up.sh.
up:
    ./scripts/up.sh

down:
    docker compose down

# api with source mounted + uvicorn --reload; engine-kokoro unchanged.
dev: build-base
    docker compose up -d --build engine-kokoro
    docker compose -f docker-compose.yml -f compose.dev.yml up --build api

# Static checks, as in CI: pyright (api, engines/common, textpipe), ruff for
# all Python, and TypeScript's checker on the desktop's JavaScript.
types:
    cd apps/api && uv run pyright
    cd packages/textpipe && uv run pyright
    cd apps/api && uv run ruff check ../..
    cd apps/desktop && npm run types

# The textpipe, api and web suites: under a minute on the laptop. While
# iterating, run just the file or test you touched instead (see CLAUDE.md
# "Running things").
test:
    #!/usr/bin/env bash
    set -euo pipefail
    # pytest-xdist: both suites are CPU-bound. `loadgroup` keeps tests
    # sharing a sample_group on one worker, so they share that sample's
    # cached pipeline run (textpipe's tests/conftest.py::run_sample).
    # PYTEST_WORKERS=0 runs serially.
    n="${PYTEST_WORKERS:-auto}"
    if [ -d packages/textpipe ]; then
        (cd packages/textpipe && uv run --python 3.12 pytest -n "$n" --dist loadgroup)
    else
        echo "skip: packages/textpipe not present yet"
    fi
    if [ -d apps/api/tests ]; then
        (cd apps/api && uv run pytest -n "$n" tests)
    fi
    if [ -f apps/web/package.json ]; then
        (cd apps/web && npm run test)
    fi

# The local `dev` integration branch: see CLAUDE.md "Getting changes into main".
# Land a finished branch on dev, after the local checks for what it changed.
land branch msg="":
    scripts/dev-land.sh {{branch}} {{ if msg != "" { "-m " + quote(msg) } else { "" } }}

# Run the CI jobs for these changed files locally (--all for every job).
dev-check *args:
    scripts/dev-check.sh {{args}}

# Open the dev -> main PR after every check; `just promote --sync` once it merged.
promote *args:
    scripts/dev-promote.sh {{args}}

# Chaos tests (docs/chaos-testing-plan.md, findings in
# docs/chaos-findings-2026-12-14.md), left out of `just test`: the api
# (engine faults, races, a dead extraction worker), textpipe fuzzing, the
# phone's downloader and the desktop's phone dialer. `just chaos 50` runs
# more seeds; `CHAOS_SEED=17 just chaos 1` replays one. Known findings are
# reported but don't fail the run unless CHAOS_STRICT=1.
chaos seeds="20":
    #!/usr/bin/env bash
    set -uo pipefail
    status=0
    (cd apps/api && CHAOS_SEEDS={{seeds}} uv run pytest -m chaos -n auto -p no:randomly tests/chaos) || status=1
    (cd packages/textpipe && CHAOS_FILES={{seeds}} uv run --python 3.12 pytest -m chaos -n auto -p no:randomly tests/chaos) || status=1
    (cd apps/desktop && CHAOS_SEEDS={{seeds}} node --test test-chaos/*.test.js) || status=1
    if command -v flutter >/dev/null; then
        (cd apps/mobile && CHAOS_SEEDS={{seeds}} flutter test test_chaos) || status=1
    else
        echo "skip: flutter not on PATH (phone downloader chaos)"
    fi
    exit $status

# Chaos level 3: kill/pause/starve the real api and engine processes, then
# check everything recovered (scripts/chaos/kill_loop.py).
chaos-kill rounds="30" seed="1":
    cd apps/api && uv run python ../../scripts/chaos/kill_loop.py --rounds {{rounds}} --seed {{seed}}

# The same kill loop against the real Kokoro engine (CPU, one instance),
# run from the desktop app's Python runtime and models (start the desktop
# app once first). Slower: each engine restart reloads the model.
chaos-kill-real rounds="30" seed="1":
    cd apps/api && uv run python ../../scripts/chaos/kill_loop.py --real-engine --rounds {{rounds}} --seed {{seed}} --settle-timeout 1500

# Chaos level 1: schemathesis against every api endpoint of a throwaway
# api instance (scripts/chaos/api-fuzz.sh).
chaos-api-fuzz examples="40":
    scripts/chaos/api-fuzz.sh {{examples}}

# Real books: download a corpus of public-domain EPUBs and PDFs (Project
# Gutenberg in 14 languages, scanned Internet Archive books, arXiv papers)
# into ~/.cache/kotoba-corpus, politely and only what's missing, then run
# every one through textpipe with checks (scripts/chaos/corpus_run.py).
chaos-corpus jobs="2":
    uv run --python 3.12 --no-project python -I scripts/chaos/fetch_corpus.py
    cd packages/textpipe && uv run --python 3.12 python ../../scripts/chaos/corpus_run.py --jobs {{jobs}}

# Pre-pull model weights into ./models/hf.
models:
    ./scripts/download-models.sh

# End-to-end smoke test (compose up, health checks, one synth).
smoke:
    ./scripts/smoke.sh

# Engine HTTP contract test. `just contract` defaults to Kokoro on 8101;
contract url="http://localhost:8101":
    #!/usr/bin/env bash
    set -euo pipefail
    exec ./scripts/contract-test.sh {{url}}

# Browser E2E suite (tests/e2e) against a running stack (BASE_URL, default
# http://localhost:8000). Skips cleanly if the api isn't up or chromium
# isn't installed.
e2e *ARGS:
    #!/usr/bin/env bash
    set -euo pipefail
    exec ./scripts/e2e.sh {{ARGS}}

logs:
    docker compose logs -f

# Reclaim disk space: orphaned doc dirs, stale audio (old speed variants /
# voices no longer in use), stale sidecars, old exports. Dry-run by
# default — pass `--yes` to actually delete. `just prune -- --export-days 7`
# for a shorter export retention.
prune *ARGS:
    ./scripts/prune.sh {{ARGS}}

# The C4 architecture model in docs/architecture/, rendered by Structurizr
# (the consolidated image, not the retired `structurizr/lite`): diagrams,
# the prose sections and the decision records, all from
# workspace.dsl. It writes its own workspace.json/.structurizr/ next to the
# DSL (both gitignored) and REFUSES TO START if it can't -- hence `--user`,
# which also keeps those files yours rather than root's. Port 8080 doesn't
# collide with the app on 8000, and this needs no GPU and starts no engine.
# Serve the architecture docs on http://localhost:8080 (Ctrl-C to stop).
diagrams:
    docker run --rm -p 8080:8080 --user "$(id -u):$(id -g)" \
        -v {{justfile_directory()}}/docs/architecture:/usr/local/structurizr \
        structurizr/structurizr local

# The equivalent of `just contract` for the docs: a bad identifier or a
# view referencing something that moved fails here, instead of silently
# rendering an empty diagram.
# Parse-check docs/architecture/workspace.dsl after editing the model.
diagrams-check:
    docker run --rm --user "$(id -u):$(id -g)" \
        -v {{justfile_directory()}}/docs/architecture:/usr/local/structurizr \
        structurizr/structurizr validate -w /usr/local/structurizr/workspace.dsl

# Regenerate the web app's API types from the api's OpenAPI schema
# (issue #110): apps/api/openapi.json (written from the app object, no
# server) and apps/web/src/api/openapi.d.ts (openapi-typescript). Run after
# touching any Python model in apps/api/app/models.py.
generate-api-types:
    ./scripts/generate-api-types.sh

# Rewrite the examples of the api's answers that the phone's tests parse
# (apps/mobile/test/fixtures/api). An api test fails when they are out of date.
generate-phone-fixtures:
    cd apps/api && UPDATE_PHONE_FIXTURES=1 uv run pytest -q tests/test_phone_fixtures.py

# The counterpart of `diagrams-check` for the web's API types: fails when
# the committed generated files no longer match what the schema currently
# produces (the same check CI's api-types job runs).
check-api-types:
    ./scripts/check-api-types.sh

# Publish a test build of dev now, instead of waiting for tonight's (ADR 51).
test-build:
    gh workflow run package.yml --ref dev

# Optional: run any recipe on arch-server against a snapshot of this working
# tree (uncommitted edits included) in the separate ~/aldea/Kotoba-dev
# checkout there -- e.g. `just remote test` for the full suite on the GPU
# box. Nothing redirects here automatically any more; see scripts/remote.sh.
remote *ARGS:
    ./scripts/remote.sh {{ARGS}}

# Interactive shell in the server's dev checkout (after syncing to it).
remote-shell:
    ./scripts/remote.sh --shell

# Build the .pacman package from this checkout and install the desktop app
# (yay -U). Re-run to update. See the script for --no-install.
install-app *ARGS:
    ./scripts/install-app.sh {{ARGS}}

# Every worktree's version of the app in the browser: http://localhost:7000
# lists them (start, stop, what changed), http://<name>.localhost:7000 is one
# worktree's app with live reload. Ctrl-C stops everything it started.
# `just hub --start main foo` also starts those. See scripts/hub/README.md.
hub *ARGS:
    node scripts/hub/hub.mjs {{ARGS}}

# Run the desktop app in dev mode with live reload: Vite HMR for the web app,
# uvicorn --reload for the api/textpipe, electronmon for the Electron shell.
dev-app:
    ./scripts/dev-app.sh

# Update the installed desktop app to the latest committed origin/main (or
# `just update-app <ref>`): clean build in ~/.cache/kotoba-build, closes and
# reopens a running Kotoba, no-op when that commit is already installed.
update-app *ARGS:
    ./scripts/update-app.sh {{ARGS}}

# Publish the AUR package kotoba-audiobooks-bin from packaging/aur/ (last
# release step, on arch-server; asks before pushing). `just release-aur
# --dry-run` stops before the push; `just release-aur --local` only test-
# builds the package from apps/desktop/dist's tar.gz. See the script.
release-aur *ARGS:
    ./scripts/release-aur.sh {{ARGS}}

# Install Kotoba's Omarchy screen-overlay plugin (shows the sentence being
# read at the top of the screen; `just install-overlay --uninstall` removes it).
install-overlay *ARGS:
    ./scripts/install-omarchy-overlay.sh {{ARGS}}

# Phone companion app tests (apps/mobile; pub/gradle caches under ~/aldea/.scratch).
mobile-test:
    export PUB_CACHE="$HOME/aldea/.scratch/pub-cache" GRADLE_USER_HOME="$HOME/aldea/.scratch/gradle"; \
    cd apps/mobile && flutter test

# Phone app as a Linux Flutter app, always paired with the Kotoba running
# here (start it first, e.g. `just dev-app`). Args go to `flutter run`.
mobile-linux *ARGS:
    ./scripts/mobile-linux.sh {{ARGS}}

# The phone app as an offline player, end to end (integration_test/ on the
# Linux build, no computer in reach, a throwaway data folder). Needs ffmpeg.
mobile-offline-e2e *ARGS:
    export PUB_CACHE="$HOME/aldea/.scratch/pub-cache"; \
    ./scripts/mobile-offline-e2e.sh {{ARGS}}

# The Play Store's bundle (apps/mobile/play/README.md), signed with the
# release key; refuses to build without one.
mobile-bundle:
    export PUB_CACHE="$HOME/aldea/.scratch/pub-cache" GRADLE_USER_HOME="$HOME/aldea/.scratch/gradle" KOTOBA_REQUIRE_RELEASE_KEY=1; \
    cd apps/mobile && flutter build appbundle --release && \
    echo "AAB: $(pwd)/build/app/outputs/bundle/release/app-release.aab"

# Release APK for sideloading, signed with the release key from
# apps/mobile/android/key.properties (scripts/mobile-keystore.sh makes it);
# without one it is debug-signed and must not be given to anyone.
mobile-apk:
    export PUB_CACHE="$HOME/aldea/.scratch/pub-cache" GRADLE_USER_HOME="$HOME/aldea/.scratch/gradle"; \
    cd apps/mobile && flutter build apk --release && \
    echo "APK: $(pwd)/build/app/outputs/flutter-apk/app-release.apk"
