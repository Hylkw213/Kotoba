#!/usr/bin/env bash
# Regenerates the legacy (pre-API-26) launcher PNGs from tool/ic_launcher.svg.
# The adaptive icon itself is vector (android/app/src/main/res/drawable/
# ic_launcher_foreground.xml + the ic_launcher_background color).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RES="$HERE/../android/app/src/main/res"
for d in mdpi:48 hdpi:72 xhdpi:96 xxhdpi:144 xxxhdpi:192; do
  magick -background none -density 600 "$HERE/ic_launcher.svg" -resize "${d#*:}x${d#*:}" "$RES/mipmap-${d%%:*}/ic_launcher.png"
done
