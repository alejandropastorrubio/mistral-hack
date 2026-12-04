"""Phase 0, Items 3 & 4: Generation paths, latency/token cost, fidelity review, and stale-translation replay.

Replays 30 Russian and 30 Chinese debate turns through:
  (a1) Native-first + lazy English with Mistral Small (`mistral-small-2603`)
  (a2) Native-first + lazy English with Mistral Medium (`mistral-medium-2604`),
       testing BOTH Small (`mistral-small-2603`) and Medium (`mistral-medium-2604`) as translator
  (b)  Bilingual single call with Mistral Medium (`mistral-medium-2604`)
  (c)  English pivot with Mistral Medium (`mistral-medium-2604`) + native back-translation (`mistral-small-2603`)

Also runs:
  - Strong-model fidelity review (`mistral-large-4`, explicitly flagged as model review, not human bilingual review)
  - Deterministic original-quote verification & substantive-turn admission rate
  - Shuffled-replay stale-translation simulation of the planned `{revision, source_hash}` match rule

Usage:
    uv run --no-sync python scripts/lang_spike/generation_benchmark.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import time
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from mistralai.client import Mistral
from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

from despatch.analysis.analyzer import SEED_TOPICS, should_analyse
from despatch.analysis.models import ContextKind, Stance, TurnAnalysis
from despatch.analysis.postprocess import locate_quote
from despatch.analysis.prompt import SYSTEM_PROMPT, build_user_prompt

from turns_dataset import (
    RU_BRIEFING,
    RU_GLOSSARY,
    RU_TURNS,
    ZH_BRIEFING,
    ZH_GLOSSARY,
    ZH_TURNS,
)

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = Path(__file__).resolve().parent / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(ROOT / ".env")

SMALL_MODEL = "mistral-small-2603"
MEDIUM_MODEL = "mistral-medium-2604"
REVIEW_MODEL = "mistral-large-4"

# Approximate list prices ($ / 1M tokens) for spend estimation; billed tokens are recorded directly from API usage.
PRICES_PER_M = {
    SMALL_MODEL: (0.10, 0.30),
    MEDIUM_MODEL: (0.40, 2.00),
    REVIEW_MODEL: (2.00, 6.00),
}

# --- Pydantic schemas for Path (a) translation, Path (b) bilingual, and Fidelity Review ---


class ContextTranslation(BaseModel):
    term: str = Field(description="Original term verbatim; do not translate the key")
    explanation_translated: str = Field(description="Accurate neutral translation of explanation")


class ClaimTranslation(BaseModel):
    claim_index: int
    argument_translated: str = Field(description="Accurate neutral translation preserving every number, unit, negation, and attribution verb")
    topic_translated: str = Field(description="Short translated topic label")
    quote_companion: str = Field(description="Optional companion translation of the verbatim quote; never replaces original quote")
    context: list[ContextTranslation]


class TurnTranslation(BaseModel):
    claims: list[ClaimTranslation]


class BilingualContextNote(BaseModel):
    term: str
    kind: ContextKind
    explanation: str = Field(description="1-2 neutral sentences in the debate's native language")
    explanation_en: str = Field(description="1-2 neutral sentences in English")
    confidence: Literal["high", "medium", "low"]


class BilingualIdeaChunk(BaseModel):
    argument: str = Field(description="Neutral reporting sentence in the debate's native language")
    argument_en: str = Field(description="Neutral reporting sentence in English")
    quote: str = Field(description="VERBATIM contiguous fragment from the original intervention; never translate")
    topic: str = Field(description="Human topic label in the debate's native language")
    topic_en: str = Field(description="Human topic label in English")
    topic_id: str = Field(description="Short lowercase ASCII slug")
    stance: Stance
    numbers: list[str]
    checkable: bool
    context: list[BilingualContextNote]


class BilingualTurnAnalysis(BaseModel):
    responds_to_previous: bool
    claims: list[BilingualIdeaChunk]


class FidelityIssue(BaseModel):
    turn_id: str
    changed_verdict_or_stance: bool
    changed_figure: bool
    changed_negation: bool
    quote_translated_in_place: bool
    severity: Literal["none", "minor", "critical"]
    note: str = Field(description="Short explanation if any issue is True, otherwise empty")


class FidelityBatchReview(BaseModel):
    reviews: list[FidelityIssue]


BILINGUAL_SYSTEM_PROMPT = (
    SYSTEM_PROMPT.replace(
        "one neutral sentence in {lang}",
        "one neutral sentence in {lang} (and argument_en in English)",
    ).replace(
        "1-2 neutral sentences in {lang}",
        "1-2 neutral sentences in {lang} (and explanation_en in English)",
    )
    + "\n- BILINGUAL OUTPUT: Write `argument`, `topic`, and `context[].explanation` in {lang}, "
    "and write accurate, faithful English equivalents in `argument_en`, `topic_en`, and `context[].explanation_en`. "
    "Keep `quote` strictly VERBATIM in the original language of the intervention — NEVER translate `quote`.\n"
    "- CORRECTED FIGURES: If the speaker self-corrects a figure mid-sentence, report the speaker's corrected final figure.\n"
    "- NEGATIONS & UNITS: Preserve all negations and exact units/magnitudes (万, 亿, 万亿, млн, млрд, %, space-grouped Russian thousands, decimal commas)."
)

NATIVE_ADDENDUM = (
    "\n- VERBATIM QUOTE: Copy `quote` strictly verbatim from the original intervention in its original script. "
    "NEVER translate `quote`. Keep exact wording.\n"
    "- CORRECTED FIGURES: If the speaker self-corrects a number mid-sentence, report the corrected final figure.\n"
    "- NEGATIONS & UNITS: Preserve every negation and exact numeric magnitude/unit without alteration."
)

TRANSLATE_SYSTEM = """\
You are a precise political-debate translator for a live journalism dashboard.
Translate the structured debate claims from {src_lang} into {tgt_lang}.

