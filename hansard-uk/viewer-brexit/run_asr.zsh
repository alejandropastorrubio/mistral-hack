#!/bin/zsh
setopt null_glob
source ~/.zshrc
cd /Users/alonso/hansard-uk/viewer-brexit
rm -f audio16k.wav chunk_*.wav asr_*.json
ffmpeg -y -v error -i brexit_vote.mp4 -ac 1 -ar 16000 -f wav audio16k.wav
ffmpeg -y -v error -i audio16k.wav -f segment -segment_time 60 -ac 1 -ar 16000 chunk_%02d.wav
n=0
for f in chunk_*.wav; do
  n=$((n+1))
  b=$(basename "$f" .wav)
  curl -s -X POST https://api.mistral.ai/v1/audio/transcriptions \
    -H "Authorization: Bearer $MISTRAL_API_KEY" \
    -F "model=voxtral-small-transcribe-3" \
    -F "file=@$f" -F "language=en" -F "timestamp_granularities[]=segment" \
    -o "asr_${b#chunk_}.json" &
  if (( n % 4 == 0 )); then wait; fi
done
wait
echo "== transcripciones listas: $(ls asr_*.json | wc -l) chunks =="
