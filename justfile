# Local Speechify — task runner. `just --list` to see everything.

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

# Bring up the api + Kokoro engine (the only two verified in M0), plus the
# M12 replica pool (engine-kokoro-2..6, see engines.yaml's `replica_urls`
# and docker-compose.yml's header comment) -- EngineManager treats an
# unreachable replica exactly like an unreachable engine (just unavailable,
# never fatal), so this is safe on a host without the GPU headroom for all
# 6, but `just deploy`'s production path wants the full pool up.
up: build-base
    docker compose up -d --build api engine-kokoro engine-kokoro-2 engine-kokoro-3 engine-kokoro-4 engine-kokoro-5 engine-kokoro-6

down:
    docker compose down

# api with source mounted + uvicorn --reload; engine-kokoro unchanged.
dev: build-base
    docker compose up -d --build engine-kokoro
    docker compose -f docker-compose.yml -f compose.dev.yml up --build api

# Runs whichever of these test suites currently exist (packages/textpipe
# lands in M1; apps/api tests grow milestone by milestone).
#
# On the laptop this hands itself to `just remote test` (the laptop is an
# editor only -- no GPU, no ffmpeg, 10+ min suite); the body below only
# runs on arch-server. `KOTOBA_FORCE_LOCAL=1 just test` overrides. Same
# for `contract` and `e2e`; see scripts/on-server.sh.
test:
    #!/usr/bin/env bash
    set -euo pipefail
    ./scripts/on-server.sh || exec ./scripts/remote.sh test
    # pytest-xdist: both suites are CPU-bound and arch-server has cores to
    # spare. `loadgroup` keeps tests sharing a sample_group on one worker, so
    # they share that sample's cached pipeline run (textpipe's
    # tests/conftest.py::run_sample). PYTEST_WORKERS=0 runs serially.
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

# Pre-pull model weights into ./models/hf.
models:
    ./scripts/download-models.sh

# End-to-end smoke test (compose up, health checks, one synth).
smoke:
    ./scripts/smoke.sh

# Engine HTTP contract test. `just contract` defaults to Kokoro on 8101;
# `just contract http://localhost:8102` for another engine.
contract url="http://localhost:8101":
    #!/usr/bin/env bash
    set -euo pipefail
    ./scripts/on-server.sh || exec ./scripts/remote.sh contract {{url}}
    exec ./scripts/contract-test.sh {{url}}

# Browser E2E suite (tests/e2e) against a running stack (BASE_URL, default
# http://localhost:8000). Skips cleanly if the api isn't up or chromium
# isn't installed. `E2E_ENGINES=1 just e2e` also runs the slow
# Chatterbox/Qwen3-TTS + voice-upload tests.
e2e *ARGS:
    #!/usr/bin/env bash
    set -euo pipefail
    ./scripts/on-server.sh || exec ./scripts/remote.sh e2e {{ARGS}}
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
# collide with the app on 8000, and this needs no GPU and starts no engine
# -- so unlike `up`/`dev`/`smoke`, this one belongs on the laptop.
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

# Deploy committed `main` to the Kotoba server (push over ssh + `just up`
# there + health check). `just deploy -- --wake` wakes arch-server first;
# `just deploy -- --status` just shows what's running. See
# scripts/deploy.sh for the env overrides and README "Deploying to the
# server".
deploy *ARGS:
    ./scripts/deploy.sh {{ARGS}}

# Stop the stack on the server after pulling the library folder back to
# this laptop (`just server-down -- --poweroff` also suspends it -- see
# scripts/server-down.sh's header for why "poweroff" means suspend here).
server-down *ARGS:
    ./scripts/server-down.sh {{ARGS}}

# Run any recipe on arch-server against a snapshot of this working tree
# (uncommitted edits included) in the separate ~/aldea/Kotoba-dev checkout
# there -- `just remote test`, `just remote contract`, `just remote e2e`.
# The laptop is only an editor; see scripts/remote.sh and CLAUDE.md.
remote *ARGS:
    ./scripts/remote.sh {{ARGS}}

# Interactive shell in the server's dev checkout (after syncing to it).
remote-shell:
    ./scripts/remote.sh --shell

# Sync the ebook library folder laptop <-> server by hand (newer wins,
# never deletes): `just library-sync push` or `just library-sync pull`.
# deploy/server-down already do this for you.
library-sync direction:
    ./scripts/library-sync.sh {{direction}}

# --- Kubernetes (minikube) -------------------------------------------
# Run the whole stack on a local minikube cluster instead of compose —
# see README.md's "Running on Kubernetes (minikube)" section. Stop the
# compose stack first (`docker compose stop`): both paths want the same
# GPU and host ports. `just k8s-up -- --with-tada --download-models`
# passes flags through to scripts/minikube-up.sh.
k8s-up *ARGS:
    ./scripts/minikube-up.sh {{ARGS}}

# Deletes the `audiobook` namespace; add `-- --delete-cluster` to also
# `minikube delete` the whole cluster.
k8s-down *ARGS:
    ./scripts/minikube-down.sh {{ARGS}}

# Tail logs for one deployment (api, engine-kokoro, engine-chatterbox,
# engine-qwen3tts, engine-tada). Defaults to api.
k8s-logs svc="api":
    kubectl -n audiobook logs -f deployment/{{svc}}

# End-to-end smoke test against the running k8s deployment (pods
# Ready, GPU reachable inside engine-kokoro's Pod, upload -> synth ->
# delete, plus the contract test over a port-forward).
k8s-smoke:
    ./scripts/k8s-smoke.sh

# Print the fixed NodePort URL for the api Service.
k8s-url:
    @echo "http://$(minikube ip):30080"

# Scale every engine Deployment to 0 replicas -- the fast "give the GPU
# back" path for a shared/gaming machine (see README's "Sharing the GPU
# with games" note). Frees VRAM immediately, no need to wait for
# ENGINE_IDLE_UNLOAD_S. `api` stays up (it's CPU-only); only synthesis
# stops working until `just k8s-gpu-resume`. engine-tada is scaled too if
# it's deployed (`--with-tada`), ignored otherwise.
k8s-gpu-free:
    kubectl -n audiobook scale deployment engine-kokoro engine-chatterbox engine-qwen3tts --replicas=0
    -kubectl -n audiobook scale deployment engine-tada --replicas=0

# Undo `just k8s-gpu-free` -- scales the engine Deployments back to 1
# replica. Pods restart cold (MIOpen cache is an ephemeral emptyDir — see
# README), so the next `/load` on each engine pays the JIT warm-up cost
# again.
k8s-gpu-resume:
    kubectl -n audiobook scale deployment engine-kokoro engine-chatterbox engine-qwen3tts --replicas=1
    -kubectl -n audiobook scale deployment engine-tada --replicas=1
