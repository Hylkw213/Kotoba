#!/usr/bin/env bash
# Cuts a Kotoba release. The packages themselves are built by CI
# (.github/workflows/package.yml) from the tag this pushes.
#
#   scripts/release.sh 0.2.0            bump, check, PR, merge, tag, push
#   scripts/release.sh patch|minor|major  the same, with the next version
#                                       worked out from the current one
#                                       (0.1.0 -> 0.1.1 | 0.2.0 | 1.0.0)
#   scripts/release.sh 0.2.0 --dry-run  everything except commit/tag/push
#   scripts/release.sh --check-versions exit 1 if the app versions disagree
#   scripts/release.sh --notes 0.2.0    print CHANGELOG.md's 0.2.0 section
#
# A release:
#   1. sets the version in apps/desktop/package.json (+ package-lock.json),
#      apps/mobile/pubspec.yaml (build number x*10000+y*100+z),
#      apps/mobile/lib/app_info.dart and the bug report template;
#   2. renames CHANGELOG.md's "## Unreleased" to "## <version> (<date>)"
#      and starts a new empty Unreleased section above it;
#   3. checks the desktop runtime lock files (scripts/lock-desktop-runtime.sh
#      --check) and the versions;
#   4. commits "Release <version>" on a release/v<version> branch and opens
#      a PR for it (main is protected: every change goes through a PR with
#      green CI), asks first;
#   5. waits for CI, squash-merges the PR, then tags the merged commit on
#      main v<version> and pushes the tag. If you stop it while it waits,
#      merge the PR yourself and finish with: scripts/release.sh --tag <version>
# CI then builds the Linux packages, the Windows installer and the APK and
# creates a DRAFT GitHub release with the CHANGELOG section as its notes.
# Download the AppImage and the Windows installer from the draft, check
# they start, then press Publish. The AUR is a separate step afterwards
# (scripts/release-aur.sh).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

die() { echo "FAIL: $*" >&2; exit 1; }

desktop_version() { node -p 'require("./apps/desktop/package.json").version'; }

notes() {  # print the body of CHANGELOG.md's "## <version>" section
    awk -v v="$1" '
        /^## / { if (found) exit; split($0, a, " "); if (a[2] == v) { found = 1; next } }
        found { print }
    ' CHANGELOG.md | sed -e '/./,$!d' | sed -e :a -e '/^\n*$/{$d;N;ba' -e '}'
}

check_versions() {
    local v pub app lock1 lock2 tmpl build want
    v=$(desktop_version)
    lock1=$(node -p 'require("./apps/desktop/package-lock.json").version')
    lock2=$(node -p 'require("./apps/desktop/package-lock.json").packages[""].version')
    pub=$(sed -n 's/^version: *//p' apps/mobile/pubspec.yaml)
    app=$(sed -n "s/^const appVersion = '\(.*\)';/\1/p" apps/mobile/lib/app_info.dart)
    tmpl=$(sed -n 's/.*placeholder: "\([0-9.]*\)".*/\1/p' .github/ISSUE_TEMPLATE/bug_report.yml)
    IFS=. read -r x y z <<<"$v"
    want="$v+$((x * 10000 + y * 100 + z))"
    local bad=0
    [ "$lock1" = "$v" ] && [ "$lock2" = "$v" ] || { echo "package-lock.json says $lock1/$lock2, package.json $v" >&2; bad=1; }
    [ "$pub" = "$want" ] || { echo "pubspec.yaml says $pub, expected $want" >&2; bad=1; }
    [ "$app" = "$v" ] || { echo "app_info.dart says $app, expected $v" >&2; bad=1; }
    [ "$tmpl" = "$v" ] || { echo "bug_report.yml placeholder says $tmpl, expected $v" >&2; bad=1; }
    [ "$bad" -eq 0 ] || die "versions disagree (scripts/release.sh <version> sets them all)"
    echo "==> versions agree: $v"
}

set_version() {
    local v=$1 build
    IFS=. read -r x y z <<<"$v"
    build=$((x * 10000 + y * 100 + z))
    (cd apps/desktop && npm version "$v" --no-git-tag-version --allow-same-version >/dev/null)
    sed -i "s/^version: .*/version: $v+$build/" apps/mobile/pubspec.yaml
    sed -i "s/^const appVersion = '.*';/const appVersion = '$v';/" apps/mobile/lib/app_info.dart
    sed -i "s/\(placeholder: \"\)[0-9.]*\"/\1$v\"/" .github/ISSUE_TEMPLATE/bug_report.yml
}

