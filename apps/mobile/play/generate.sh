#!/usr/bin/env bash
# Makes the Play Store's icon (512x512, square: Google rounds it) and feature
# graphic (1024x500) from the same shapes as tool/ic_launcher.svg.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
book='<path fill="#fff" d="M52,41 C47,37.5 39,36.5 31,38 L31,67 C39,65.5 47,66.5 52,70 Z"/><path fill="#fff" d="M56,41 C61,37.5 69,36.5 77,38 L77,67 C69,65.5 61,66.5 56,70 Z"/>'
rsvg-convert -w 512 -h 512 -o icon.png <<SVG
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 108 108"><rect width="108" height="108" fill="#4F7A78"/>$book</svg>
SVG
# Google wants the feature graphic without transparency.
rsvg-convert -w 1024 -h 500 <<SVG | magick - -alpha off feature-graphic.png
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 500"><rect width="1024" height="500" fill="#4F7A78"/>
<g transform="translate(90,34) scale(4)">$book</g>
<text x="470" y="256" font-family="serif" font-size="104" fill="#fff">Kotoba</text>
<text x="474" y="316" font-family="sans-serif" font-size="34" fill="#fff">Your own books, read aloud</text></svg>
SVG
