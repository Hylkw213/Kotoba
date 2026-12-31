#!/usr/bin/env bash
# The CI jobs a change needs, run locally: the same areas as CI
# (scripts/ci-changes.sh) and the same commands as .github/workflows/ci.yml.
# Run before a PR into `dev` is opened.
#
#   scripts/dev-check.sh FILE...     the jobs for these changed files
#   scripts/dev-check.sh --all       every job (as a push to main does)
#
# Leaves out what can't run locally or is cheap enough to leave to the
# dev->main PR: dependency-review, zizmor. And e2e, which needs Playwright's
# Chromium: the PR runs it, `just e2e` does here. Exits non-zero on the first
# failing job.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

if [ "${1:-}" = --all ]; then
    areas=$(CI_ALL=1 scripts/ci-changes.sh)
else
    [ $# -gt 0 ] || { echo "usage: $0 FILE... | --all" >&2; exit 2; }
    areas=$(scripts/ci-changes.sh "$@")
fi
want() { grep -qx "$1=true" <<<"$areas"; }

run() {
    echo "== $1"
    shift
    "$@"
}

if want textpipe; then
    run textpipe bash -c 'cd packages/textpipe && uv run --python 3.12 ruff check . && uv run --python 3.12 pyright && uv run --python 3.12 pytest -q -n auto --dist loadgroup'
fi
if want api; then
    run api bash -c 'cd apps/api && uv run --python 3.12 ruff check . ../../engines/common && uv run --python 3.12 pyright && uv run --python 3.12 pytest -q -n auto tests'
fi
if want engines; then
    run engines scripts/engine-tests.sh -q
fi
if want web; then
    run web bash -c 'cd apps/web && { [ -d node_modules ] || npm ci --silent; } && npx tsc --noEmit && npm test --silent'
fi
if want desktop; then
    run desktop bash -c 'cd apps/desktop && { [ -d node_modules ] || ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci --silent; } && npm run types --silent && npm test --silent'
fi
if want mobile; then
    if command -v flutter >/dev/null; then
        # Local flutter rewrites pubspec.lock; put it back afterwards.
        run mobile bash -c 'cd apps/mobile && flutter pub get >/dev/null && flutter analyze --no-fatal-infos && flutter test; s=$?; git checkout -q -- pubspec.lock 2>/dev/null; exit $s'
    else
        echo "== mobile: skipped (no flutter on PATH); the dev->main PR runs it"
    fi
fi
if want schema_mirror; then
    run schema-mirror scripts/check-schema-mirror.sh
fi
if want api_types; then
    run api-types scripts/check-api-types.sh
fi
if want runtime_locks; then
    run runtime-locks scripts/lock-desktop-runtime.sh --check
fi
run versions scripts/release.sh --check-versions
echo "== all checks passed"
