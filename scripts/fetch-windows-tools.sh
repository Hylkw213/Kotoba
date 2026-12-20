#!/usr/bin/env bash
# Puts the programs Kotoba runs as subprocesses -- ffmpeg, espeak-ng and
# tesseract with English data -- into <out>, for the Windows installer, so
# Windows users don't have to install them with winget (ADR 0037):
#
#   <out>/ffmpeg/      ffmpeg.exe, ffprobe.exe + their DLLs (LGPL build)
#   <out>/espeak-ng/   espeak-ng.exe, libespeak-ng.dll, espeak-ng-data/ and
#                      the C++ runtime DLLs it needs
#   <out>/tesseract/   tesseract.exe + the DLLs it needs, tessdata/
#   <out>/vcruntime/   Microsoft's C++ runtime DLLs (msvcp140.dll, vcomp140.dll,
#                      ...) for the Python runtime, from vc_redist: torch needs
#                      them and a fresh Windows doesn't have them
#                      (apps/desktop/src/runtime.js, installVcRuntime)
#   <out>/README.txt   versions, sources and licenses
#
#   ./scripts/fetch-windows-tools.sh <out>
#
# Run by assemble-desktop-resources.sh --windows. The app puts these
# folders first on the api/engine PATH and sets ESPEAK_DATA_PATH and
# TESSDATA_PREFIX (apps/desktop/src/hostdeps.js, bundledTools).
#
# Every download is pinned by URL and sha256 and cached in
# ${XDG_CACHE_HOME:-~/.cache}/kotoba-build/. Needs msiextract (msitools),
# 7z (7zip / p7zip-full: it unpacks the tesseract NSIS installer), unzip,
# cabextract (vc_redist's cabinets, scripts/extract-vcredist.py) and uv
# (for scripts/pe-dll-closure.py).
#
# Bumping a version: change the URL and sha256 together (sha256sum of the
# downloaded file). ffmpeg comes from BtbN's builds; pick a month-end
# `autobuild-YYYY-MM-DD-*` release -- BtbN deletes the daily ones after a
# few weeks but keeps the month-end ones for about two years.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# ffmpeg 8.1, LGPL shared build (libopus, libmp3lame, native aac: what the
# api's encoders use). LGPL, not GPL: see THIRD_PARTY_NOTICES.md.
FFMPEG_URL="https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n8.1.3-1018-g945159fc5b-win64-lgpl-shared-8.1.zip"
FFMPEG_SHA256=ee25bbe9f737686b2184ff119cada3f3db3371e73d9a5839c63feaee84537d4e
# espeak-ng 1.52.0, the version Linux gets (engines/kokoro/espeak_cli.py).
ESPEAK_URL="https://github.com/espeak-ng/espeak-ng/releases/download/1.52.0/espeak-ng.msi"
ESPEAK_SHA256=7f673c709ea5dd579d3b5ebb98688cc575328a6ab7438d2bc405b88cedaeafb9
# tesseract 5.4.0, UB Mannheim's Windows build (the one winget installs).
TESSERACT_URL="https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe"
TESSERACT_SHA256=c885fff6998e0608ba4bb8ab51436e1c6775c2bafc2559a19b423e18678b60c9
# Its data for the other languages a voice model speaks (the installer only
# has English): textpipe picks one per book (ocr_language.py). ~60 MB.
TESSDATA_URL="https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0"
TESSDATA_SHA256=(
    ces:934bcaf97ef3348413263331131c9fa7f55f30db333c711929c124fb635f7e1b
    dan:acb1fd074487a31d1294fcdfd7d7c673467ffd8aeacb2ccd61ebcbf04eb4e2fa
    deu:19d219bbb6672c869d20a9636c6816a81eb9a71796cb93ebe0cb1530e2cdb22d
    fin:61a04cd62b507c3d9ae0e1cda399e6715ebf49dea9df47897c8acdcd3bd3e13c
    fra:ced037562e8c80c13122dece28dd477d399af80911a28791a66a63ac1e3445ca
    hin:4c73ffc59d497c186b19d1e90f5d721d678ea6b2e277b719bee4e2af12271825
    ita:b8f89e1e785118dac4d51ae042c029a64edb5c3ee42ef73027a6d412748d8827
    kor:6b85e11d9bbf07863b97b3523b1b112844c43e713df8b66418a081fd1060b3b2
    nld:ced0e5e046a84c908a6aa7accbef9a232c4a5d9a8276691b81c6ee64d02963f6
    nor:0451eb4f8049ae78196806bf878a389a2f40f1386fe038568cf4441226ba6ef2
    pol:c4476cdbc0e33d898d32345122b7be1cbf85ace15f920f06c7714756e1ef79b2
    por:c4932b937207a9514b7514d518b931a99938c02a28a5a5a553f8599ed58b7deb
    ron:9adfde6b51ba4b97efd10ea37c3070fd3fc2bad7815e81f5c3c198cd96216cc9
    rus:e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225
    spa:6f2e04d02774a18f01bed44b1111f2cd7f3ba7ac9dc4373cd3f898a40ea6b464
    swa:395439d1ec308535066cbaea9b15e0e4cc81f8609170af76ab7e7e8d3ec42f3e
    swe:f7304988d41f833efebcc2d529df54b1903ecebbc3da1faabd19a0fddd4fe586
    tur:7393381111e1152420fc4092cb44eef4237580d21b92bf30d7d221aad192c6b7
    ukr:d59e53e2bded32f4445f124b4b00240fcac7e8044c003ab822ccb94f0b3db59b
)

