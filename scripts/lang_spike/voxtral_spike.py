"""Phase 0, Item 2: Voxtral Realtime (`voxtral-mini-transcribe-realtime-3`) spike for ru and zh.

Tests:
1. Full 2.5-2.75 min real-time streaming (100ms PCM chunks at 1x pace, target_streaming_delay_ms=480, diarize=True)
   on Russian State Duma (CC BY 3.0) and Mandarin Chinese (Taiwan LegYuan + PRC NPC press conference).
2. Measures transcription quality (WER on ru, CER on zh against reference), diarization speaker separation,
   and streaming lag (p50/p95).
3. Tests `context_bias` in native script (Cyrillic and Hanzi) and measures domain-term recovery / CER-WER delta.
4. Tests `speaker_references` with non-ASCII keys (Cyrillic, Hanzi) vs ASCII keys on multi-speaker slices.

Usage:
    uv run --no-sync python scripts/lang_spike/voxtral_spike.py
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
import wave
from pathlib import Path

from dotenv import load_dotenv
from mistralai.client import Mistral
from mistralai.client.models import AudioFormat

ROOT = Path(__file__).resolve().parents[2]
CLIPS = ROOT / "_local/clips"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(ROOT / ".env")

MODEL = "voxtral-mini-transcribe-realtime-3"
RATE = 16000
CHUNK_S = 0.1
CHUNK_BYTES = int(RATE * CHUNK_S) * 2  # 16-bit mono PCM

# Official NDRC verbatim transcript for zh_prc_npc.wav 102s-165s (2026-03-06 NPC Economic Press Conference, Zheng Shanjie)
ZH_PRC_REF_102_165 = (
    "首先第一个就是加力提升宏观经济调控效能"
    "我们将坚持稳中求进提质增效既重力度也重协同"
    "重力度就是继续实施更加积极有为的宏观政策加大逆周期和跨周期调节力度"
    "重协同就是发挥存量政策和增量政策的集成效应还有就是宏观政策跟改革举措的叠加效应"
    "强化财政货币产业投资就业消费价格区域等方方面面政策协同打好政策组合拳"
    "预计今年如果按照正常情况顺利的话我们经济总量的增量可以超过六万亿"
    "这个六万亿什么概念呢就相当于一个发达"
)

# Audited reference for zh_tw_ly.wav 0s-92s (Taiwan LegYuan 2024-09-27, Weng Hsiao-ling & Cho Jung-tai, in Simplified script to match Voxtral output)
ZH_TW_REF_0_92 = (
    "那时候曾经说过的一段话那我也非常认同不过就是我看您这四个月来的表现却让我观察到您怎么好像是在走二十年前的陈水扁"
    "当时担任总统朝小野大的时代那么这个行政机关呢是带头这个行使抵抗权"
    "反国会然后搞杯葛然后进行权力的对抗那么行政机关依法行政难道不是法治国的基本原则吗您认同吗"
    "是朝小野大是现在我们的政治生态但是我们不会用过去的思维跟做法"
    "来跟现在的国会有做任何的对抗所以我们不会在这种对抗的过程当中希望得到更好的大家互相的互动这样才是国家之幸"
    "是我也很这个我希望这个卓院长您能够真的尊重依法行政这个很重要的民主法治国家的原则如果连全国最高的中央行政机关行政院都能够"
    "这个带头搞对抗然后把法律踩在脚底下视法律于无物的话那么台湾还是法治国吗我想可能就要成为"
    "这个独裁国家了那好这个好接下来我想请教一下这个院长请问您知道为什么这次立法院要退回中央政府总预算"
    "我们彼此的沟通还尚待加强"
)

RU_CONTEXT_BIAS = [
    "Государственная Дума",
    "Коломейцев",
    "Матвеев",
    "131-й закон",
    "Красноярского края",
    "местное самоуправление",
    "Самарской Губернской Думы",
    "единая система публичной власти",
    "сельских советов",
    "поселенческий уровень",
]

ZH_TW_CONTEXT_BIAS = [
    "朝小野大",
    "视法律于无物",
    "本席",
    "卓荣泰",
    "翁晓玲",
    "立法院",
    "行政院",
    "NCC组织法",
    "翁柏宗",
    "代理主委",
    "原住民禁伐补偿条例",
    "公粮收购",
    "健保点值",
]

ZH_PRC_CONTEXT_BIAS = [
    "提质增效",
    "逆周期",
    "跨周期",
    "集成效应",
    "叠加效应",
    "组合拳",
    "预期目标",
    "十五五",
    "六万亿",
    "全球瞩目",
    "惠及人民群众",
]


def load_pcm(wav_path: Path, start_s: float = 0.0, duration_s: float | None = None) -> tuple[bytes, float]:
    with wave.open(str(wav_path), "rb") as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2, f"Unexpected WAV format: {wav_path}"
        start_frame = int(start_s * RATE)
        w.setpos(min(start_frame, w.getnframes()))
        n_frames = w.getnframes() - start_frame if duration_s is None else int(duration_s * RATE)
        pcm = w.readframes(max(0, n_frames))
    return pcm, len(pcm) / (RATE * 2)


def wav_b64(wav_path: Path) -> str:
    return base64.b64encode(wav_path.read_bytes()).decode("ascii")


def _norm_ru_words(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return [w for w in text.split() if w]


def _norm_zh_chars(text: str) -> list[str]:
    # Keep CJK ideographs, ASCII letters/digits
    text = text.upper()
    return re.findall(r"[\u4e00-\u9fffA-Z0-9]", text)


def _edit_distance(ref: list[str], hyp: list[str]) -> int:
    m, n = len(ref), len(hyp)
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev, dp[0] = dp[0], i
        ri = ref[i - 1]
        for j in range(1, n + 1):
            cur = dp[j]
            cost = 0 if ri == hyp[j - 1] else 1
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + cost)
            prev = cur
    return dp[n]


def wer(ref_text: str, hyp_text: str) -> float:
    r, h = _norm_ru_words(ref_text), _norm_ru_words(hyp_text)
    return round(_edit_distance(r, h) / max(1, len(r)), 4)


def cer(ref_text: str, hyp_text: str) -> float:
    r, h = _norm_zh_chars(ref_text), _norm_zh_chars(hyp_text)
    return round(_edit_distance(r, h) / max(1, len(r)), 4)


def percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


async def stream_clip(
    client: Mistral,
    label: str,
    wav_path: Path,
    language: str,
    *,
    start_s: float = 0.0,
    duration_s: float | None = None,
    context_bias: list[str] | None = None,
    speaker_references: dict[str, str] | None = None,
    diarize: bool = True,
    speed: float = 1.0,
) -> dict:
    pcm, dur_s = load_pcm(wav_path, start_s=start_s, duration_s=duration_s)
    segments: list[dict] = []
    lags_vs_sent: list[float] = []
    lags_vs_wall: list[float] = []
    delta_count = 0
    error: str | None = None
    sent_audio_s = 0.0
    t0 = time.perf_counter()
    first_event_s: float | None = None

    try:
        async with await client.audio.realtime.connect(
            model=MODEL,
            diarize=diarize,
            language=language,
            speaker_references=speaker_references,
            context_bias=context_bias,
            audio_format=AudioFormat(encoding="pcm_s16le", sample_rate=RATE),
            target_streaming_delay_ms=480,
        ) as upstream:

            async def sender():
                nonlocal sent_audio_s
                stream_start = time.perf_counter()
                n_chunks = (len(pcm) + CHUNK_BYTES - 1) // CHUNK_BYTES
                for idx in range(n_chunks):
                    chunk = pcm[idx * CHUNK_BYTES : (idx + 1) * CHUNK_BYTES]
                    await upstream.send_audio(chunk)
                    sent_audio_s += len(chunk) / (RATE * 2)
                    target_wall = stream_start + (idx + 1) * CHUNK_S / speed
                    wait = target_wall - time.perf_counter()
                    if wait > 0:
                        await asyncio.sleep(wait)
                await upstream.flush_audio()
                await upstream.end_audio()

            async def receiver():
                nonlocal delta_count, first_event_s
                async for ev in upstream:
                    wall_s = time.perf_counter() - t0
                    kind = getattr(ev, "type", "")
                    if kind == "transcription.done":
                        break
                    if "error" in kind:
                        raise RuntimeError(f"Voxtral error event: {ev}")
                    if kind == "transcription.text.delta":
                        delta_count += 1
                        if first_event_s is None:
                            first_event_s = round(wall_s, 3)
                        continue
                    if kind == "transcription.segment":
                        if first_event_s is None:
                            first_event_s = round(wall_s, 3)
                        seg_start = getattr(ev, "start", None)
                        seg_end = getattr(ev, "end", None)
                        spk = getattr(ev, "speaker_id", None)
                        txt = getattr(ev, "text", "") or ""
                        lag_sent = round(sent_audio_s - seg_end, 3) if isinstance(seg_end, (int, float)) else None
                        lag_wall = round(wall_s - seg_end / speed, 3) if isinstance(seg_end, (int, float)) else None
                        if lag_sent is not None:
                            lags_vs_sent.append(lag_sent)
                        if lag_wall is not None:
                            lags_vs_wall.append(lag_wall)
                        segments.append({
                            "start": round(seg_start, 2) if isinstance(seg_start, (int, float)) else None,
                            "end": round(seg_end, 2) if isinstance(seg_end, (int, float)) else None,
                            "speaker_id": spk,
                            "text": txt,
                            "wall_s": round(wall_s, 3),
                            "sent_audio_s": round(sent_audio_s, 3),
                            "lag_vs_sent_s": lag_sent,
                            "lag_vs_wall_s": lag_wall,
                        })

            await asyncio.gather(sender(), receiver())
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:400]}"

    elapsed_s = round(time.perf_counter() - t0, 2)
    full_text = "".join(s["text"] for s in segments) if language == "zh" else " ".join(s["text"].strip() for s in segments if s["text"].strip())
    speakers = sorted({str(s["speaker_id"]) for s in segments if s["speaker_id"] is not None})
    return {
        "label": label,
        "model": MODEL,
        "language": language,
        "audio_file": wav_path.name,
        "start_s": start_s,
        "duration_s": round(dur_s, 2),
        "speed": speed,
        "elapsed_s": elapsed_s,
        "first_event_s": first_event_s,
        "context_bias": context_bias,
        "speaker_reference_keys": list(speaker_references.keys()) if speaker_references else None,
        "error": error,
        "segment_count": len(segments),
        "delta_count": delta_count,
        "speakers_detected": speakers,
        "lag_vs_sent_p50_s": percentile(lags_vs_sent, 50),
        "lag_vs_sent_p95_s": percentile(lags_vs_sent, 95),
        "lag_vs_wall_p50_s": percentile(lags_vs_wall, 50),
        "lag_vs_wall_p95_s": percentile(lags_vs_wall, 95),
        "full_text": full_text,
        "segments": segments,
    }


def term_hits(text: str, terms: list[str]) -> dict[str, bool]:
    low = text.lower()
    return {t: (t.lower() in low) for t in terms}


async def build_ru_reference(client: Mistral, wav_path: Path) -> str:
    """High-accuracy offline batch reference via voxtral-small-transcribe-3 for WER cross-check."""
    with wav_path.open("rb") as f:
        res = await client.audio.transcriptions.complete_async(
            model="voxtral-small-transcribe-3",
            file={"file_name": wav_path.name, "content": f},
            language="ru",
        )
    return res.text or ""


async def main():
    client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])

    print("Stage 1: Streaming full 2.5-2.75 min clips in parallel (1.0x real-time, baseline, diarize=True)...")
    ru_base, zh_tw_base, zh_prc_base, ru_small_ref = await asyncio.gather(
        stream_clip(client, "ru_duma_baseline", CLIPS / "ru_duma_clip.wav", "ru", speed=1.0),
        stream_clip(client, "zh_tw_ly_baseline", CLIPS / "zh_tw_ly.wav", "zh", speed=1.0),
        stream_clip(client, "zh_prc_npc_baseline", CLIPS / "zh_prc_npc.wav", "zh", speed=1.0),
        build_ru_reference(client, CLIPS / "ru_duma_clip.wav"),
    )
    print("Stage 1 done!")

    print("Stage 2: Testing native-script context_bias + non-ASCII/ASCII speaker_references in parallel...")
    ru_refs_native = {
        "Николай Коломейцев": wav_b64(CLIPS / "ru_ref_kolomeytsev.wav"),
        "Михаил Матвеев": wav_b64(CLIPS / "ru_ref_matveev.wav"),
    }
    ru_refs_ascii = {
        "kolomeytsev": wav_b64(CLIPS / "ru_ref_kolomeytsev.wav"),
        "matveev": wav_b64(CLIPS / "ru_ref_matveev.wav"),
    }
    zh_refs_native = {
        "翁晓玲": wav_b64(CLIPS / "zh_ref_weng.wav"),
        "卓荣泰": wav_b64(CLIPS / "zh_ref_cho.wav"),
    }
    zh_refs_ascii = {
        "weng": wav_b64(CLIPS / "zh_ref_weng.wav"),
        "cho": wav_b64(CLIPS / "zh_ref_cho.wav"),
    }

    (
        ru_bias,
        zh_tw_bias,
        zh_prc_bias,
        ru_spk_native,
        ru_spk_ascii,
        zh_spk_native,
        zh_spk_ascii,
    ) = await asyncio.gather(
        stream_clip(client, "ru_duma_context_bias", CLIPS / "ru_duma_clip.wav", "ru", start_s=0.0, duration_s=120.0, context_bias=RU_CONTEXT_BIAS, speed=1.0),
        stream_clip(client, "zh_tw_ly_context_bias", CLIPS / "zh_tw_ly.wav", "zh", start_s=0.0, duration_s=165.0, context_bias=ZH_TW_CONTEXT_BIAS, speed=1.0),
        stream_clip(client, "zh_prc_npc_context_bias", CLIPS / "zh_prc_npc.wav", "zh", start_s=100.0, duration_s=65.0, context_bias=ZH_PRC_CONTEXT_BIAS, speed=1.0),
        # Multi-speaker slices strictly disjoint from voice reference windows:
        # ru_duma_clip 70s-125s crosses speaker_1 -> speaker_2 around 93s
        stream_clip(client, "ru_speaker_refs_cyrillic", CLIPS / "ru_duma_clip.wav", "ru", start_s=70.0, duration_s=55.0, speaker_references=ru_refs_native, speed=1.0),
        stream_clip(client, "ru_speaker_refs_ascii", CLIPS / "ru_duma_clip.wav", "ru", start_s=70.0, duration_s=55.0, speaker_references=ru_refs_ascii, speed=1.0),
        # zh_tw_ly 45s-100s crosses speaker_1 -> speaker_2 (87.8s) -> speaker_1 (91s)
        stream_clip(client, "zh_speaker_refs_hanzi", CLIPS / "zh_tw_ly.wav", "zh", start_s=45.0, duration_s=55.0, speaker_references=zh_refs_native, speed=1.0),
        stream_clip(client, "zh_speaker_refs_ascii", CLIPS / "zh_tw_ly.wav", "zh", start_s=45.0, duration_s=55.0, speaker_references=zh_refs_ascii, speed=1.0),
    )
    print("Stage 2 done!")

    # Compute quality metrics
    # 1. zh_prc_npc 102s-165s CER vs official NDRC transcript
    zh_prc_base_102 = "".join(s["text"] for s in zh_prc_base["segments"] if (s["start"] or 0) >= 99.0)
    zh_prc_bias_text = zh_prc_bias["full_text"]
    zh_prc_cer_base = cer(ZH_PRC_REF_102_165, zh_prc_base_102)
    zh_prc_cer_bias = cer(ZH_PRC_REF_102_165, zh_prc_bias_text)

    # 2. zh_tw_ly 0s-92s CER vs audited reference
    zh_tw_base_92 = "".join(s["text"] for s in zh_tw_base["segments"] if (s["end"] or 0) <= 93.0)
    zh_tw_bias_92 = "".join(s["text"] for s in zh_tw_bias["segments"] if (s["end"] or 0) <= 93.0)
    zh_tw_cer_base = cer(ZH_TW_REF_0_92, zh_tw_base_92)
    zh_tw_cer_bias = cer(ZH_TW_REF_0_92, zh_tw_bias_92)

    # 3. ru_duma_clip WER vs voxtral-small-transcribe-3 reference
    ru_wer_vs_small = wer(ru_small_ref, ru_base["full_text"])

    metrics = {
        "zh_prc_npc_102_165_cer_baseline": zh_prc_cer_base,
        "zh_prc_npc_102_165_cer_context_bias": zh_prc_cer_bias,
        "zh_prc_term_hits_baseline": term_hits(zh_prc_base["full_text"], ZH_PRC_CONTEXT_BIAS),
        "zh_prc_term_hits_context_bias": term_hits(zh_prc_bias["full_text"], ZH_PRC_CONTEXT_BIAS),
        "zh_tw_ly_0_92_cer_baseline": zh_tw_cer_base,
        "zh_tw_ly_0_92_cer_context_bias": zh_tw_cer_bias,
        "zh_tw_term_hits_baseline": term_hits(zh_tw_base["full_text"], ZH_TW_CONTEXT_BIAS),
        "zh_tw_term_hits_context_bias": term_hits(zh_tw_bias["full_text"], ZH_TW_CONTEXT_BIAS),
        "ru_duma_wer_vs_voxtral_small_ref": ru_wer_vs_small,
        "ru_term_hits_baseline": term_hits(ru_base["full_text"], RU_CONTEXT_BIAS),
        "ru_term_hits_context_bias": term_hits(ru_bias["full_text"], RU_CONTEXT_BIAS),
        "speaker_refs_cyrillic_accepted": ru_spk_native["error"] is None,
        "speaker_refs_cyrillic_returned": ru_spk_native["speakers_detected"],
        "speaker_refs_ascii_ru_returned": ru_spk_ascii["speakers_detected"],
        "speaker_refs_hanzi_accepted": zh_spk_native["error"] is None,
        "speaker_refs_hanzi_returned": zh_spk_native["speakers_detected"],
        "speaker_refs_ascii_zh_returned": zh_spk_ascii["speakers_detected"],
    }

    total_audio_s = sum(
        r["duration_s"]
        for r in [ru_base, zh_tw_base, zh_prc_base, ru_bias, zh_tw_bias, zh_prc_bias, ru_spk_native, ru_spk_ascii, zh_spk_native, zh_spk_ascii]
    )
    est_cost_usd = round((total_audio_s / 3600.0) * 0.48, 4)

    payload = {
        "model": MODEL,
        "total_streamed_audio_s": round(total_audio_s, 1),
        "est_realtime_cost_usd": est_cost_usd,
        "metrics": metrics,
        "ru_small_reference_text": ru_small_ref,
        "runs": {
            "ru_base": ru_base,
            "zh_tw_base": zh_tw_base,
            "zh_prc_base": zh_prc_base,
            "ru_bias": ru_bias,
            "zh_tw_bias": zh_tw_bias,
            "zh_prc_bias": zh_prc_bias,
            "ru_spk_native": ru_spk_native,
            "ru_spk_ascii": ru_spk_ascii,
            "zh_spk_native": zh_spk_native,
            "zh_spk_ascii": zh_spk_ascii,
        },
    }
    out_path = RESULTS_DIR / "voxtral_spike.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    print(f"Saved {out_path}")

    print("\n=== VOXTRAL SPIKE SUMMARY ===")
    for k, r in payload["runs"].items():
        print(
            f"{k:16s} | err={r['error']} | segs={r['segment_count']:3d} | spks={r['speakers_detected']} | "
            f"lag_sent p50={r['lag_vs_sent_p50_s']}s p95={r['lag_vs_sent_p95_s']}s | "
            f"lag_wall p50={r['lag_vs_wall_p50_s']}s p95={r['lag_vs_wall_p95_s']}s"
        )
    print("\nQuality & feature checks:")
    print(f"  zh_prc_npc CER (vs official NDRC): base={zh_prc_cer_base:.2%} -> bias={zh_prc_cer_bias:.2%}")
    print(f"  zh_tw_ly   CER (vs audited ref):   base={zh_tw_cer_base:.2%} -> bias={zh_tw_cer_bias:.2%}")
    print(f"  ru_duma    WER (vs voxtral-small): base={ru_wer_vs_small:.2%}")
    print(f"  RU bias term hits: {sum(metrics['ru_term_hits_baseline'].values())}/{len(RU_CONTEXT_BIAS)} -> {sum(metrics['ru_term_hits_context_bias'].values())}/{len(RU_CONTEXT_BIAS)}")
    print(f"  ZH TW bias term hits: {sum(metrics['zh_tw_term_hits_baseline'].values())}/{len(ZH_TW_CONTEXT_BIAS)} -> {sum(metrics['zh_tw_term_hits_context_bias'].values())}/{len(ZH_TW_CONTEXT_BIAS)}")
    print(f"  ZH PRC bias term hits: {sum(metrics['zh_prc_term_hits_baseline'].values())}/{len(ZH_PRC_CONTEXT_BIAS)} -> {sum(metrics['zh_prc_term_hits_context_bias'].values())}/{len(ZH_PRC_CONTEXT_BIAS)}")
    print(f"  speaker_references Cyrillic: accepted={metrics['speaker_refs_cyrillic_accepted']} returned={metrics['speaker_refs_cyrillic_returned']}")
    print(f"  speaker_references Hanzi:    accepted={metrics['speaker_refs_hanzi_accepted']} returned={metrics['speaker_refs_hanzi_returned']}")
    print(f"  Est Voxtral Realtime cost: ${est_cost_usd:.4f} ({total_audio_s:.1f}s)")


if __name__ == "__main__":
    asyncio.run(main())
