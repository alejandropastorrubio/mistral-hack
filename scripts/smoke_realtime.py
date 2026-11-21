"""Smoke test: Voxtral Realtime 3 streaming with diarization + speaker references (simulated live)."""
import asyncio, base64, os, time, wave
from dotenv import load_dotenv
from mistralai.client import Mistral
from mistralai.client.models import AudioFormat

load_dotenv()
c = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
A = "_local/audio"
refs = {"Kemi Badenoch": base64.b64encode(open(f"{A}/turn0_badenoch.wav","rb").read()).decode(),
        "Andy Burnham": base64.b64encode(open(f"{A}/turn1_pm.wav","rb").read()).decode()}

w = wave.open(f"{A}/exchange.wav"); SR = w.getframerate(); pcm = w.readframes(w.getnframes())
CHUNK = SR // 10 * 2  # 100 ms of s16le mono

async def audio():
    for i in range(0, len(pcm), CHUNK):
        yield pcm[i:i+CHUNK]
        await asyncio.sleep(0.1)  # real-time pace

async def main(use_refs):
    t0 = time.time()
    kw = dict(diarize=True, context_bias=["Badenoch", "Burnham", "NHS"])
    if use_refs: kw["speaker_references"] = refs
    async for ev in c.audio.realtime.transcribe_stream(audio(), model="voxtral-mini-transcribe-realtime-3",
            audio_format=AudioFormat(encoding="pcm_s16le", sample_rate=SR), **kw):
        name = type(ev).__name__
        if name == "TranscriptionStreamTextDelta": continue
        d = ev.model_dump() if hasattr(ev, "model_dump") else ev
        print(f"{time.time()-t0:5.1f}s {name}: { {k:v for k,v in d.items() if k not in ('type',)} }")

for r in (True,):
    print(f"===== speaker_references={r}")
    try: asyncio.run(main(r))
    except Exception as e: print("ERROR", e)