# Microsoft Visual C++ 2015-2022 runtime 14.44.35211, as aka.ms/vs/17/release/
# vc_redist.x64.exe redirected to on 2026-12-05 (bump: follow that
# redirect, take the new URL and its sha256 together).
VCREDIST_URL="https://download.visualstudio.microsoft.com/download/pr/e9604e21-4b79-4096-a4b3-1b63d4b55b4d/CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B/VC_redist.x64.exe"
VCREDIST_SHA256=cc0ff0eb1dc3f5188ae6300faef32bf5beeba4bdd6e8e445a9184072096b713b

OUT="${1:?usage: $0 <out dir>}"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/kotoba-build"

SEVENZ="$(command -v 7z || command -v 7zz || true)"
for tool in msiextract unzip cabextract uv; do
    command -v "$tool" >/dev/null || { echo "FAIL: $tool isn't installed (Arch: pacman -S msitools 7zip unzip cabextract; Debian/Ubuntu: apt install msitools p7zip-full unzip cabextract)" >&2; exit 1; }
done
[ -n "$SEVENZ" ] || { echo "FAIL: 7z isn't installed (Arch: pacman -S 7zip; Debian/Ubuntu: apt install p7zip-full)" >&2; exit 1; }

# fetch <url> <sha256> -> prints the cached file's path. A cached file
# with the wrong checksum is downloaded again; a fresh download with the
# wrong checksum is an error.
fetch() {
    local url="$1" sum="$2" file
    file="$CACHE/$(basename "$url")"
    mkdir -p "$CACHE"
    if ! { [ -f "$file" ] && echo "$sum  $file" | sha256sum -c --quiet - >/dev/null 2>&1; }; then
        echo "    downloading $(basename "$url")" >&2
        curl -fsSL "$url" -o "$file.part"
        echo "$sum  $file.part" | sha256sum -c --quiet - || { echo "FAIL: checksum mismatch for $url" >&2; exit 1; }
        mv "$file.part" "$file"
    fi
    echo "$file"
}

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
rm -rf "$OUT"
mkdir -p "$OUT/ffmpeg" "$OUT/espeak-ng" "$OUT/tesseract/tessdata"

echo "==> ffmpeg"
zip="$(fetch "$FFMPEG_URL" "$FFMPEG_SHA256")"
unzip -q "$zip" -d "$tmp/ffmpeg"
bin="$(echo "$tmp"/ffmpeg/*/bin)"
# Not ffplay.exe (a player; 19 MB). Every DLL in bin/ is ffmpeg's own.
cp "$bin/ffmpeg.exe" "$bin/ffprobe.exe" "$bin"/*.dll "$OUT/ffmpeg/"
cp "$tmp"/ffmpeg/*/LICENSE.txt "$OUT/ffmpeg/LICENSE.txt"

echo "==> espeak-ng"
msi="$(fetch "$ESPEAK_URL" "$ESPEAK_SHA256")"
msiextract -C "$tmp/espeak" "$msi" >/dev/null
src="$tmp/espeak/eSpeak NG"
cp "$src/espeak-ng.exe" "$src/libespeak-ng.dll" "$OUT/espeak-ng/"
cp -r "$src/espeak-ng-data" "$OUT/espeak-ng/"

