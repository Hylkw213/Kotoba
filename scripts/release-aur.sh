#!/usr/bin/env bash
# Publishes the AUR package kotoba-audiobooks-bin: the last release step,
# after release-images.sh (GHCR images) and release-app.sh (whose
# Kotoba-<version>-x86_64.tar.gz is attached to the GitHub release v<version>).
#
# Meant to run on arch-server (an Arch box with makepkg and namcap; the
# laptop can't reach GitHub or the AUR). Renders packaging/aur/ (the source
# of truth) into a clone of ssh://aur@aur.archlinux.org/kotoba-audiobooks-bin.git:
# sets pkgver/pkgrel, downloads the release tar.gz and fills in sha256sums,
# writes .SRCINFO, runs namcap on the PKGBUILD, builds the package (in a
# clean chroot when devtools' extra-x86_64-build is installed) and runs
# namcap on it, then shows the diff and asks before pushing.
#
#   ./scripts/release-aur.sh                  # version from apps/desktop/package.json
#   ./scripts/release-aur.sh 0.2.1            # explicit version
#   ./scripts/release-aur.sh --pkgrel 2       # repackage the same version
#   ./scripts/release-aur.sh --dry-run        # everything except the push
#   ./scripts/release-aur.sh --local [TARBALL]
#        # test the packaging without publishing anything: build the package
#        # from a local tar.gz (default apps/desktop/dist/Kotoba-<version>-
#        # x86_64.tar.gz, from `npm run dist`), no download, no AUR clone, no
#        # push, no publish guard. Install the result by hand to try it.
#
# Refuses to run (except --local) while scripts/check-publishable.sh fails:
# nothing goes public until the AGPL dependencies are gone (ADR 0026).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG_SRC="$REPO_ROOT/packaging/aur"
PKGNAME=kotoba-audiobooks-bin
AUR_URL="ssh://aur@aur.archlinux.org/$PKGNAME.git"

VERSION=""
PKGREL=1
DRY_RUN=0
LOCAL=0
LOCAL_TARBALL=""

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        --dry-run) DRY_RUN=1; shift ;;
        --pkgrel) PKGREL="$2"; shift 2 ;;
        --pkgrel=*) PKGREL="${1#*=}"; shift ;;
        --local)
            LOCAL=1; shift
            if [ $# -gt 0 ] && [ "${1#-}" = "$1" ] && [ "${1%.tar.gz}" != "$1" ]; then
                LOCAL_TARBALL="$1"; shift
            fi
            ;;
        -*) echo "FAIL: unknown argument $1 (--help for usage)" >&2; exit 1 ;;
        *) VERSION="$1"; shift ;;
    esac
done

if [ -z "$VERSION" ]; then
    VERSION="$(python3 -c "import json; print(json.load(open('$REPO_ROOT/apps/desktop/package.json'))['version'])")"
fi
case "$PKGREL" in ''|*[!0-9]*) echo "FAIL: --pkgrel must be a positive integer (got '$PKGREL')" >&2; exit 1 ;; esac
TARBALL_NAME="Kotoba-$VERSION-x86_64.tar.gz"

say() { echo "==> $*"; }
die() { echo "FAIL: $*" >&2; exit 1; }

# The publish guard first: if it fails, nothing else matters.
if [ "$LOCAL" -eq 0 ]; then
    say "$PKGNAME $VERSION-$PKGREL  (dry run: $DRY_RUN)"
    "$REPO_ROOT/scripts/check-publishable.sh"
fi

for tool in makepkg git python3; do
    command -v "$tool" >/dev/null || die "$tool not found (this has to run on Arch: sudo pacman -S --needed base-devel git python)"
done
HAVE_NAMCAP=1
if ! command -v namcap >/dev/null; then
    [ "$LOCAL" -eq 1 ] || die "namcap not found: sudo pacman -S namcap"
    HAVE_NAMCAP=0
    echo "WARN: namcap not installed; --local skips the lint (sudo pacman -S namcap)" >&2
fi

if [ "$LOCAL" -eq 1 ]; then
    say "local test build of $PKGNAME $VERSION-$PKGREL (nothing is downloaded or published)"
    LOCAL_TARBALL="${LOCAL_TARBALL:-$REPO_ROOT/apps/desktop/dist/$TARBALL_NAME}"
    [ -f "$LOCAL_TARBALL" ] || die "$LOCAL_TARBALL not found (cd apps/desktop && npm run dist)"
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/kotoba-aur.XXXXXX")"
SRCDEST="$WORK/sources"   # downloads land here, never in the AUR repo
mkdir -p "$SRCDEST"
export SRCDEST
say "working in $WORK"

if [ "$LOCAL" -eq 1 ]; then
    PKGDIR_GIT="$WORK/$PKGNAME"
    mkdir -p "$PKGDIR_GIT"
    # makepkg uses a source file already in SRCDEST instead of downloading it.
    cp "$LOCAL_TARBALL" "$SRCDEST/$TARBALL_NAME"
else
    PKGDIR_GIT="$WORK/$PKGNAME"
    say "cloning $AUR_URL"
    git clone --quiet "$AUR_URL" "$PKGDIR_GIT" \
        || die "can't clone $AUR_URL (is your SSH key on your AUR account? https://wiki.archlinux.org/title/AUR_submission_guidelines#Authentication)"
fi