changelog() {  # Unreleased -> "<version> (<date>)", new empty Unreleased on top
    local v=$1
    if grep -q "^## $v " CHANGELOG.md || grep -qx "## $v" CHANGELOG.md; then
        echo "==> CHANGELOG.md already has a $v section"
        return
    fi
    grep -qx '## Unreleased' CHANGELOG.md || die "CHANGELOG.md has no '## Unreleased' section to release"
    sed -i "0,/^## Unreleased\$/s//## Unreleased\n\n## $v ($(date +%Y-%m-%d))/" CHANGELOG.md
}

tag_release() {  # tag the merged "Release <version>" commit on origin/main and push the tag
    local v=$1 sha
    git fetch -q origin main
    sha=$(git log origin/main --format=%H -E --grep="^Release $v( \(#[0-9]+\))?\$" -n 1)
    [ -n "$sha" ] || die "no 'Release $v' commit on origin/main yet: merge the release PR first"
    ! git rev-parse -q --verify "refs/tags/v$v" >/dev/null || die "tag v$v already exists"
    git tag -a "v$v" -m "Kotoba $v" "$sha"
    git push origin "v$v"
    if [ "$(git branch --show-current)" = main ] && [ -z "$(git status --porcelain)" ]; then
        git merge -q --ff-only origin/main || true
    fi
    echo "==> tagged $sha v$v and pushed. CI builds the packages into a draft release:"
    echo "    https://github.com/$(gh repo view --json nameWithOwner -q .nameWithOwner 2>/dev/null || echo '<repo>')/releases"
}

case "${1:-}" in
    -h|--help|"") sed -n '2,31p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    --check-versions) check_versions; exit 0 ;;
    --notes) [ -n "${2:-}" ] || die "--notes needs a version"; notes "$2"; exit 0 ;;
    --tag) [ -n "${2:-}" ] || die "--tag needs a version"; tag_release "$2"; exit 0 ;;
esac

VERSION=$1
case "$VERSION" in
    major|minor|patch)
        IFS=. read -r x y z <<<"$(desktop_version)"
        case "$VERSION" in
            major) VERSION="$((x + 1)).0.0" ;;
            minor) VERSION="$x.$((y + 1)).0" ;;
            patch) VERSION="$x.$y.$((z + 1))" ;;
        esac
        echo "==> next version: $VERSION"
        ;;
esac
DRY=0; [ "${2:-}" = "--dry-run" ] && DRY=1
[[ $VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version must be X.Y.Z, got $VERSION"

if [ "$DRY" -eq 0 ]; then
    [ "$(git branch --show-current)" = main ] || die "release from main"
    [ -z "$(git status --porcelain)" ] || die "working tree not clean"
    git fetch -q origin main
    [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || die "main is not in sync with origin/main"
    ! git rev-parse -q --verify "refs/tags/v$VERSION" >/dev/null || die "tag v$VERSION already exists"
fi

echo "==> setting version $VERSION"
set_version "$VERSION"
changelog "$VERSION"
check_versions
[ -n "$(notes "$VERSION")" ] || die "CHANGELOG.md's $VERSION section is empty: write the release notes under '## Unreleased' first"

echo "==> checking the desktop runtime lock files"
scripts/lock-desktop-runtime.sh --check

echo
echo "==> release notes for $VERSION:"
notes "$VERSION" | sed 's/^/    /'
echo

if [ "$DRY" -eq 1 ]; then
    echo "==> dry run: not committing. Undo with: git checkout -- ."
    exit 0
fi

read -rp "Commit, push release/v$VERSION and open a PR for it? [y/N] " ok
[ "$ok" = y ] || [ "$ok" = Y ] || { echo "Nothing committed. Undo with: git checkout -- ."; exit 1; }
BRANCH="release/v$VERSION"
git switch -q -c "$BRANCH"
git add -A apps/desktop/package.json apps/desktop/package-lock.json apps/mobile/pubspec.yaml \
    apps/mobile/lib/app_info.dart .github/ISSUE_TEMPLATE/bug_report.yml CHANGELOG.md
git commit -q -m "Release $VERSION"
git push -q -u origin "$BRANCH"
gh pr create --base main --head "$BRANCH" --title "Release $VERSION" \
    --body "$(printf 'Release %s. After merge, `scripts/release.sh` tags the merged commit v%s.\n\n%s' "$VERSION" "$VERSION" "$(notes "$VERSION")")"
git switch -q main

echo "==> waiting for CI on the release PR (Ctrl-C to stop; finish later with: scripts/release.sh --tag $VERSION)"
sleep 10
gh pr checks "$BRANCH" --watch --fail-fast || die "CI failed on the release PR: fix it on $BRANCH, merge, then scripts/release.sh --tag $VERSION"
# --admin: main needs the maintainer's approval, and GitHub doesn't let
# you approve your own PR; running this script is that approval. The
# CI checks can't be bypassed (that ruleset has no bypass).
gh pr merge "$BRANCH" --squash --delete-branch --admin --subject "Release $VERSION"
tag_release "$VERSION"
