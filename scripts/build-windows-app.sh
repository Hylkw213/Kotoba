#!/usr/bin/env bash
# Builds the Windows installer (ADR 0037) on Linux:
#   apps/desktop/dist/Kotoba-<version>-windows-x64-setup.exe
# electron-builder runs wine to stamp the icon/version into Kotoba.exe and
# runs NSIS itself, so this needs `wine` on PATH and network (electron's
# Windows zip, NSIS, uv.exe, and the bundled ffmpeg/espeak-ng/tesseract)
# the first time. Bundling those needs msiextract, 7z and cabextract as
# well (scripts/fetch-windows-tools.sh; Arch: pacman -S msitools 7zip
# cabextract).
#
#   ./scripts/build-windows-app.sh
#
# Like scripts/release-app.sh (the Linux packages) it first checks the
# runtime lock files are current and publishable. CI runs it in
# .github/workflows/package.yml (job `windows`). The installer it makes is
# unsigned; CI has a release's installer signed afterwards, once that is set
# up (docs/windows-desktop-plan.md, "Code signing").
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
command -v wine >/dev/null || { echo "FAIL: wine isn't installed (electron-builder needs it for the .exe resources)" >&2; exit 1; }

"$REPO_ROOT/scripts/lock-desktop-runtime.sh" --check
"$REPO_ROOT/scripts/check-publishable.sh"
"$REPO_ROOT/scripts/assemble-desktop-resources.sh" --windows
cd "$REPO_ROOT/apps/desktop"
npm ci
npm run dist:win
ls -l dist/*-windows-x64-setup.exe
