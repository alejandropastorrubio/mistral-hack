#!/usr/bin/env bash
# Reproducible clip fetcher for Phase 0 language feasibility spike (ru / zh).
# Stores downloaded audio strictly under _local/clips/ (gitignored).
#
# Sources & terms:
# 1. Russian (ru): Wikimedia Commons CC BY 3.0
#    "File:«Закон о местном самоуправлении обрубит корни у дерева». Н.В. Коломейцев, М.Н. Матвеев, Г.П. Камнев.webm"
#    State Duma KPRF faction parliamentary briefing on the draft Local Self-Government law
#    (3 speakers: Nikolay Kolomeytsev, Mikhail Matveev, Georgy Kamnev).
#    Clip window: 00:00:30 - 00:03:05 (155s, 2 speakers). Disjoint voice refs: 00:00:08-00:00:18, 00:03:20-00:03:30.
#
# 2. Chinese Mandarin - Taiwan Legislative Yuan interpellation (zh, Traditional-script context):
#    YouTube https://www.youtube.com/watch?v=unp9tH4kZx4 (2024-09-27 plenary session)
#    Legislator Weng Hsiao-ling (翁曉玲) interpellating Premier Cho Jung-tai (卓榮泰) on central budget,
#    NCC Organisation Act, Indigenous Logging Ban Compensation Act, and Constitutional Court rulings.
#    Public parliamentary broadcast (Taiwan Legislative Yuan IVOD / Copyright Act Art. 9 public proceedings).
#    Clip window: 00:01:00 - 00:03:45 (165s, 2 speakers).
#
# 3. Chinese Mandarin - PRC 14th NPC 4th Session Economic Theme Press Conference (zh, Simplified-script context):
#    YouTube https://www.youtube.com/watch?v=tV44qcx-AHM (CCTV中文, 2026-03-06)
#    NDRC Chair Zheng Shanjie (郑栅洁) answering on 15th Five-Year Plan opening year & 6 trillion RMB GDP increment.
#    Public official press conference broadcast (official text published by Xinhua / NPC).
#    Clip window: 00:03:00 - 00:05:45 (165s, 1 speaker).

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="$ROOT/_local/clips"
mkdir -p "$OUT"

RU_URL="https://upload.wikimedia.org/wikipedia/commons/4/4a/%C2%AB%D0%97%D0%B0%D0%BA%D0%BE%D0%BD_%D0%BE_%D0%BC%D0%B5%D1%81%D1%82%D0%BD%D0%BE%D0%BC_%D1%81%D0%B0%D0%BC%D0%BE%D1%83%D0%BF%D1%80%D0%B0%D0%B2%D0%BB%D0%B5%D0%BD%D0%B8%D0%B8_%D0%BE%D0%B1%D1%80%D1%83%D0%B1%D0%B8%D1%82_%D0%BA%D0%BE%D1%80%D0%BD%D0%B8_%D1%83_%D0%B4%D0%B5%D1%80%D0%B5%D0%B2%D0%B0%C2%BB._%D0%9D.%D0%92._%D0%9A%D0%BE%D0%BB%D0%BE%D0%BC%D0%B5%D0%B9%D1%86%D0%B5%D0%B2%2C_%D0%9C.%D0%9D._%D0%9C%D0%B0%D1%82%D0%B2%D0%B5%D0%B5%D0%B2%2C_%D0%93.%D0%9F._%D0%9A%D0%B0%D0%BC%D0%BD%D0%B5%D0%B2.webm"

if [ ! -f "$OUT/ru_duma_full.webm" ]; then
  echo "Downloading Russian State Duma clip (CC BY 3.0)..."
  curl -sL -A "DespatchSpike/0.1 (research)" "$RU_URL" -o "$OUT/ru_duma_full.webm"
fi

ffmpeg -loglevel error -y -i "$OUT/ru_duma_full.webm" -vn -ac 1 -ar 16000 "$OUT/ru_duma_full.wav"
ffmpeg -loglevel error -y -ss 30 -t 155 -i "$OUT/ru_duma_full.wav" -ac 1 -ar 16000 "$OUT/ru_duma_clip.wav"
ffmpeg -loglevel error -y -ss 8 -t 10 -i "$OUT/ru_duma_full.wav" -ac 1 -ar 16000 "$OUT/ru_ref_kolomeytsev.wav"
ffmpeg -loglevel error -y -ss 200 -t 10 -i "$OUT/ru_duma_full.wav" -ac 1 -ar 16000 "$OUT/ru_ref_matveev.wav"

if [ ! -f "$OUT/zh_tw_ly.webm" ]; then
  echo "Downloading Taiwan Legislative Yuan interpellation clip (01:00-03:45)..."
  uv run --no-sync yt-dlp -f "bestaudio[ext=webm]/bestaudio" \
    --download-sections "*01:00-03:45" --force-keyframes-at-cuts \
    -o "$OUT/zh_tw_ly.%(ext)s" "https://www.youtube.com/watch?v=unp9tH4kZx4"
fi
ffmpeg -loglevel error -y -i "$OUT/zh_tw_ly.webm" -vn -ac 1 -ar 16000 "$OUT/zh_tw_ly.wav"
ffmpeg -loglevel error -y -ss 0 -t 10 -i "$OUT/zh_tw_ly.wav" -ac 1 -ar 16000 "$OUT/zh_ref_weng.wav"
ffmpeg -loglevel error -y -ss 33 -t 10 -i "$OUT/zh_tw_ly.wav" -ac 1 -ar 16000 "$OUT/zh_ref_cho.wav"

if [ ! -f "$OUT/zh_prc_npc.webm" ]; then
  echo "Downloading PRC 14th NPC Economic Press Conference clip (03:00-05:45)..."
  uv run --no-sync yt-dlp -f "bestaudio[ext=webm]/bestaudio" \
    --download-sections "*03:00-05:45" --force-keyframes-at-cuts \
    -o "$OUT/zh_prc_npc.%(ext)s" "https://www.youtube.com/watch?v=tV44qcx-AHM"
fi
ffmpeg -loglevel error -y -i "$OUT/zh_prc_npc.webm" -vn -ac 1 -ar 16000 "$OUT/zh_prc_npc.wav"

ls -lh "$OUT"/*.wav