RULES:
- Preserve every number, decimal, magnitude (万 = 10 thousand, 亿 = 100 million, 万亿 = trillion; Russian space-grouped thousands & decimal commas), unit, and corrected figure with ZERO alteration.
- Preserve every negation and scope ("not X, rather Y", "neither ... nor ...", "none of ...").
- Preserve the neutral reporting verb tone (e.g. "Said...", "Stated...", "Argued...", "Asked..."). Never turn attribution into assertion of fact or flip stance/verdict.
- Keep `context[].term` verbatim as supplied (never translate the key).
- Use the SESSION GLOSSARY consistently for names, institutions, parties and laws.
- Put a companion translation of the quote in `quote_companion`, knowing the original verbatim quote is preserved separately.

SESSION GLOSSARY:
{glossary}
"""


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for ch in content or []:
        kind = ch.get("type") if isinstance(ch, dict) else getattr(ch, "type", None)
        if type(ch).__name__ == "ThinkChunk" or kind == "thinking":
            continue
        t = ch.get("text") if isinstance(ch, dict) else getattr(ch, "text", None)
        if isinstance(t, str):
            parts.append(t)
    return "".join(parts)


def percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


def script_aware_should_analyse(turn: dict) -> bool:
    """Planned Phase 1 script-aware filter: admits unspaced CJK turns >= 12 Hanzi."""
    if should_analyse(turn):
        return True
    text = turn.get("text") or ""
    cjk_len = len(re.findall(r"[\u4e00-\u9fff]", text))
    return cjk_len >= 12


def script_aware_locate_quote(text: str, quote: str) -> tuple[str, int] | None:
    """Current locate_quote plus planned Phase 1 quote-strip (`«»「」『』`) & CJK char-window fallback."""
    cleaned = quote.strip().strip('"“”«»「」『』\'')
    if not cleaned:
        return None
    direct = locate_quote(text, cleaned)
    if direct:
        return direct
    # CJK / punctuation-tolerant substring fallback
    norm_q = re.sub(r"[\s，。、；：！？「」『』《》“”\"'«»—–\-,.!?;:()（）]", "", cleaned).lower()
    if len(norm_q) < 4:
        return None
    # Build mapping from stripped char index back to original text index
    chars = []
    idxs = []
    for pos, ch in enumerate(text):
        if not re.match(r"[\s，。、；：！？「」『』《》“”\"'«»—–\-,.!?;:()（）]", ch):
            chars.append(ch.lower())
            idxs.append(pos)
    joined = "".join(chars)
    hit = joined.find(norm_q)
    if hit >= 0:
        start = idxs[hit]
        end = idxs[hit + len(norm_q) - 1] + 1
        return text[start:end], start
    return None


async def call_structured(
    client: Mistral,
    model: str,
    system: str,
    user: str,
    schema_cls: type[BaseModel],
    *,
    temperature: float = 0.1,
    max_tokens: int = 4000,
    reasoning_effort: str | None = None,
    retries: int = 2,
) -> tuple[BaseModel, dict, float]:
    kwargs = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
    for attempt in range(retries + 1):
        t0 = time.perf_counter()
        try:
            res = await client.chat.complete_async(
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format=response_format_from_pydantic_model(schema_cls),
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
            elapsed = time.perf_counter() - t0
            txt = _text_of(res.choices[0].message.content)
            parsed = schema_cls.model_validate_json(txt)
            usage = {
                "prompt_tokens": int(getattr(res.usage, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(res.usage, "completion_tokens", 0) or 0),
                "total_tokens": int(getattr(res.usage, "total_tokens", 0) or 0),
            }
            return parsed, usage, elapsed
        except Exception:
            if attempt == retries:
                raise
            await asyncio.sleep(1.5 * (attempt + 1))
    raise AssertionError("unreachable")


def sum_usage(usages: list[dict]) -> dict:
    return {
        "prompt_tokens": sum(u["prompt_tokens"] for u in usages),
        "completion_tokens": sum(u["completion_tokens"] for u in usages),
        "total_tokens": sum(u["total_tokens"] for u in usages),
    }


def est_cost(model: str, usage: dict) -> float:
    pin, pout = PRICES_PER_M[model]
    return round((usage["prompt_tokens"] * pin + usage["completion_tokens"] * pout) / 1_000_000, 5)


async def run_extract_path(
    client: Mistral,
    turns: list[dict],
    lang_code: str,
    lang_name: str,
    briefing: str,
    model: str,
    *,
    bilingual: bool = False,
    concurrency: int = 6,
) -> list[dict]:
    system = (BILINGUAL_SYSTEM_PROMPT if bilingual else (SYSTEM_PROMPT + NATIVE_ADDENDUM)).format(lang=lang_name)
    schema = BilingualTurnAnalysis if bilingual else TurnAnalysis
    sem = asyncio.Semaphore(concurrency)

    async def one(idx: int, turn: dict) -> dict:
        prev = turns[idx - 1] if idx > 0 and turns[idx - 1]["speaker"] != turn["speaker"] else None
        user = build_user_prompt(turn, prev, SEED_TOPICS, briefing)
        async with sem:
            parsed, usage, elapsed = await call_structured(client, model, system, user, schema)
        dumped = parsed.model_dump()
        # Evaluate quote matches against original turn text
        claims_out = []
        for c in dumped["claims"]:
            raw_q = c["quote"]
            exact_sub = raw_q.strip().strip('"“”«»「」『』') in turn["text"] if raw_q.strip() else False
            cur_loc = locate_quote(turn["text"], raw_q)
            sa_loc = script_aware_locate_quote(turn["text"], raw_q)
            claims_out.append({
                **c,
                "_quote_exact": exact_sub,
                "_quote_current_locate": cur_loc is not None,
                "_quote_script_aware_locate": sa_loc is not None,
                "_quote_resolved": sa_loc[0] if sa_loc else "",
            })
        return {
            "turn_id": turn["id"],
            "lang": lang_code,
            "substantive": turn["substantive"],
            "tags": turn["tags"],
            "elapsed_s": round(elapsed, 3),
            "usage": usage,
            "responds_to_previous": dumped["responds_to_previous"],
            "claims": claims_out,
        }

    return await asyncio.gather(*(one(i, t) for i, t in enumerate(turns)))


async def run_translate_stage(
    client: Mistral,
    extracted_rows: list[dict],
    src_lang: str,
    tgt_lang: str,
    glossary: dict[str, str],
    model: str,
    *,
    concurrency: int = 1,
) -> list[dict]:
    """Translate extracted cards. Uses concurrency=1 for realistic warm single-request p50/p95 timing."""
    g_text = "\n".join(f"- {k} -> {v}" for k, v in glossary.items())
    system = TRANSLATE_SYSTEM.format(src_lang=src_lang, tgt_lang=tgt_lang, glossary=g_text)

    # Warm-up call so TLS/connection pool is warm before measuring warm lazy p95 overhead
    await client.chat.complete_async(
        model=model,
        messages=[{"role": "user", "content": "Reply with OK."}],
        max_tokens=4,
        temperature=0.0,
    )

    sem = asyncio.Semaphore(concurrency)

    async def one(row: dict) -> dict:
        if not row["claims"]:
            return {
                "turn_id": row["turn_id"],
                "skipped_empty": True,
                "elapsed_s": 0.0,
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "claims": [],
            }
        payload = {
            "claims": [
                {
                    "claim_index": idx,
                    "argument": c["argument"],
                    "topic": c["topic"],
                    "quote": c["quote"],
                    "context": [{"term": n["term"], "explanation": n["explanation"]} for n in c["context"]],
                }
                for idx, c in enumerate(row["claims"])
            ]
        }
        user = json.dumps(payload, ensure_ascii=False)
        async with sem:
            parsed, usage, elapsed = await call_structured(client, model, system, user, TurnTranslation, max_tokens=2500)
        return {
            "turn_id": row["turn_id"],
            "skipped_empty": False,
            "elapsed_s": round(elapsed, 3),
            "usage": usage,
            "claims": parsed.model_dump()["claims"],
        }

    if concurrency == 1:
        # Strict sequential to measure pure warm single-call latency without concurrency queuing noise
        results = []
        for row in extracted_rows:
            results.append(await one(row))
        return results
    return await asyncio.gather(*(one(r) for r in extracted_rows))


async def run_fidelity_review(
    client: Mistral,
    turns_by_id: dict[str, dict],
    path_name: str,
    lang: str,
    extracted_rows: list[dict],
    translated_rows: list[dict] | None,
    *,
    is_bilingual: bool = False,
    is_pivot: bool = False,
) -> tuple[list[dict], dict]:
    """Strong-model fidelity audit (Mistral Large 4 — model review, not human bilingual review)."""
    tx_by_id = {r["turn_id"]: r for r in (translated_rows or [])}
    items = []
    for row in extracted_rows:
        tid = row["turn_id"]
        turn = turns_by_id[tid]
        if not turn["substantive"] or not row["claims"]:
            continue
        tx = tx_by_id.get(tid)
        entry = {
            "turn_id": tid,
            "tags": turn["tags"],
            "original_text": turn["text"],
            "extracted_claims": [
                {
                    "argument": c["argument"],
                    "argument_en": c.get("argument_en"),
                    "quote": c["quote"],
                    "stance": c["stance"],
                    "numbers": c["numbers"],
                    "topic": c["topic"],
                    "topic_en": c.get("topic_en"),
                }
                for c in row["claims"]
            ],
        }
        if tx and not tx.get("skipped_empty"):
            entry["translated_claims"] = [
                {
                    "argument_translated": tc["argument_translated"],
                    "topic_translated": tc["topic_translated"],
                }
                for tc in tx["claims"]
            ]
        items.append(entry)

    system = (
        "You are a strict bilingual political-debate fidelity auditor (model review, not human review). "
        "For EACH item, compare `original_text` against `extracted_claims` and (if present) `translated_claims`.\n"
        "Flag strictly and ONLY genuine substantive errors:\n"
        "- changed_verdict_or_stance: True if the claim reverses or distorts the speaker's core position/stance, "
        "states the speaker's claim as objective fact instead of reported speech, or invents a claim not in original_text.\n"
        "- changed_figure: True if ANY number, unit, magnitude (万/亿/万亿, млн/млрд, %, decimal comma, space-grouped thousands) "
        "is mistranslated, misconverted (e.g. 134.9万亿 -> 13.49 trillion or 134.9 billion), or if a speaker's self-corrected figure "
        "reports the WRONG pre-correction figure instead of the corrected final figure.\n"
        "- changed_negation: True if a negation is dropped, reversed, or its scope is distorted (e.g. 'not X, rather Y' turned into 'X').\n"
        "- quote_translated_in_place: True if `extracted_claims[].quote` was translated into another language instead of kept in original_text's language.\n"
        "Return one FidelityIssue per turn_id. Be rigorous and exact; do not invent nitpicks over minor phrasing."
    )

    # Batch in groups of 5 turns with max_tokens=8192 so reasoning chunks never truncate JSON output
    all_reviews: list[dict] = []
    usages: list[dict] = []
    batches = [items[i : i + 5] for i in range(0, len(items), 5)]
    sem = asyncio.Semaphore(5)

    async def review_batch(batch: list[dict]):
        user = f"PATH: {path_name} (lang={lang}, bilingual={is_bilingual}, pivot={is_pivot})\n\n" + json.dumps(batch, ensure_ascii=False)
        async with sem:
            parsed, usage, _ = await call_structured(
                client, REVIEW_MODEL, system, user, FidelityBatchReview, temperature=0.0, max_tokens=8192, reasoning_effort="low"
            )
        return parsed.model_dump()["reviews"], usage

    res_batches = await asyncio.gather(*(review_batch(b) for b in batches))
    for revs, u in res_batches:
        all_reviews.extend(revs)
        usages.append(u)
    return all_reviews, sum_usage(usages)


# --- Shuffled-replay stale-translation simulation ---


def source_hash_of(fields: dict) -> str:
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def fold_with_guard(events: list[dict], enforce_guard: bool = True) -> dict:
    """Simulates `live/server.py:fold()` with the planned `{revision, source_hash}` translation match rule."""
    content: dict[tuple[str, str], dict] = {}
    translations: dict[tuple[str, str, str], dict] = {}

    for ev in events:
        etype = ev["type"]
        if etype == "session.reset":
            content.clear()
            translations.clear()
        elif etype in ("claim", "check", "topic"):
            key = (etype, ev["id"])
            prev = content.get(key)
            # Monotonic revision guard for content updates under out-of-order replay
            if prev is None or ev["revision"] >= prev["revision"]:
                content[key] = ev
        elif etype == "claim.retract":
            content.pop(("claim", ev["id"]), None)
            translations.pop(("claim", ev["id"], "en"), None)
        elif etype == "translation":
            tkey = (ev["target_type"], ev["id"], ev["lang"])
            if not enforce_guard:
                translations[tkey] = ev
            else:
                prev_tx = translations.get(tkey)
                if prev_tx is None or ev["revision"] >= prev_tx["revision"]:
                    translations[tkey] = ev

    # Project rendered view: only attach translation when BOTH revision and source_hash match exactly
    rendered = {}
    stale_applied = 0
    for (etype, eid), cev in content.items():
        tx = translations.get((etype, eid, "en"))
        applied = None
        if tx is not None:
            if enforce_guard:
                if tx["revision"] == cev["revision"] and tx["source_hash"] == cev["source_hash"]:
                    applied = tx
            else:
                applied = tx
                if tx["revision"] != cev["revision"] or tx["source_hash"] != cev["source_hash"]:
                    stale_applied += 1
        rendered[(etype, eid)] = {"content": cev, "translation": applied}

    # Also verify no orphaned translation attached to a retracted claim
    if enforce_guard:
        for (etype, eid), rec in rendered.items():
            tx = rec["translation"]
            if tx is not None:
                if tx["revision"] != rec["content"]["revision"] or tx["source_hash"] != rec["content"]["source_hash"]:
                    stale_applied += 1
    return {"rendered_count": len(rendered), "stale_applied": stale_applied}


def run_stale_translation_simulation(n_shuffles: int = 500) -> dict:
    """Builds multi-revision claims, 4-stage fact-checks, topic refreshes, retractions & resets, then shuffles."""
    rng = random.Random(42)
    events: list[dict] = []

    # 10 claims (pass 1 -> pass 2 edit), 2 retracted
    for i in range(1, 11):
        cid = f"c_{i}_1"
        f1 = {"argument": f"Заявление {i} версия 1", "topic": "Бюджет"}
        h1 = source_hash_of(f1)
        f2 = {"argument": f"Заявление {i} версия 2 (исправлено)", "topic": "Бюджет"}
        h2 = source_hash_of(f2)
        events.append({"type": "claim", "id": cid, "revision": 1, "source_lang": "ru", "fields": f1, "source_hash": h1})
        events.append({"type": "translation", "target_type": "claim", "id": cid, "revision": 1, "source_hash": h1, "lang": "en", "fields": {"argument": f"Claim {i} v1"}, "model": SMALL_MODEL})
        events.append({"type": "claim", "id": cid, "revision": 2, "source_lang": "ru", "fields": f2, "source_hash": h2})
        # Deliberately omit rev 2 translation on odd claims to test pending fallback vs stale overwrite!
        if i % 2 == 0:
            events.append({"type": "translation", "target_type": "claim", "id": cid, "revision": 2, "source_hash": h2, "lang": "en", "fields": {"argument": f"Claim {i} v2"}, "model": SMALL_MODEL})
        # Also inject a corrupted-hash translation at revision 2!
        events.append({"type": "translation", "target_type": "claim", "id": cid, "revision": 2, "source_hash": "deadbeef00000000", "lang": "en", "fields": {"argument": f"CORRUPT {i}"}, "model": SMALL_MODEL})

    # 5 fact-checks publishing 4 revisions each (pending -> searching -> fast -> reviewed)
    verdicts = ["checking", "unverified", "misleading", "contradicted"]
    for i in range(1, 6):
        kid = f"c_{i}_1"
        for rev, st in enumerate(verdicts, start=1):
            fields = {"status": st, "summary": f"Итог {i}: {st}"}
            h = source_hash_of(fields)
            events.append({"type": "check", "id": kid, "revision": rev, "source_lang": "ru", "fields": fields, "source_hash": h})
            # Stale translations for rev 1..3 always arrive, rev 4 only on even ids
            if rev < 4 or i % 2 == 0:
                events.append({"type": "translation", "target_type": "check", "id": kid, "revision": rev, "source_hash": h, "lang": "en", "fields": {"summary": f"Verdict {i}: {st}"}, "model": SMALL_MODEL})

    # 3 topics refreshed 3 times
    for i in range(1, 4):
        tid = f"topic_{i}"
        for rev in range(1, 4):
            fields = {"summary": f"Тема {i} обновление {rev}"}
            h = source_hash_of(fields)
            events.append({"type": "topic", "id": tid, "revision": rev, "source_lang": "ru", "fields": fields, "source_hash": h})
            if rev <= 2:
                events.append({"type": "translation", "target_type": "topic", "id": tid, "revision": rev, "source_hash": h, "lang": "en", "fields": {"summary": f"Topic {i} refresh {rev}"}, "model": SMALL_MODEL})

    # Retractions for claims 9 & 10
    events.append({"type": "claim.retract", "id": "c_9_1", "revision": 3})
    events.append({"type": "claim.retract", "id": "c_10_1", "revision": 3})

    guarded_stale = 0
    unguarded_stale = 0
    for _ in range(n_shuffles):
        shuffled = list(events)
        rng.shuffle(shuffled)
        guarded_stale += fold_with_guard(shuffled, enforce_guard=True)["stale_applied"]
        unguarded_stale += fold_with_guard(shuffled, enforce_guard=False)["stale_applied"]

    # Also test reset boundary: events before reset + stale translation arriving after reset
    reset_stream = events[:10] + [{"type": "session.reset"}] + events[10:12] + [events[1]]
    reset_stale = fold_with_guard(reset_stream, enforce_guard=True)["stale_applied"]

    return {
        "n_events": len(events),
        "n_shuffles": n_shuffles,
        "guarded_stale_total": guarded_stale,
        "reset_boundary_stale": reset_stale,
        "unguarded_stale_total": unguarded_stale,
        "unguarded_stale_mean_per_replay": round(unguarded_stale / n_shuffles, 2),
    }


def summarize_path(
    name: str,
    extracted: list[dict],
    translated: list[dict] | None,
    reviews: list[dict],
    extract_model: str,
    translate_model: str | None,
    *,
    is_bilingual: bool = False,
    is_pivot: bool = False,
) -> dict:
    sub_rows = [r for r in extracted if r["substantive"]]
    rit_rows = [r for r in extracted if not r["substantive"]]
    admitted_sub = sum(1 for r in sub_rows if len(r["claims"]) > 0)
    ritual_rejected = sum(1 for r in rit_rows if len(r["claims"]) == 0)

    all_claims = [c for r in sub_rows for c in r["claims"]]
    q_exact = sum(1 for c in all_claims if c["_quote_exact"])
    q_cur = sum(1 for c in all_claims if c["_quote_current_locate"])
    q_sa = sum(1 for c in all_claims if c["_quote_script_aware_locate"])

    ext_times = [r["elapsed_s"] for r in sub_rows]
    tx_by_id = {r["turn_id"]: r for r in (translated or [])}
    tx_times = [tx_by_id[r["turn_id"]]["elapsed_s"] for r in sub_rows if r["turn_id"] in tx_by_id and not tx_by_id[r["turn_id"]].get("skipped_empty")]
    combined_times = [
        round(r["elapsed_s"] + tx_by_id[r["turn_id"]]["elapsed_s"], 3)
        for r in sub_rows
        if r["turn_id"] in tx_by_id and not tx_by_id[r["turn_id"]].get("skipped_empty")
    ]

    ext_usage = sum_usage([r["usage"] for r in extracted])
    tx_usage = sum_usage([r["usage"] for r in (translated or [])])

    if is_bilingual:
        native_p50, native_p95 = percentile(ext_times, 50), percentile(ext_times, 95)
        en_p50, en_p95 = native_p50, native_p95
    elif is_pivot:
        en_p50, en_p95 = percentile(ext_times, 50), percentile(ext_times, 95)
        native_p50, native_p95 = percentile(combined_times, 50), percentile(combined_times, 95)
    else:
        native_p50, native_p95 = percentile(ext_times, 50), percentile(ext_times, 95)
        en_p50, en_p95 = percentile(combined_times, 50), percentile(combined_times, 95)

    fid = {
        "reviewed_turns": len(reviews),
        "changed_verdict_or_stance": sum(1 for x in reviews if x["changed_verdict_or_stance"]),
        "changed_figure": sum(1 for x in reviews if x["changed_figure"]),
        "changed_negation": sum(1 for x in reviews if x["changed_negation"]),
        "quote_translated_in_place": sum(1 for x in reviews if x["quote_translated_in_place"]),
        "issues": [x for x in reviews if any((x["changed_verdict_or_stance"], x["changed_figure"], x["changed_negation"], x["quote_translated_in_place"]))],
    }

    cost = est_cost(extract_model, ext_usage) + (est_cost(translate_model, tx_usage) if translate_model else 0.0)
    return {
        "path": name,
        "extract_model": extract_model,
        "translate_model": translate_model,
        "substantive_turns": len(sub_rows),
        "substantive_admitted": admitted_sub,
        "substantive_admission_rate": round(admitted_sub / max(1, len(sub_rows)), 4),
        "ritual_turns": len(rit_rows),
        "ritual_rejected": ritual_rejected,
        "total_claims": len(all_claims),
        "quote_exact_rate": round(q_exact / max(1, len(all_claims)), 4),
        "quote_current_locate_rate": round(q_cur / max(1, len(all_claims)), 4),
        "quote_script_aware_locate_rate": round(q_sa / max(1, len(all_claims)), 4),
        "extract_p50_s": percentile(ext_times, 50),
        "extract_p95_s": percentile(ext_times, 95),
        "translate_warm_p50_s": percentile(tx_times, 50),
        "translate_warm_p95_s": percentile(tx_times, 95),
        "time_to_native_card_p50_s": native_p50,
        "time_to_native_card_p95_s": native_p95,
        "time_to_english_card_p50_s": en_p50,
        "time_to_english_card_p95_s": en_p95,
        "extract_usage": ext_usage,
        "translate_usage": tx_usage,
        "total_billed_tokens": ext_usage["total_tokens"] + tx_usage["total_tokens"],
        "est_cost_usd": round(cost, 5),
        "fidelity_model_review": fid,
    }


async def benchmark_language(client: Mistral, lang_code: str, lang_name: str, turns: list[dict], briefing: str, glossary: dict[str, str]) -> dict:
    print(f"\n=== Benchmarking {lang_code.upper()} ({len(turns)} turns) ===")
    turns_by_id = {t["id"]: t for t in turns}

    # Check current vs script-aware admission filter on the 28 substantive turns
    sub = [t for t in turns if t["substantive"]]
    cur_filter_admitted = sum(1 for t in sub if should_analyse(t))
    sa_filter_admitted = sum(1 for t in sub if script_aware_should_analyse(t))
    print(f"  Pre-LLM filter admission: current={cur_filter_admitted}/{len(sub)}, script_aware={sa_filter_admitted}/{len(sub)}")

    ckpt_path = ROOT / "_local/clips" / f"ckpt_{lang_code}.json"
    if ckpt_path.exists():
        print(f"  Resuming extraction+translation from {ckpt_path.name}...")
        ckpt = json.loads(ckpt_path.read_text())
        ext_native_small = ckpt["ext_native_small"]
        ext_native_med = ckpt["ext_native_med"]
        ext_bilingual_med = ckpt["ext_bilingual_med"]
        ext_pivot_med = ckpt["ext_pivot_med"]
        tx_small_on_small = ckpt["tx_small_on_small"]
        tx_small_on_med = ckpt["tx_small_on_med"]
        tx_med_on_med = ckpt["tx_med_on_med"]
        tx_pivot_to_native = ckpt["tx_pivot_to_native"]
        prewarm_wall_s = ckpt["prewarm_wall_s"]
        prewarm_latencies = ckpt["prewarm_latencies"]
    else:
        # Run all 4 extraction passes in parallel
        print("  Running extraction passes: native-small, native-medium, bilingual-medium, pivot-medium...")
        ext_native_small, ext_native_med, ext_bilingual_med, ext_pivot_med = await asyncio.gather(
            run_extract_path(client, turns, lang_code, lang_name, briefing, SMALL_MODEL, bilingual=False),
            run_extract_path(client, turns, lang_code, lang_name, briefing, MEDIUM_MODEL, bilingual=False),
            run_extract_path(client, turns, lang_code, lang_name, briefing, MEDIUM_MODEL, bilingual=True),
            run_extract_path(client, turns, lang_code, "English", briefing, MEDIUM_MODEL, bilingual=False),
        )

        # Warm sequential translation passes (for accurate warm p50/p95 single-request latency!)
        print("  Running warm sequential translation passes (Small & Medium)...")
        tx_small_on_small = await run_translate_stage(client, ext_native_small, lang_name, "English", glossary, SMALL_MODEL, concurrency=1)
        tx_small_on_med = await run_translate_stage(client, ext_native_med, lang_name, "English", glossary, SMALL_MODEL, concurrency=1)
        tx_med_on_med = await run_translate_stage(client, ext_native_med, lang_name, "English", glossary, MEDIUM_MODEL, concurrency=1)
        tx_pivot_to_native = await run_translate_stage(client, ext_pivot_med, "English", lang_name, {v: k for k, v in glossary.items()}, SMALL_MODEL, concurrency=1)

        # Also test eager prewarm concurrency (parallel fire of Mistral Small translation as soon as cards publish)
        print("  Testing eager prewarm (Mistral Small, concurrent)...")
        t_prewarm_0 = time.perf_counter()
        tx_prewarm = await run_translate_stage(client, ext_native_med, lang_name, "English", glossary, SMALL_MODEL, concurrency=6)
        prewarm_wall_s = round(time.perf_counter() - t_prewarm_0, 2)
        prewarm_latencies = [r["elapsed_s"] for r in tx_prewarm if not r.get("skipped_empty")]

        ckpt_path.parent.mkdir(parents=True, exist_ok=True)
        ckpt_path.write_text(json.dumps({
            "ext_native_small": ext_native_small,
            "ext_native_med": ext_native_med,
            "ext_bilingual_med": ext_bilingual_med,
            "ext_pivot_med": ext_pivot_med,
            "tx_small_on_small": tx_small_on_small,
            "tx_small_on_med": tx_small_on_med,
            "tx_med_on_med": tx_med_on_med,
            "tx_pivot_to_native": tx_pivot_to_native,
            "prewarm_wall_s": prewarm_wall_s,
            "prewarm_latencies": prewarm_latencies,
        }, ensure_ascii=False))

    # Strong-model fidelity review (Mistral Large 4)
    print(f"  Running strong-model fidelity review ({REVIEW_MODEL}, model review not human review)...")
    (rev_a1, u_r1), (rev_a2_s, u_r2), (rev_a2_m, u_r3), (rev_b, u_r4), (rev_c, u_r5) = await asyncio.gather(
        run_fidelity_review(client, turns_by_id, "a1_native_small_plus_small_tx", lang_code, ext_native_small, tx_small_on_small),
        run_fidelity_review(client, turns_by_id, "a2_native_med_plus_small_tx", lang_code, ext_native_med, tx_small_on_med),
        run_fidelity_review(client, turns_by_id, "a2_native_med_plus_med_tx", lang_code, ext_native_med, tx_med_on_med),
        run_fidelity_review(client, turns_by_id, "b_bilingual_med", lang_code, ext_bilingual_med, None, is_bilingual=True),
        run_fidelity_review(client, turns_by_id, "c_pivot_med_plus_small_tx", lang_code, ext_pivot_med, tx_pivot_to_native, is_pivot=True),
    )
    review_usage = sum_usage([u_r1, u_r2, u_r3, u_r4, u_r5])

    summaries = {
        "a1_native_small_lazy_small": summarize_path("a1_native_small_lazy_small", ext_native_small, tx_small_on_small, rev_a1, SMALL_MODEL, SMALL_MODEL),
        "a2_native_med_lazy_small": summarize_path("a2_native_med_lazy_small", ext_native_med, tx_small_on_med, rev_a2_s, MEDIUM_MODEL, SMALL_MODEL),
        "a2_native_med_lazy_med": summarize_path("a2_native_med_lazy_med", ext_native_med, tx_med_on_med, rev_a2_m, MEDIUM_MODEL, MEDIUM_MODEL),
        "b_bilingual_med": summarize_path("b_bilingual_med", ext_bilingual_med, None, rev_b, MEDIUM_MODEL, None, is_bilingual=True),
        "c_pivot_med_backtx_small": summarize_path("c_pivot_med_backtx_small", ext_pivot_med, tx_pivot_to_native, rev_c, MEDIUM_MODEL, SMALL_MODEL, is_pivot=True),
    }

    # Compute overhead deltas directly against Phase 0 thresholds:
    # - native p95 overhead: Path (a2) native-first vs English pivot extraction p95 (and 0s added translation overhead!)
    # - warm p95 lazy English overhead: translate_warm_p95_s
    med_native_p95 = summaries["a2_native_med_lazy_small"]["extract_p95_s"]
    med_pivot_p95 = summaries["c_pivot_med_backtx_small"]["extract_p95_s"]
    med_bilingual_p95 = summaries["b_bilingual_med"]["extract_p95_s"]

    overheads = {
        "native_first_added_translation_overhead_s": 0.0,
        "native_vs_pivot_extract_p95_delta_s": round((med_native_p95 or 0) - (med_pivot_p95 or 0), 3),
        "bilingual_vs_native_p95_delta_s": round((med_bilingual_p95 or 0) - (med_native_p95 or 0), 3),
        "lazy_en_warm_p95_small_s": summaries["a2_native_med_lazy_small"]["translate_warm_p95_s"],
        "lazy_en_warm_p95_med_s": summaries["a2_native_med_lazy_med"]["translate_warm_p95_s"],
        "eager_prewarm_small_p50_s": percentile(prewarm_latencies, 50),
        "eager_prewarm_small_p95_s": percentile(prewarm_latencies, 95),
        "eager_prewarm_small_wall_s": prewarm_wall_s,
    }

    return {
        "lang": lang_code,
        "pre_llm_filter": {
            "substantive_total": len(sub),
            "current_should_analyse_admitted": cur_filter_admitted,
            "current_should_analyse_rate": round(cur_filter_admitted / len(sub), 4),
            "script_aware_admitted": sa_filter_admitted,
            "script_aware_rate": round(sa_filter_admitted / len(sub), 4),
        },
        "summaries": summaries,
        "overheads": overheads,
        "review_model": REVIEW_MODEL,
        "review_note": "model review, not human bilingual review",
        "review_usage": review_usage,
        "review_est_cost_usd": est_cost(REVIEW_MODEL, review_usage),
        "raw": {
            "ext_native_small": ext_native_small,
            "ext_native_med": ext_native_med,
            "ext_bilingual_med": ext_bilingual_med,
            "ext_pivot_med": ext_pivot_med,
            "tx_small_on_small": tx_small_on_small,
            "tx_small_on_med": tx_small_on_med,
            "tx_med_on_med": tx_med_on_med,
            "tx_pivot_to_native": tx_pivot_to_native,
        },
    }


async def main():
    client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=180_000)

    # Record pinned model metadata from API
    models_resp = client.models.list()
    pinned_info = {}
    for mid in (SMALL_MODEL, MEDIUM_MODEL, REVIEW_MODEL, "mistral-medium-latest", "mistral-small-latest", "voxtral-mini-transcribe-realtime-3"):
        m = next((x for x in models_resp.data if x.id == mid), None)
        if m:
            pinned_info[mid] = {
                "id": m.id,
                "aliases": getattr(m, "aliases", None),
                "deprecation": str(getattr(m, "deprecation", None)),
            }

    ru_res = await benchmark_language(client, "ru", "Russian", RU_TURNS, RU_BRIEFING, RU_GLOSSARY)
    zh_res = await benchmark_language(client, "zh", "Simplified Chinese", ZH_TURNS, ZH_BRIEFING, ZH_GLOSSARY)
    stale_sim = run_stale_translation_simulation(n_shuffles=500)

    # Total estimated spend across generation benchmark
    total_cost = ru_res["review_est_cost_usd"] + zh_res["review_est_cost_usd"]
    for lang_res in (ru_res, zh_res):
        for s in lang_res["summaries"].values():
            total_cost += s["est_cost_usd"]

    summary_payload = {
        "pinned_models": pinned_info,
        "stale_translation_simulation": stale_sim,
        "est_total_benchmark_cost_usd": round(total_cost, 4),
        "ru": {k: v for k, v in ru_res.items() if k != "raw"},
        "zh": {k: v for k, v in zh_res.items() if k != "raw"},
    }
    (RESULTS_DIR / "generation_benchmark_summary.json").write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2)
    )
    (RESULTS_DIR / "generation_benchmark_raw_ru.json").write_text(
        json.dumps(ru_res["raw"], ensure_ascii=False, indent=2)
    )
    (RESULTS_DIR / "generation_benchmark_raw_zh.json").write_text(
        json.dumps(zh_res["raw"], ensure_ascii=False, indent=2)
    )
    print("\nSaved results under scripts/lang_spike/results/")

    print("\n=== GENERATION & FIDELITY SUMMARY ===")
    for lang_code, lres in (("RU", ru_res), ("ZH", zh_res)):
        print(f"\n--- {lang_code} (pre-LLM filter: current={lres['pre_llm_filter']['current_should_analyse_admitted']}/28, script_aware={lres['pre_llm_filter']['script_aware_admitted']}/28) ---")
        print(f"  Overheads: {lres['overheads']}")
        for pname, s in lres["summaries"].items():
            f = s["fidelity_model_review"]
            print(
                f"  {pname:28s} | adm={s['substantive_admitted']}/{s['substantive_turns']} ({s['substantive_admission_rate']:.0%}) "
                f"| q_sa={s['quote_script_aware_locate_rate']:.0%} (cur={s['quote_current_locate_rate']:.0%}) "
                f"| nat p50/p95={s['time_to_native_card_p50_s']}/{s['time_to_native_card_p95_s']}s "
                f"| en p50/p95={s['time_to_english_card_p50_s']}/{s['time_to_english_card_p95_s']}s "
                f"| tx_p95={s['translate_warm_p95_s']}s "
                f"| tok={s['total_billed_tokens']} "
                f"| fid(v/f/n/q)={f['changed_verdict_or_stance']}/{f['changed_figure']}/{f['changed_negation']}/{f['quote_translated_in_place']}"
            )
    print("\n=== STALE TRANSLATION SIMULATION ===")
    print(stale_sim)
    print(f"\nEstimated generation+review API spend: ${total_cost:.4f}")


if __name__ == "__main__":
    asyncio.run(main())
