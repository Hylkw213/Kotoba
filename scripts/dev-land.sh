#!/usr/bin/env bash
# Put a finished branch onto the local `dev` integration branch, as one
# commit, after the local checks for what it changed pass.
#
#   scripts/dev-land.sh BRANCH [-m "Title (#issue)"] [--keep]
#
# - Works in the `dev` worktree (git worktree add ../Kotoba-dev dev), never
#   in the branch's own one. One land at a time (a lock in the git dir), so
#   sessions landing at once wait for each other instead of racing.
# - Takes what BRANCH changed since it forked from `dev` (so a branch made
#   off an older `dev`, or off main, still lands just its own change) and
#   applies it on top of `dev` with a three-way merge.
# - Runs scripts/dev-check.sh for the changed files. If anything conflicts
#   or fails, `dev` is left exactly as it was.
# - Pushes `dev` to GitHub afterwards (a fast-forward), except while a
#   dev -> main PR is open: then the commit stays local and
#   scripts/dev-promote.sh --sync pushes it after the PR merges, so a land
#   never slips into a promote. `dev` is protected on GitHub: only repo
#   admins can push it, and PRs into main must come from it.
# - The commit message is -m, or BRANCH's own message when it has one
#   commit. Name the issue as "(#N)": .github/workflows/close-on-dev.yml
#   closes it once `dev` is pushed.
# - Then clears away the branch, its worktree and its preview in the hub
#   (scripts/hub/land-cleanup.mjs says what it keeps). --keep leaves them.
set -euo pipefail

branch=""
msg=""
keep=""
while [ $# -gt 0 ]; do
    case "$1" in
        -m) msg="$2"; shift 2 ;;
        --keep) keep=1; shift ;;
        -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
        *) branch="$1"; shift ;;
    esac
done
[ -n "$branch" ] || { echo "usage: $0 BRANCH [-m MESSAGE] [--keep]" >&2; exit 2; }
git rev-parse -q --verify "refs/heads/$branch" >/dev/null || { echo "no local branch '$branch'" >&2; exit 2; }
[ "$branch" != dev ] || { echo "can't land dev onto itself" >&2; exit 2; }

worktree_of() {
    git worktree list --porcelain | awk -v ref="refs/heads/$1" '
        /^worktree /{wt=substr($0,10)} $0=="branch " ref {print wt}'
}

dev_wt=$(worktree_of dev)
[ -n "$dev_wt" ] || { echo "no worktree has 'dev' checked out: git worktree add ../Kotoba-dev dev" >&2; exit 2; }

# The branch's own worktree must have everything committed.
br_wt=$(worktree_of "$branch")
if [ -n "$br_wt" ] && [ -n "$(git -C "$br_wt" status --porcelain --untracked-files=no)" ]; then
    echo "$branch has uncommitted changes in $br_wt: commit them first" >&2
    exit 1
fi

lock="$(git rev-parse --git-common-dir)/dev-land.lock"
exec 9>"$lock"
if ! flock -n 9; then
    echo "another land is running; waiting for it..."
    flock 9
fi

cd "$dev_wt"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "the dev worktree ($dev_wt) has uncommitted changes; nothing was landed" >&2
    exit 1
fi

# What lands is the branch as it is now, whatever is committed on it meanwhile.
tip=$(git rev-parse "refs/heads/$branch")
base=$(git merge-base --fork-point dev "$tip" 2>/dev/null || git merge-base dev "$tip")
if git diff --quiet "$base" "$tip"; then
    echo "$branch changes nothing since it forked from dev" >&2
    exit 1
fi

if [ -z "$msg" ]; then
    n=$(git rev-list --count "$base..$tip")
    if [ "$n" = 1 ]; then
        msg=$(git log -1 --format=%B "$tip")
    else
        echo "$branch has $n commits: give the landed commit's message with -m \"Title (#issue)\"" >&2
        git log --format='  %h %s' "$base..$tip" >&2
        exit 2
    fi
fi

undo() { git reset -q --hard HEAD; }
if ! git diff --binary "$base" "$tip" | git apply --3way --index --whitespace=nowarn; then
    undo
    echo "$branch doesn't apply cleanly on dev. In its worktree: git rebase dev, fix the conflicts, then land again." >&2
    exit 1
fi

mapfile -t files < <(git diff --cached --name-only)
echo "landing $branch on dev: ${#files[@]} files"
if ! scripts/dev-check.sh "${files[@]}"; then
    undo
    echo "checks failed; dev is unchanged. Fix it on $branch (git rebase dev first) and land again." >&2
    exit 1
fi

git commit -q -m "$msg"
echo "landed: $(git log -1 --format='%h %s')"
if [ -f "$(git rev-parse --git-common-dir)/dev-promoted" ]; then
    echo "a dev -> main PR is open: not pushed; scripts/dev-promote.sh --sync pushes it after that PR merges"
elif ! git push -q origin dev:dev; then
    echo "landed locally, but pushing dev to GitHub failed; ask the maintainer" >&2
    exit 1
fi

# It is on dev: whatever happens here doesn't undo that.
if [ -z "$keep" ]; then
    node scripts/hub/land-cleanup.mjs "$branch" "$tip" "$base" || echo "couldn't clean up after $branch; the land itself is fine" >&2
fi
