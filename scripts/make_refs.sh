#!/usr/bin/env bash
# Regenerate speaker reference clips + 16 kHz WAVs from the downloaded PMQs audio (see README §5).
set -euo pipefail
FF=$(dirname "$(uv run python -c "import static_ffmpeg, shutil; static_ffmpeg.add_paths(); print(shutil.which('ffmpeg'))" | tail -1)")
A=_local/audio; mkdir -p "$A/refs"
"$FF/ffmpeg" -y -loglevel error -i "$A/pmqs_2026-11-18.m4a" -ac 1 -ar 16000 "$A/pmqs_16k.wav"
cut(){ "$FF/ffmpeg" -y -loglevel error -i "$A/pmqs_16k.wav" -ss "$2" -to "$3" -ac 1 -ar 16000 "$A/refs/$1.wav"; }
cut "Andy Burnham" 156.7 166.1
cut "Mr Speaker" 115.0 121.8
cut "Kemi Badenoch" 670.1 680.6
cut "Ed Davey" 1328.0 1335.0
"$FF/ffmpeg" -y -loglevel error -i "$A/pmqs_16k.wav" -ss 380 -to 560 "$A/slice_loto.wav"
ls "$A/refs"
