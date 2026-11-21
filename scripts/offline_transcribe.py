"""Offline transcription with diarization of a full session -> JSON segments."""
import json, os, sys, time
from dotenv import load_dotenv
from mistralai.client import Mistral

load_dotenv()
src, out = sys.argv[1], sys.argv[2]
model = sys.argv[3] if len(sys.argv) > 3 else "voxtral-small-transcribe-3"
c = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
t = time.time()
with open(src, "rb") as f:
    r = c.audio.transcriptions.complete(model=model, file={"file_name": os.path.basename(src), "content": f.read()},
        diarize=True, timestamp_granularities=["segment"], language="en",
        context_bias=["Burnham", "Badenoch", "Davey", "Farron", "Mr Speaker", "Lindsay Hoyle", "Makerfield", "PMQs"],
        timeout_ms=900000)
segs = [{"start": s.start, "end": s.end, "speaker": s.speaker_id, "text": s.text} for s in (r.segments or [])]
json.dump({"model": model, "text": r.text, "segments": segs}, open(out, "w"), indent=1)
print(f"{len(segs)} segments, {len(r.text.split())} words, {len({s['speaker'] for s in segs})} speakers in {time.time()-t:.0f}s")
