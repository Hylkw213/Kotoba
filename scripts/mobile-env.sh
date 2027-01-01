# For the phone app's recipes and scripts; source it from the repo's root.
#
# Keeps what Flutter and Gradle download in the repo's own .scratch/ (ignored
# by git), not in the home folder. All worktrees share the main checkout's, so
# it is downloaded once. A PUB_CACHE or GRADLE_USER_HOME that is already set is
# left alone. Also finds Flutter through FLUTTER_ROOT when it isn't on the PATH.
# shellcheck shell=sh
_git_dir=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || _git_dir=$PWD/.git
_scratch=$(dirname "$_git_dir")/.scratch
export PUB_CACHE="${PUB_CACHE:-$_scratch/pub-cache}"
export GRADLE_USER_HOME="${GRADLE_USER_HOME:-$_scratch/gradle}"
if ! command -v flutter >/dev/null && [ -x "${FLUTTER_ROOT:-}/bin/flutter" ]; then
  export PATH="$FLUTTER_ROOT/bin:$PATH"
fi
unset _git_dir _scratch
