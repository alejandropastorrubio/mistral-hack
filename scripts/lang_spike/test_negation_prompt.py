"""Targeted follow-up verification: does adding an explicit contrastive-negation rule
to the Phase 3 native analyzer prompt eliminate the `zh_28` (`不是X，而是Y`) omission
found in the baseline generation benchmark, without hurting RU or ZH admission/quotes?

Preserves `results/generation_benchmark_summary.json` untouched and writes
`results/negation_prompt_followup.json`.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from dotenv import load_dotenv
from mistralai.client import Mistral

from generation_benchmark import (
    MEDIUM_MODEL,
    REVIEW_MODEL,
    SMALL_MODEL,
    est_cost,
    run_extract_path,
    run_fidelity_review,
    run_translate_stage,
    summarize_path,
)
from despatch.analysis.analyzer import _term_key
from despatch.analysis.postprocess import slugify
import generation_benchmark as gb
from turns_dataset import RU_TURNS, ZH_BRIEFING, ZH_GLOSSARY, ZH_TURNS

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = Path(__file__).resolve().parent / "results"
load_dotenv(ROOT / ".env")


def measure_phase1_baseline_bugs() -> dict:
    """Quantify how current src/despatch/analysis/ behaves on extracted RU & ZH claims."""
    out = {}
    for lang in ("ru", "zh"):
        raw = json.loads((RESULTS_DIR / f"generation_benchmark_raw_{lang}.json").read_text())
        ext = raw["ext_native_med"]
        total_ctx = 0
        dropped_by_term_key = 0
        total_claims = 0
        non_ascii_topic_id = 0
        slug_collapsed_to_other = 0
        for row in ext:
            for c in row["claims"]:
                total_claims += 1
                tid = c.get("topic_id") or ""
                if any(ord(ch) > 127 for ch in tid):
                    non_ascii_topic_id += 1
                if slugify(tid or c.get("topic") or "") == "other":
                    slug_collapsed_to_other += 1
                for n in c.get("context", []):
                    total_ctx += 1
                    if not _term_key(n["term"]):
                        dropped_by_term_key += 1
        out[lang] = {
            "total_claims": total_claims,
            "total_context_notes": total_ctx,
            "context_notes_dropped_by_current_term_key": dropped_by_term_key,
            "context_drop_rate": round(dropped_by_term_key / max(1, total_ctx), 4),
            "non_ascii_topic_ids": non_ascii_topic_id,
            "topic_ids_collapsed_to_other": slug_collapsed_to_other,
        }
    return out


async def main():
    phase1_bugs = measure_phase1_baseline_bugs()
    print("=== PHASE 1 BASELINE BUGS ON NATIVE CLAIMS ===")
    print(json.dumps(phase1_bugs, indent=2))

    # Strengthen NATIVE_ADDENDUM with explicit contrastive-negation rule and re-test ZH a2_native_med_lazy_small
    gb.NATIVE_ADDENDUM = (
        gb.NATIVE_ADDENDUM
        + "\n- CONTRASTIVE NEGATIONS: When a speaker uses a contrastive negation "
        "(e.g. '不是X，而是Y', '并不是反对X，而是反对Y', 'не X, а Y', 'not X, rather Y'), "
        "NEVER omit the negated half X or turn 'not opposing X' into 'supporting X'. "
        "Preserve BOTH the negation X and the positive contrast Y explicitly in `argument`."
    )

    client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=180_000)
    print("\nRunning ZH native-medium + small-translator with contrastive-negation prompt rule...")
    ext_zh = await run_extract_path(client, ZH_TURNS, "zh", "Simplified Chinese", ZH_BRIEFING, MEDIUM_MODEL, bilingual=False)
    tx_zh = await run_translate_stage(client, ext_zh, "Simplified Chinese", "English", ZH_GLOSSARY, SMALL_MODEL, concurrency=1)
    turns_by_id = {t["id"]: t for t in ZH_TURNS}
    reviews, rev_usage = await run_fidelity_review(client, turns_by_id, "a2_native_med_lazy_small_negation_rule", "zh", ext_zh, tx_zh)
    summary = summarize_path("a2_native_med_lazy_small_negation_rule", ext_zh, tx_zh, reviews, MEDIUM_MODEL, SMALL_MODEL)
    rev_cost = est_cost(REVIEW_MODEL, rev_usage)

    payload = {
        "phase1_baseline_bugs": phase1_bugs,
        "zh_negation_prompt_followup": summary,
        "review_usage": rev_usage,
        "review_est_cost_usd": rev_cost,
        "total_followup_cost_usd": round(summary["est_cost_usd"] + rev_cost, 5),
        "zh_17_and_zh_28_samples": {
            tid: {
                "ext": next(r["claims"] for r in ext_zh if r["turn_id"] == tid),
                "tx": next(r["claims"] for r in tx_zh if r["turn_id"] == tid),
            }
            for tid in ("zh_17", "zh_28")
        },
    }
    out_path = RESULTS_DIR / "negation_prompt_followup.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    print(f"Saved {out_path}")
    f = summary["fidelity_model_review"]
    print(
        f"ZH followup: adm={summary['substantive_admitted']}/{summary['substantive_turns']} "
        f"| q_sa={summary['quote_script_aware_locate_rate']:.0%} "
        f"| fid(v/f/n/q)={f['changed_verdict_or_stance']}/{f['changed_figure']}/{f['changed_negation']}/{f['quote_translated_in_place']} "
        f"| tx_p95={summary['translate_warm_p95_s']}s | cost=${payload['total_followup_cost_usd']:.4f}"
    )
    if f["issues"]:
        print("Issues:", f["issues"])


if __name__ == "__main__":
    asyncio.run(main())
