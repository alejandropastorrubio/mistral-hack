#!/usr/bin/env bash
# Render build: install the app and put the shared sittings and their media where the server looks.
set -euo pipefail
cd "$(dirname "$0")/../.."
pip install --quiet uv
uv sync --frozen --no-install-package pyaudio
.venv/bin/python -c "import static_ffmpeg; static_ffmpeg.add_paths()"   # fetch ffmpeg now, not on first play
mkdir -p _local/sessions _local/video
cp deploy/render/sessions/*.json _local/sessions/
find deploy/render/media -type f ! -name .gitkeep -exec cp {} _local/video/ \;
