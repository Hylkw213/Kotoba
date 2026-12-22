#!/usr/bin/env bash
# Take the local `dev` integration branch into main.
#
#   scripts/dev-promote.sh          rebase dev on origin/main, run every
#                                   check (dev-check.sh --all), push it as
#                                   branch `dev`, open (or update) the
#                                   dev -> main PR and turn on auto-merge
#   scripts/dev-promote.sh --sync   after that PR merged: put dev's commits
#                                   that came after it on top of the new main
#                                   and push dev again
#
# main takes only rebase/squash merges with a linear history, so GitHub
# rewrites dev's commits when the PR merges; --sync is what puts `dev`
# back on top of main afterwards. The PR lists every issue the promoted
# commits name as "(#N)"; close-on-dev.yml already closed them on landing.
set -euo pipefail

worktree_of() {
    git worktree list --porcelain | awk -v ref="refs/heads/$1" '
        /^worktree /{wt=substr($0,10)} $0=="branch " ref {print wt}'
}
dev_wt=$(worktree_of dev)
[ -n "$dev_wt" ] || { echo "no worktree has 'dev' checked out" >&2; exit 2; }
state="$(git rev-parse --git-common-dir)/dev-promoted"
lock="$(git rev-parse --git-common-dir)/dev-land.lock"
cd "$dev_wt"

# No landing while dev is being rebased.
exec 9>"$lock"
flock 9

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "the dev worktree has uncommitted changes" >&2
    exit 1
fi
git fetch -q --prune origin

if [ "${1:-}" = --sync ]; then
    pr=$(gh pr list --head dev --base main --state merged --limit 1 --json number --jq '.[0].number // empty')
    open=$(gh pr list --head dev --base main --state open --json number --jq '.[0].number // empty')
    if [ -n "$open" ]; then
        echo "PR #$open (dev -> main) hasn't merged yet" >&2
        exit 1
    fi
    if [ -f "$state" ]; then
        git rebase -q --onto origin/main "$(cat "$state")" dev
        rm -f "$state"
    else
        git rebase -q origin/main dev
    fi
    git push -q --force-with-lease origin dev:dev
    echo "dev is on main${pr:+ (after #$pr)}: $(git rev-list --count origin/main..dev) commits ahead"
    exit 0
fi

# Bring dev up to date with main first (commits that reached main another
# way are dropped by the rebase), so the PR isn't behind.
git rebase -q origin/main dev
ahead=$(git rev-list --count origin/main..dev)
[ "$ahead" -gt 0 ] || { echo "dev has nothing that main doesn't"; exit 0; }

echo "promoting $ahead commits; running every check first"
scripts/dev-check.sh --all

# Only this script and dev-land.sh push `dev`. The `dev` ruleset lets only
# repo admins push, force-push or delete it, so GitHub keeps it after the
# PR merges.
git push -q --force-with-lease origin dev:dev
git rev-parse dev >"$state"

# `|| true`: commits that name no issue (a "Release X.Y.Z") leave grep
# with nothing, and under pipefail that would end the script here.
issues=$(git log --format=%B origin/main..dev | { grep -oE '\(#[0-9]+\)' || true; } | tr -d '()' | sort -u -t'#' -k2n)
body=$(
    echo "Promotes the \`dev\` integration branch: $ahead changes, each checked locally (\`scripts/dev-check.sh\`) when it landed, and all together before this push (\`--all\`)."
    echo
    git log --reverse --format='- %s' origin/main..dev
    if [ -n "$issues" ]; then
        echo
        for i in $issues; do echo "Closes $i"; done
    fi
)
pr=$(gh pr list --head dev --base main --state open --json number --jq '.[0].number // empty')
if [ -n "$pr" ]; then
    gh pr edit "$pr" --title "Promote dev: $ahead changes" --body "$body" >/dev/null
else
    gh pr create --base main --head dev --title "Promote dev: $ahead changes" --body "$body" >/dev/null
    pr=$(gh pr list --head dev --base main --state open --json number --jq '.[0].number')
fi
gh pr merge "$pr" --auto --rebase >/dev/null
echo "PR #$pr: $(gh pr view "$pr" --json url --jq .url) (auto-merge on). After it merges: scripts/dev-promote.sh --sync"
