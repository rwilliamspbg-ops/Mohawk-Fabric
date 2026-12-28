#!/usr/bin/env bash
# Encode the latest Playwright .webm into the README MP4/GIF.
# Usage: bash encode.sh [source.webm] [output-dir]
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SRC="${1:-$(ls -t "$HERE"/.capture/*.webm 2>/dev/null | head -1 || true)}"
OUT_DIR="${2:-$HERE}"

if [[ -z "${SRC}" || ! -f "${SRC}" ]]; then
  echo "usage: $0 [source.webm] [output-dir]" >&2
  echo "no .webm found in $HERE/.capture" >&2
  exit 1
fi

mkdir -p "$OUT_DIR"

# Full-quality MP4 for reading/archiving.
ffmpeg -y -i "$SRC" \
  -vf "scale=1440:900:flags=lanczos,fps=30" \
  -c:v libx264 -preset medium -crf 22 -movflags +faststart \
  "$OUT_DIR/mohawk-demo.mp4"

# README-friendly GIF: 960px wide, 10 fps, 64-color palette.
ffmpeg -y -i "$SRC" \
  -vf "fps=10,scale=960:-1:flags=lanczos,split[s0][s1];[s0]palettegen=max_colors=64[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3" \
  -loop 0 \
  "$OUT_DIR/mohawk-demo.gif"

echo "wrote $OUT_DIR/mohawk-demo.mp4"
echo "wrote $OUT_DIR/mohawk-demo.gif"