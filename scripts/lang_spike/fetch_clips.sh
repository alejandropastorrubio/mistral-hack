#!/usr/bin/env bash
# Fetch the Arco demo source recordings and cut the playable clips locally.
# State Duma: КПРФ ТВ via Wikimedia Commons, CC BY 3.0.
# NPC: CCTV中文 public press conference broadcast on YouTube.
set -euo pipefail
cd "$(dirname "$0")/../.."
VIDEO=_local/video
mkdir -p "$VIDEO"
RU_URL="https://upload.wikimedia.org/wikipedia/commons/4/4a/%C2%AB%D0%97%D0%B0%D0%BA%D0%BE%D0%BD_%D0%BE_%D0%BC%D0%B5%D1%81%D1%82%D0%BD%D0%BE%D0%BC_%D1%81%D0%B0%D0%BC%D0%BE%D1%83%D0%BF%D1%80%D0%B0%D0%B2%D0%BB%D0%B5%D0%BD%D0%B8%D0%B8_%D0%BE%D0%B1%D1%80%D1%83%D0%B1%D0%B8%D1%82_%D0%BA%D0%BE%D1%80%D0%BD%D0%B8_%D1%83_%D0%B4%D0%B5%D1%80%D0%B5%D0%B2%D0%B0%C2%BB._%D0%9D.%D0%92._%D0%9A%D0%BE%D0%BB%D0%BE%D0%BC%D0%B5%D0%B9%D1%86%D0%B5%D0%B2%2C_%D0%9C.%D0%9D._%D0%9C%D0%B0%D1%82%D0%B2%D0%B5%D0%B5%D0%B2%2C_%D0%93.%D0%9F._%D0%9A%D0%B0%D0%BC%D0%BD%D0%B5%D0%B2.webm"

fetch_ru() {
    local source="$VIDEO/2022-01-25-duma-source.webm"
    if [[ ! -s "$source" ]]; then
        curl --fail --location --silent --show-error --user-agent 'Arco/0.1 (demo clip)' \
            "$RU_URL" -o "$source.part"
        mv "$source.part" "$source"
    fi
    ffmpeg -loglevel error -y -ss 30 -i "$source" -t 155 -c:v libx264 -preset fast \
        -c:a aac -movflags +faststart "$VIDEO/2022-01-25-duma.mp4"
}

fetch_zh() {
    local source="$VIDEO/2026-03-06-npc-source.mkv"
    if [[ ! -s "$source" ]]; then
        uv run --no-sync yt-dlp --no-playlist --download-sections '*00:00-06:30' \
            --force-keyframes-at-cuts -f 'bv*[height<=480]+ba/b[height<=480]' \
            --merge-output-format mkv -o "$source" 'https://www.youtube.com/watch?v=tV44qcx-AHM'
    fi
    # Keep the Mandarin question and answer. The gap contains the English interpretation
    # and the disjoint voice reference for Zheng. Use a common frame rate at the splice.
    ffmpeg -loglevel error -y -i "$source" -filter_complex \
        '[0:v]trim=start=73:end=89,setpts=PTS-STARTPTS[v0];[0:a]atrim=start=73:end=89,asetpts=PTS-STARTPTS[a0];[0:v]trim=start=116:end=345,setpts=PTS-STARTPTS[v1];[0:a]atrim=start=116:end=345,asetpts=PTS-STARTPTS[a1];[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]' \
        -map '[v]' -map '[a]' -c:v libx264 -preset fast -c:a aac -movflags +faststart \
        "$VIDEO/2026-03-06-npc.mp4"
}

case "${1:-all}" in
    ru) fetch_ru ;;
    zh) fetch_zh ;;
    all) fetch_ru; fetch_zh ;;
    *) echo "Usage: $0 [ru|zh|all]" >&2; exit 2 ;;
esac
