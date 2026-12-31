#!/usr/bin/env bash
# Which CI jobs a change needs, as `name=true|false` lines for
# $GITHUB_OUTPUT (.github/workflows/ci.yml's `changes` job).
#
#   scripts/ci-changes.sh                 files changed by the checked-out PR
#                                         merge commit (HEAD^1..HEAD)
#   scripts/ci-changes.sh FILE...         those files (to try it locally)
#   CI_ALL=1 scripts/ci-changes.sh        everything true (push to main,
#                                         manual runs)
#
# A job's area is a regex over repo-relative paths. A change to CI itself
# (this script, ci.yml) runs everything. versions, dependency-review and
# zizmor are cheap and always run, so they aren't listed here.
set -euo pipefail

declare -A AREAS=(
    [textpipe]='^(packages/textpipe/|samples/|tests/pytest_share\.py$)'
    [api]='^(apps/api/|packages/textpipe/|tests/pytest_share\.py$|engines/common/|samples/|scripts/prune\.sh$|apps/mobile/test/fixtures/api/|apps/desktop/src/phone/server\.js$)'
    [engines]='^(engines/|scripts/engine-tests\.sh$|apps/desktop/runtime/requirements-cpu\.txt$)'
    [web]='^apps/web/'
    [e2e]='^(tests/e2e/|scripts/e2e\.sh$|apps/(web|api)/|packages/textpipe/)'
    # scripts/release-manifest.py writes what src/updateinstall.js reads;
    # test/releasemanifest.test.js checks the two together.
    [desktop]='^(apps/desktop/|scripts/release-manifest\.py$)'
    # Its fixtures/api are examples of the api's answers, which an api test
    # keeps up to date (tests/test_phone_fixtures.py): so an api change the
    # phone can notice changes them, and runs this too.
    [mobile]='^apps/mobile/'
    [schema_mirror]='^(engines/common/|apps/api/app/(engine_schemas|security|serve)\.py$|scripts/check-schema-mirror\.sh$)'
    # The web's API types are generated from the api's OpenAPI schema
    # (scripts/generate-api-types.sh): any api change (models, routers,
    # dependencies) can move the schema, textpipe changes can move the
    # handwritten wire types the generated file sits next to, and the
    # generated files / generator themselves obviously run it too.
    [api_types]='^(apps/api/|packages/textpipe/|tools/api-types/|apps/web/src/api/openapi\.d\.ts$|scripts/(generate-api-types|check-api-types)\.sh$)'
    [runtime_locks]='^(apps/desktop/runtime/|apps/api/(pyproject\.toml|uv\.lock)$|packages/textpipe/(pyproject\.toml|uv\.lock)$|engines/(kokoro|kitten|zonos|voxcpm)/|scripts/lock-desktop-runtime\.sh$)'
)
ALL_RE='^(\.github/workflows/ci\.yml|scripts/ci-changes\.sh)$'

if [ "${CI_ALL:-0}" = 1 ]; then
    files=""
    all=1
else
    if [ $# -gt 0 ]; then
        files=$(printf '%s\n' "$@")
    else
        files=$(git diff --name-only HEAD^1 HEAD)
    fi
    all=0
    grep -qE "$ALL_RE" <<<"$files" && all=1
fi

for name in $(printf '%s\n' "${!AREAS[@]}" | sort); do
    if [ "$all" = 1 ] || grep -qE "${AREAS[$name]}" <<<"$files"; then
        echo "$name=true"
    else
        echo "$name=false"
    fi
done
