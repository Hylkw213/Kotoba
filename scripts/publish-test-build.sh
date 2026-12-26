#!/usr/bin/env bash
# A test build on GitHub (ADR 51): a pre-release of its own, tagged
# test-X.Y.Z-dev.N, which the app offers while "Show test builds" is on
# (apps/desktop/src/updates.js). Run by .github/workflows/package.yml, in a
# checkout of the commit it was built from, with its whole history.
#
#   scripts/publish-test-build.sh DIR VERSION   publish DIR's files as VERSION,
#                                               then delete all but the newest
#                                               $KEEP test builds
#   scripts/publish-test-build.sh --notes       print the notes it would get
#   scripts/publish-test-build.sh --last        print the commit the newest
#                                               test build was made from
#
# Published releases are immutable in this repository, so everything goes
# into a draft first and is published in one step: the app never sees half a
# build, and a build it has seen never changes. Needs gh, and GH_TOKEN with
# `contents: write` to publish.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

KEEP=${KEEP:-10}
REPO="${GITHUB_REPOSITORY:-Hylkw213/Kotoba}"

# Tags of the test builds, newest first. $1: true (drafts) or false.
tags() {
    gh api --paginate "repos/$REPO/releases?per_page=100" \
        --jq ".[] | select(.draft == $1 and (.tag_name | test(\"^test-[0-9.]+-dev[.][0-9]+\$\"))) | .tag_name" |
        sort -t. -k4,4nr
}

# From the notes' last line, not the tag: see publish() for why.
last_commit() {
    local tag
    tag=$(tags false | sed -n 1p)
    [ -n "$tag" ] || return 0
    gh api "repos/$REPO/releases/tags/$tag" --jq .body |
        sed -n 's/^Built from commit \([0-9a-f]\{40\}\)\.\?\r\?$/\1/p' | tail -n 1
}

notes() {
    local prev log stable
    echo "A test build of what's coming next: less tested than a release, and it can change the library's format before a release does."
    prev=$(last_commit)
    # Promoting rewrites dev's commits: --cherry-pick leaves out the ones the
    # last build had under another hash. That commit can be gone altogether.
    if [ -n "$prev" ] && git cat-file -e "$prev^{commit}" 2>/dev/null; then
        log=$(git log --no-merges --cherry-pick --right-only --max-count=50 --format='- %s' "$prev...HEAD")
        [ -z "$log" ] || printf '\n### Since the last test build\n\n%s\n' "$log"
    fi
    stable=$(node -p 'require("./apps/desktop/package.json").version.replace(/-.*/, "")')
    log=$(scripts/release.sh --notes Unreleased)
    [ -z "$log" ] || printf '\n### Since Kotoba %s\n\n%s\n' "$stable" "$log"
    printf '\nBuilt from commit %s.\n' "$(git rev-parse HEAD)"
}

publish() {
    local dir=$1 version=$2 tag="test-$2" file old
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+-dev\.[0-9]+$ ]] || { echo "not a test build's version: $version" >&2; exit 2; }
    [ -f "$dir/release.json" ] || { echo "no release.json in $dir" >&2; exit 2; }
    if grep -qxF "$tag" <<<"$(tags false)"; then
        echo "$tag is already published"
        return 0
    fi
    # What a run that stopped halfway left behind.
    while IFS= read -r old; do
        [ -z "$old" ] || gh release delete "$old" --repo "$REPO" --yes || echo "::warning::couldn't delete the draft $old"
    done < <(tags true)

    file=$(mktemp)
    notes >"$file"
    gh release create "$tag" --repo "$REPO" --draft --prerelease --latest=false \
        --target "$(git rev-parse HEAD)" --title "Test build $version" --notes-file "$file" "$dir"/*
    rm -f "$file"
    # Publishing makes the tag. GitHub can refuse a workflow's token a tag on
    # a commit whose workflow files differ from main's; then it goes on main,
    # and the notes still name the commit the build came from.
    if ! gh release edit "$tag" --repo "$REPO" --draft=false --prerelease --latest=false; then
        echo "::warning::couldn't tag $(git rev-parse HEAD); tagging main instead"
        gh release edit "$tag" --repo "$REPO" --target main --draft=false --prerelease --latest=false
    fi

    tags false | tail -n +"$((KEEP + 1))" | while IFS= read -r old; do
        gh release delete "$old" --repo "$REPO" --yes --cleanup-tag || echo "::warning::couldn't delete $old"
    done
}

case "${1:-}" in
    --notes) notes ;;
    --last) last_commit ;;
    "" | -*) sed -n '2,20p' "$0"; exit 2 ;;
    *) [ $# = 2 ] || { echo "usage: $0 DIR VERSION" >&2; exit 2; }; publish "$1" "$2" ;;
esac
