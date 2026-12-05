"""Run the Phase 0 fidelity dataset through the production analyzer and translator.

Run from the repository root with `uv run --no-sync python -m scripts.lang_e2e.release_gate`.
"""

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from mistralai.client import Mistral
from mistralai.client.errors import SDKError
from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

from despatch.analysis.analyzer import TurnAnalyzer, should_analyse
from despatch.analysis.llm import NATIVE_PINNED_MODEL, _text_of
from despatch.live.sessions import SessionConfig
from despatch.translate import RevisionTracker, TranslatorService
from scripts.lang_spike.turns_dataset import RU_BRIEFING, RU_GLOSSARY, RU_TURNS, ZH_BRIEFING, ZH_GLOSSARY, ZH_TURNS

from .usage import Usage

RESULTS = Path(__file__).with_name("results")
REVIEW_MODEL = "mistral-large-4"
DATASETS = {"ru": (RU_TURNS, RU_BRIEFING, RU_GLOSSARY), "zh": (ZH_TURNS, ZH_BRIEFING, ZH_GLOSSARY)}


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


# Same criteria, model, reasoning setting and batch size as the Phase 0 reviewer.
REVIEW_PROMPT = (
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


async def review_batch(client, lang, batch):
    user = f"PATH: a2_native_med_plus_small_tx (lang={lang}, bilingual=False, pivot=False)\n\n"
    for attempt in range(3):
        try:
            response = await client.chat.complete_async(
                model=REVIEW_MODEL, reasoning_effort="low", temperature=0.0, max_tokens=8192,
                response_format=response_format_from_pydantic_model(FidelityBatchReview),
                messages=[{"role": "system", "content": REVIEW_PROMPT},
                          {"role": "user", "content": user + json.dumps(batch, ensure_ascii=False)}],
            )
            reviews = FidelityBatchReview.model_validate_json(_text_of(response.choices[0].message.content)).reviews
            if sorted(review.turn_id for review in reviews) != sorted(item["turn_id"] for item in batch):
                raise ValueError("Model review did not return exactly one result per supplied turn")
            return [review.model_dump() for review in reviews]
        except SDKError as error:
            if error.status_code not in {429, 500, 502, 503, 504, 520} or attempt == 2:
                raise
            logging.warning("%s model review returned HTTP %s. Retrying the same batch.", lang, error.status_code)
            await asyncio.sleep(60 if error.status_code == 520 else 5 * (attempt + 1))
        except ValueError:
            if attempt == 2:
                raise
            logging.warning("%s model review response was incomplete (%s). Retrying the same batch.",
                            lang, response.choices[0].finish_reason)


async def extract_and_translate(lang, client):
    dataset, briefing, glossary = DATASETS[lang]
    session = f"phase0-{lang}"
    cfg = SessionConfig(id=session, title="Phase 0 benchmark", house="", date="", clip_start_utc="",
                        video="", parliamentlive_event=None, chair="", government_parties=(),
                        briefing=briefing, source_language=lang)
    analyzer = TurnAnalyzer.from_session(cfg, model=NATIVE_PINNED_MODEL, graph_projection=False)
    translator = TranslatorService(mistral=client, sessions_fn=lambda: {session: cfg},
                                   primary_model="mistral-small-2603", fallback_model=NATIVE_PINNED_MODEL,
                                   explicit_glossaries={session: glossary})
    revisions = RevisionTracker()
    sem = asyncio.Semaphore(4)

    async def analyse(turn):
        async with sem:
            claims = [revisions.stamp(event.model_dump(), lang) for event in await analyzer.analyse(turn)
                      if event.type == "claim"]
            return {"turn": turn, "admitted": should_analyse(turn), "claims": claims}

    turns = [{**turn, "session": session} for turn in dataset]
    for turn in turns:
        analyzer.observe(turn)
    rows = await asyncio.gather(*(analyse(turn) for turn in turns))

    async def translate(row):
        row["translations"] = await asyncio.gather(*(
            translator.translate_event(claim, "en", publish=False) for claim in row["claims"]
        ))

    await asyncio.gather(*(translate(row) for row in rows))
    return rows


async def evaluate(lang, client, previous=None):
    rows = previous["turns"] if previous else await extract_and_translate(lang, client)
    prior_reviews = previous["reviews"] if previous else []
    completed = {row["turn_id"] for row in prior_reviews}
    items = []
    for row in rows:
        turn, claims = row["turn"], row["claims"]
        if not turn["substantive"] or not claims:
            continue
        items.append({
            "turn_id": turn["id"], "tags": turn["tags"], "original_text": turn["text"],
            "extracted_claims": [{k: claim.get(k) for k in ("argument", "argument_en", "quote", "stance",
                                                           "numbers", "topic", "topic_en")} for claim in claims],
            "translated_claims": [{"argument_translated": tx["fields"]["argument"],
                                   "topic_translated": tx["fields"]["topic"],
                                   "quote_en": tx["fields"].get("quote_en")} if tx and tx.get("status") != "failed" else None
                                  for tx in row["translations"]],
        })
    review_sem = asyncio.Semaphore(5)

    async def review(batch):
        async with review_sem:
            return await review_batch(client, lang, batch)

    remaining = [items[i:i + 5] for i in range(0, len(items), 5)
                 if any(item["turn_id"] not in completed for item in items[i:i + 5])]
    batches = await asyncio.gather(*(review(batch) for batch in remaining), return_exceptions=True)
    reviews = {item["turn_id"]: item for item in prior_reviews}
    for batch in batches:
        if isinstance(batch, list):
            reviews.update({item["turn_id"]: item for item in batch})
    reviews = sorted(reviews.values(), key=lambda review: review["turn_id"])
    unreviewed = sorted({item["turn_id"] for item in items} - {row["turn_id"] for row in reviews})
    review_errors = [{"type": type(batch).__name__, "status": getattr(batch, "status_code", None)}
                     for batch in batches if isinstance(batch, BaseException)]
    substantive = [row for row in rows if row["turn"]["substantive"]]
    changes = {field: sum(review[field] for review in reviews) for field in (
        "changed_verdict_or_stance", "changed_figure", "changed_negation", "quote_translated_in_place"
    )}
    quotes = [(claim["quote"], row["turn"]["text"]) for row in rows for claim in row["claims"]]
    matched = sum(bool(quote) and quote in turn for quote, turn in quotes)
    admitted = sum(row["admitted"] for row in substantive)
    missing = sum(tx is None or tx.get("status") == "failed" for row in rows for tx in row["translations"])
    return {
        "language": lang, "analyzer_model": NATIVE_PINNED_MODEL, "translator_model": "mistral-small-2603",
        "translator_fallback_model": NATIVE_PINNED_MODEL,
        "review_model": REVIEW_MODEL, "review_method": "Model review, reasoning effort low",
        "reviewed_turns": len(reviews), "unreviewed_turn_ids": unreviewed, "review_errors": review_errors,
        "substantive_turns": len(substantive), "admitted": admitted,
        "ritual_turns_with_claims": [row["turn"]["id"] for row in rows if not row["turn"]["substantive"] and row["claims"]],
        "substantive_turns_without_claims": [row["turn"]["id"] for row in substantive if not row["claims"]],
        "quotes_total": len(quotes), "quotes_exact": matched, "translations_missing": missing, **changes,
        "thresholds": {**{field: value == 0 and bool(reviews) and not unreviewed for field, value in changes.items()},
                       "quote_matches": bool(quotes) and matched == len(quotes),
                       "turn_admission": admitted / len(substantive) >= 0.95,
                       "translation_coverage": missing == 0 and len(items) >= len(substantive) * 0.95},
        "reviews": reviews, "turns": rows,
    }


async def main(languages, resume_review):
    load_dotenv()
    client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
    RESULTS.mkdir(exist_ok=True)
    results = []
    for lang in languages:
        output = RESULTS / f"release_gate_{lang}.json"
        previous = json.loads(output.read_text()) if resume_review else None
        meter = Usage(limit=2.0)
        try:
            with meter.record():
                result = await evaluate(lang, client, previous)
        except Exception as error:
            if resume_review:
                raise
            logging.exception("%s evaluation stopped before model review", lang)
            result = {"language": lang, "error": type(error).__name__, "thresholds": {"completed": False}}
        spend = meter.report()
        if previous:
            spend["estimated_model_usd"] += previous["spend"]["estimated_model_usd"]
            for model, counts in previous["spend"]["model_usage"].items():
                current = spend["model_usage"].setdefault(model, {})
                for key, value in counts.items():
                    current[key] = current.get(key, 0) + value
        result["spend"] = spend
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        print(lang, {k: v for k, v in result.items() if k not in {"turns", "reviews"}}, flush=True)
        results.append(result)
    return 0 if all(all(result["thresholds"].values()) for result in results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("languages", nargs="*", default=["zh", "ru"])
    parser.add_argument("--resume-review", action="store_true", help="Retry incomplete review batches from saved results")
    args = parser.parse_args()
    if set(args.languages) - DATASETS.keys():
        parser.error("choose ru or zh")
    raise SystemExit(asyncio.run(main(args.languages, args.resume_review)))