# --- render ------------------------------------------------------------------
cp "$PKG_SRC/PKGBUILD" "$PKG_SRC/$PKGNAME.install" "$PKG_SRC/kotoba-audiobooks.desktop" "$PKGDIR_GIT/"
sed -i -e "s/^pkgver=.*/pkgver=$VERSION/" -e "s/^pkgrel=.*/pkgrel=$PKGREL/" "$PKGDIR_GIT/PKGBUILD"

cd "$PKGDIR_GIT"
say "computing sha256sums (downloads the release tar.gz unless it's already in $SRCDEST)"
# makepkg -g picks the algorithm from the PKGBUILD's existing sha256sums array.
SUMS="$(makepkg -g 2>"$WORK/makepkg-g.log")" || {
    cat "$WORK/makepkg-g.log" >&2
    die "makepkg -g failed; is $TARBALL_NAME attached to the GitHub release v$VERSION?"
}
SUMS="$SUMS" python3 - PKGBUILD <<'EOF'
import os, re, sys
path = sys.argv[1]
text = open(path).read()
# makepkg -g prints one array per source array (sha256sums=(...),
# sha256sums_x86_64=(...)); replace each same-named array in the PKGBUILD,
# comments around them kept.
blocks = {m.group(1): m.group(0) for m in re.finditer(r"^(sha256sums\w*)=\([^)]*\)", os.environ["SUMS"], flags=re.M)}
if not blocks:
    sys.exit("FAIL: makepkg -g printed no sha256sums arrays")
for name, block in blocks.items():
    text, n = re.subn(rf"^{name}=\([^)]*\)", lambda _m: block, text, count=1, flags=re.M)
    if n != 1:
        sys.exit(f"FAIL: no {name}=(...) array in the PKGBUILD to fill in")
open(path, "w").write(text)
EOF
if grep -qE "SKIP|RENDERED-BY" PKGBUILD; then
    die "rendered PKGBUILD still has a SKIP/placeholder checksum"
fi
makepkg --verifysource >/dev/null || die "the rendered PKGBUILD's checksums don't verify"
makepkg --printsrcinfo > .SRCINFO
say "rendered PKGBUILD:"
grep -E "^(pkgver|pkgrel|source\w*|sha256sums\w*)=|^ +'[0-9a-f]{64}'" PKGBUILD | sed 's/^/    /'

# --- lint + test build ---------------------------------------------------------
if [ "$HAVE_NAMCAP" -eq 1 ]; then
    say "namcap PKGBUILD"
    namcap PKGBUILD || true
fi

BUILD="$WORK/build"
mkdir -p "$BUILD"
cp PKGBUILD "$PKGNAME.install" kotoba-audiobooks.desktop "$BUILD/"
cd "$BUILD"
if [ "$LOCAL" -eq 0 ] && command -v extra-x86_64-build >/dev/null; then
    say "building in a clean chroot (extra-x86_64-build; asks for sudo)"
    cp "$SRCDEST/$TARBALL_NAME" .
    extra-x86_64-build
else
    [ "$LOCAL" -eq 0 ] && echo "WARN: devtools not installed, so this is a plain makepkg build, not a clean chroot (sudo pacman -S devtools)" >&2
    say "building with makepkg"
    PKGDEST="$BUILD" makepkg -f --nodeps --noconfirm
fi
PKGFILE="$(find "$BUILD" -maxdepth 1 -name "$PKGNAME-$VERSION-$PKGREL-x86_64.pkg.tar.*" ! -name '*.sig' | head -n1)"
[ -n "$PKGFILE" ] || die "the build didn't produce a $PKGNAME-$VERSION-$PKGREL package"
if [ "$HAVE_NAMCAP" -eq 1 ]; then
    say "namcap $(basename "$PKGFILE")"
    namcap "$PKGFILE" || true
fi
say "built $PKGFILE"

if [ "$LOCAL" -eq 1 ]; then
    say "local test done; nothing was published. Rendered AUR files: $PKGDIR_GIT"
    say "to try it: sudo pacman -U $PKGFILE"
    exit 0
fi

# --- publish -------------------------------------------------------------------
cd "$PKGDIR_GIT"
# A brand-new AUR repo clones empty; the AUR only accepts the master branch.
git rev-parse --verify --quiet HEAD >/dev/null || git symbolic-ref HEAD refs/heads/master
git add PKGBUILD .SRCINFO "$PKGNAME.install" kotoba-audiobooks.desktop
if git diff --cached --quiet; then
    say "AUR repo already matches $VERSION-$PKGREL; nothing to push"
    exit 0
fi
say "changes for the AUR:"
git --no-pager diff --cached --stat
git --no-pager diff --cached -- PKGBUILD .SRCINFO "$PKGNAME.install" kotoba-audiobooks.desktop

if [ "$DRY_RUN" -eq 1 ]; then
    say "--dry-run: not committing or pushing. Rendered repo: $PKGDIR_GIT"
    exit 0
fi

read -r -p "Push $PKGNAME $VERSION-$PKGREL to the AUR (public)? [y/N] " answer
case "$answer" in
    y|Y|yes|YES) ;;
    *) say "not pushed. Rendered repo: $PKGDIR_GIT"; exit 1 ;;
esac
git commit --quiet -m "Update to $VERSION-$PKGREL"
git push origin HEAD:master
say "done: https://aur.archlinux.org/packages/$PKGNAME"
