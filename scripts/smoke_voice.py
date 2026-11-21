"""Smoke test: Voxtral TTS 3 -> synthetic PMQs exchange -> offline transcription with diarization."""
import base64, io, os, time, wave
from dotenv import load_dotenv
from mistralai.client import Mistral

load_dotenv()
c = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
OUT = "_local/audio"
VOICES = {"badenoch": "01a0f6db-3095-7682-b70f-6a15ebfba70a",  # Sheila
          "pm": "98559b22-62b5-4a64-a7cd-fc78ca41faa8"}         # Paul - Confident
TURNS = [
    ("badenoch", "Mr Speaker, the Prime Minister promised to cut NHS waiting lists. Seven point four million people are still waiting. Why has he failed?"),
    ("pm", "Mr Speaker, waiting lists have fallen for six months in a row, and we have delivered two million extra appointments this year."),
    ("badenoch", "He talks about appointments, but he voted against our plan to open forty new diagnostic centres. Will he apologise to patients?"),
    ("pm", "I will take no lessons from a party that left the NHS on its knees. We are fixing the foundations."),
]

def tts(text, voice):
    t = time.time()
    r = c.audio.speech.complete(model="voxtral-mini-tts-3", input=text, voice_id=voice, response_format="wav")
    data = r.audio_data if hasattr(r, "audio_data") else r
    raw = base64.b64decode(data) if isinstance(data, str) else bytes(data)
    print(f"tts {voice[:8]} {len(raw)//1024}KB in {time.time()-t:.1f}s")
    return raw

clips = []
for i, (who, text) in enumerate(TURNS):
    raw = tts(text, VOICES[who])
    open(f"{OUT}/turn{i}_{who}.wav", "wb").write(raw)
    clips.append(raw)

# concatenate wavs
params, frames = None, []
for raw in clips:
    with wave.open(io.BytesIO(raw)) as w:
        params = params or w.getparams(); frames.append(w.readframes(w.getnframes()))
        frames.append(b"\x00" * int(w.getframerate() * 0.6) * w.getsampwidth() * w.getnchannels())
with wave.open(f"{OUT}/exchange.wav", "wb") as w:
    w.setparams(params); w.writeframes(b"".join(frames))
print("exchange.wav", params.framerate, "Hz")

MODEL="voxtral-small-transcribe-3"
def transcribe(**kw):
    t = time.time()
    with open(f"{OUT}/exchange.wav", "rb") as f:
        r = c.audio.transcriptions.complete(model=MODEL,
            file={"file_name": "exchange.wav", "content": f.read()},
            diarize=True, timestamp_granularities=["segment"], **kw)
    print(f"--- transcribe {list(kw)} in {time.time()-t:.1f}s")
    for s in r.segments or []:
        print(f"[{s.start:5.1f}-{s.end:5.1f}] {getattr(s,'speaker_id',None)}: {s.text}")

# transcribe()
refs = {"Kemi Badenoch": base64.b64encode(clips[0]).decode(), "Andy Burnham": base64.b64encode(clips[1]).decode()}
transcribe(speaker_references=refs, context_bias=["Badenoch", "Burnham", "NHS"])
