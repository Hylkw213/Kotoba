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
#   scripts/release.sh --notes Unreleased  what the next release's notes
#                                       would be (changelog.d/ + Unreleased)
#
# A release:
#   1. sets the version in apps/desktop/package.json (+ package-lock.json),
#      apps/mobile/pubspec.yaml (its build number is Android's version
#      code: release-manifest.py --version-code),
#      apps/mobile/lib/app_info.dart and the bug report template;
#   2. renames CHANGELOG.md's "## Unreleased" to "## <version> (<date>)",
#      starts a new empty Unreleased section above it, puts the entries in
#      changelog.d/ at the top of the new section (the last merged first)
#      and deletes them;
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
# they start, install the APK over the last release's on a phone, then press
# Publish (a published release can't be changed any more). The AUR is a
# separate step afterwards (scripts/release-aur.sh).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

die() { echo "FAIL: $*" >&2; exit 1; }

desktop_version() { node -p 'require("./apps/desktop/package.json").version'; }

trim() { sed -e '/./,$!d' | sed -e :a -e '/^\n*$/{$d;N;ba' -e '}'; }  # drop blank lines at both ends

# The changelog fragments (changelog.d/*.md but its README), one path a line,
# the last merged first: by the time of the commit that added each one, and
# a fragment not committed yet counts as newest. See changelog.d/README.md.
fragments() {
    local f t
    for f in changelog.d/*.md; do
        [ -f "$f" ] && [ "$(basename "$f")" != README.md ] || continue
        t=$(git log -1 --diff-filter=A --format=%ct -- "$f" 2>/dev/null || true)
        printf '%s\t%s\n' "${t:-9999999999}" "$f"
    done | sort -t$'\t' -k1,1nr -k2,2 | cut -f2
}

fragment_text() {  # the fragments' entries, as they go in CHANGELOG.md
    local f
    fragments | while IFS= read -r f; do trim <"$f"; done
}

section() {  # the body of CHANGELOG.md's "## <version>" section
    awk -v v="$1" '
        /^## / { if (found) exit; split($0, a, " "); if (a[2] == v) { found = 1; next } }
        found { print }
    ' CHANGELOG.md | trim
}

notes() {  # print a release's notes; for "Unreleased", the fragments too
    if [ "$1" = Unreleased ]; then
        { fragment_text; section Unreleased; } | trim
    else
        section "$1"
    fi
}

check_versions() {
    local v pub app lock1 lock2 tmpl build want
    v=$(desktop_version)
    lock1=$(node -p 'require("./apps/desktop/package-lock.json").version')
    lock2=$(node -p 'require("./apps/desktop/package-lock.json").packages[""].version')
    pub=$(sed -n 's/^version: *//p' apps/mobile/pubspec.yaml)
    app=$(sed -n "s/^const appVersion = '\(.*\)';/\1/p" apps/mobile/lib/app_info.dart)
    tmpl=$(sed -n 's/.*placeholder: "\([0-9.]*\)".*/\1/p' .github/ISSUE_TEMPLATE/bug_report.yml)
    want="$v+$(scripts/release-manifest.py --version-code "$v")"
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
    build=$(scripts/release-manifest.py --version-code "$v")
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
    local list entries
    list=$(fragments)
    entries=$(mktemp)
    fragment_text >"$entries"
    sed -i "0,/^## Unreleased\$/s//## Unreleased\n\n## $v ($(date +%Y-%m-%d))/" CHANGELOG.md
    if [ -n "$list" ]; then
        # Below the new heading: the fragments, then what was under
        # Unreleased (older, so after them), then a blank line before the
        # next heading.
        awk -v head="## $v (" -v file="$entries" '
            !done && index($0, head) == 1 {
                print; print ""
                while ((getline line < file) > 0) print line
                done = 1; skip = 1; next
            }
            skip && /^$/ { next }
            skip && /^## / { print ""; skip = 0 }
            skip { skip = 0 }
            { print }
        ' CHANGELOG.md >CHANGELOG.md.new
        mv CHANGELOG.md.new CHANGELOG.md
        if [ "${DRY:-0}" -eq 1 ]; then
            # A dry run may have fragments not committed yet, which
            # `git checkout -- .` couldn't bring back: they stay.
            echo "==> copied $(echo "$list" | wc -l) changelog.d/ files into CHANGELOG.md (dry run: the files stay)"
        else
            echo "$list" | xargs rm -f --
            echo "==> moved $(echo "$list" | wc -l) changelog.d/ files into CHANGELOG.md"
        fi
    fi
    rm -f "$entries"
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
    -h|--help|"") sed -n '2,36p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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
[ -n "$(notes "$VERSION")" ] || die "CHANGELOG.md's $VERSION section is empty: add entries in changelog.d/ (see its README.md) or under '## Unreleased' first"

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
    apps/mobile/lib/app_info.dart .github/ISSUE_TEMPLATE/bug_report.yml CHANGELOG.md changelog.d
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