echo "==> tesseract"
exe="$(fetch "$TESSERACT_URL" "$TESSERACT_SHA256")"
"$SEVENZ" x -y -o"$tmp/tess" "$exe" >/dev/null
# Only tesseract.exe and what it loads: the installer also ships the
# training tools and a GTK/pango stack for them (~240 MB in all).
cp "$tmp/tess/tesseract.exe" "$OUT/tesseract/"
uv run -q --python 3.12 --with pefile==2024.8.26 python -I "$REPO_ROOT/scripts/pe-dll-closure.py" "$tmp/tess" tesseract.exe |
    while read -r dll; do cp "$tmp/tess/$dll" "$OUT/tesseract/"; done
[ -f "$OUT/tesseract/libtesseract-5.dll" ] || { echo "FAIL: tesseract's DLLs weren't found (did the installer layout change?)" >&2; exit 1; }
# English and osd (script detection), the other languages, and the configs
# `tsv` output needs.
cp "$tmp/tess/tessdata/eng.traineddata" "$tmp/tess/tessdata/osd.traineddata" "$OUT/tesseract/tessdata/"
for entry in "${TESSDATA_SHA256[@]}"; do
    data="$(fetch "$TESSDATA_URL/${entry%%:*}.traineddata" "${entry#*:}")"
    cp "$data" "$OUT/tesseract/tessdata/"
done
cp -r "$tmp/tess/tessdata/configs" "$tmp/tess/tessdata/tessconfigs" "$OUT/tesseract/tessdata/"
cp "$tmp/tess/doc/LICENSE" "$OUT/tesseract/LICENSE.txt"

echo "==> Visual C++ runtime"
redist="$(fetch "$VCREDIST_URL" "$VCREDIST_SHA256")"
python3 -I "$REPO_ROOT/scripts/extract-vcredist.py" "$redist" "$OUT/vcruntime" >/dev/null
# espeak-ng is built with MSVC too, and Windows looks for its DLLs next to the
# .exe: without them it doesn't start on a fresh Windows, and then only English
# words from the dictionary are spoken.
cp "$OUT/vcruntime"/*.dll "$OUT/espeak-ng"/*.dll "$OUT/espeak-ng/espeak-ng.exe" "$tmp/espeak/"
uv run -q --python 3.12 --with pefile==2024.8.26 python -I "$REPO_ROOT/scripts/pe-dll-closure.py" "$tmp/espeak" espeak-ng.exe |
    while read -r dll; do cp "$tmp/espeak/$dll" "$OUT/espeak-ng/"; done
[ -f "$OUT/espeak-ng/msvcp140.dll" ] || { echo "FAIL: espeak-ng's C++ runtime DLLs weren't found" >&2; exit 1; }

cat > "$OUT/README.txt" <<EOF
Programs Kotoba runs as separate processes on Windows. Each is an
unmodified upstream build, invoked only as a command-line program; see
THIRD_PARTY_NOTICES.md (next to Kotoba.exe's resources) for licenses and
where to get their source code.

ffmpeg     $(basename "$FFMPEG_URL")
           $FFMPEG_URL
           LGPL-2.1-or-later (ffmpeg/LICENSE.txt); source: https://git.ffmpeg.org/ffmpeg.git
           and https://github.com/BtbN/FFmpeg-Builds (build scripts)
espeak-ng  1.52.0, $ESPEAK_URL
           GPL-3.0-or-later; source: https://github.com/espeak-ng/espeak-ng/archive/refs/tags/1.52.0.tar.gz
tesseract  5.4.0.20240606, $TESSERACT_URL
           Apache-2.0 (tesseract/LICENSE.txt); source: https://github.com/tesseract-ocr/tesseract
           (Windows build: https://github.com/UB-Mannheim/tesseract);
           language data: https://github.com/tesseract-ocr/tessdata_fast 4.1.0
vcruntime  Microsoft Visual C++ 2015-2022 runtime 14.44.35211 (x64), from
           $VCREDIST_URL
           Microsoft's redistributable files (Visual Studio license terms,
           "Distributable Code"); copied next to espeak-ng and Kotoba's Python, not
           installed system-wide
EOF

echo "==> windows tools in $OUT ($(du -sh "$OUT" | cut -f1))"
