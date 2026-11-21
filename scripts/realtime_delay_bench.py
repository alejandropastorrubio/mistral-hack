"""Benchmark Voxtral Realtime 3 with different target_streaming_delay_ms on a real PMQs slice.
Compares text + speaker attribution against the offline (small-transcribe-3) pass."""
import asyncio, base64, difflib, glob, json, os, re, time, wave
from dotenv import load_dotenv
from mistralai.client import Mistral
from mistralai.client.models import AudioFormat

load_dotenv()
c = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
SLICE, OFFSET, END = "_local/audio/slice_loto.wav", 380, 560
refs = {os.path.basename(p)[:-4]: base64.b64encode(open(p, "rb").read()).decode() for p in glob.glob("_local/audio/refs/*.wav")}
w = wave.open(SLICE); SR = w.getframerate(); pcm = w.readframes(w.getnframes())
CH = SR // 10 * 2

off = [s for s in json.load(open("_local/pmqs_offline.json"))["segments"] if OFFSET <= s["start"] < END]
MAP = {"speaker_7": "Kemi Badenoch", "speaker_5": "Andy Burnham", "speaker_2": "Mr Speaker", "speaker_4": "Ed Davey"}
ref_text = " ".join(s["text"] for s in off)
ref_words = [(w_, MAP.get(s["speaker"], s["speaker"])) for s in off for w_ in re.findall(r"[a-z0-9']+", s["text"].lower())]

async def audio():
    for i in range(0, len(pcm), CH):
        yield pcm[i:i + CH]; await asyncio.sleep(0.1)

async def run(delay):
    t0, words, lat = time.time(), [], []
    async for ev in c.audio.realtime.transcribe_stream(audio(), model="voxtral-mini-transcribe-realtime-3",
            audio_format=AudioFormat(encoding="pcm_s16le", sample_rate=SR), target_streaming_delay_ms=delay,
            diarize=True, speaker_references=refs, context_bias=["Burnham", "Badenoch", "Milburn", "welfare"]):
        if type(ev).__name__ == "TranscriptionStreamSegmentDelta":
            for w_ in re.findall(r"[a-z0-9']+", ev.text.lower()):
                words.append((w_, ev.speaker_id))
    return delay, words

def score(words):
    hyp = [w for w, _ in words]; ref = [w for w, _ in ref_words]
    sm = difflib.SequenceMatcher(a=ref, b=hyp, autojunk=False)
    txt = sm.ratio()
    ok = tot = 0
    for a, b, n in sm.get_matching_blocks():
        for k in range(n):
            tot += 1; ok += ref_words[a + k][1] == words[b + k][1]
    return txt, ok / max(tot, 1)

async def main():
    res = await asyncio.gather(*(run(d) for d in (480, 2400)))
    for d, words in res:
        txt, spk = score(words)
        print(f"delay {d:5d} ms | words {len(words):4d} (ref {len(ref_words)}) | text match vs offline {txt:.1%} | speaker attribution {spk:.1%}")
        json.dump(words, open(f"_local/rt_delay_{d}.json", "w"))

asyncio.run(main())
