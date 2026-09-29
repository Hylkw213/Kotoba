#!/usr/bin/env bash
# Regenerates build/icon.png (512x512, the app icon electron-builder packages
# into the AppImage/deb/pacman and the .desktop entry) from build/icon.svg.
#
# Kept here so the icon is reproducible without a design tool: it's a plain
# SVG (dark rounded square, splash.html's colors, the kanji for "word/language"
# -- 言, as in "kotoba" -- with a small waveform nod to the app being audio)
# rasterized with rsvg-convert, which the box already has (ImageMagick's SVG
# delegate). Needs the Noto Sans CJK fonts (also already on this box) for the
# glyph to render; on a box without them, install fonts-noto-cjk first.
#
#   ./build/generate-icon.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if command -v rsvg-convert >/dev/null; then
    rsvg-convert --width 512 --height 512 -o "$HERE/icon.png" "$HERE/icon.svg"
elif command -v magick >/dev/null; then
    magick -background none -density 384 "$HERE/icon.svg" -resize 512x512 "$HERE/icon.png"
else
    echo "FAIL: need rsvg-convert or ImageMagick (magick) to rasterize build/icon.svg" >&2
    exit 1
fi

echo "wrote $HERE/icon.png"
