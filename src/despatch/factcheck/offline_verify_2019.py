"""Evaluate the two-checker panel, quote checks and confidence on the labelled 15 January 2019 claims.

Runs the live full-editor path (`investigate`, official retriever, no web search) on each claim of
demo_2019/claims.jsonl and compares it with demo_2019/checks.jsonl. Those labels are mistral-large-4 research over
the full primary-source passages, with a guardrail, and were not reviewed by a person: agreement with them measures
consistency with a slower, fuller reading, not truth.

    uv run --no-sync python -m despatch.factcheck.offline_verify_2019 [--limit 21]

Uses real API calls (about 2-3 chat calls per claim). Writes demo_2019/verify_eval.json.
"""

import argparse
import asyncio
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from dotenv import load_dotenv
from mistralai.client import Mistral

from . import worker

HERE = Path(__file__).parent / "demo_2019"
BUCKETS = ((0.0, 0.5, "low (<0.5)"), (0.5, 0.75, "medium (0.5-0.75)"), (0.75, 1.01, "high (>=0.75)"))


def rows(name):
    return [json.loads(line) for line in (HERE / name).read_text(encoding="utf-8").splitlines() if line.strip()]


class Meter:
    """Counts tokens and calls per model around chat.complete_async."""

    def __init__(self, mistral):
        self.usage = defaultdict(lambda: Counter())
        original = mistral.chat.complete_async

        async def counted(*args, **kwargs):
            response = await original(*args, **kwargs)
            usage = getattr(response, "usage", None)
            bucket = self.usage[kwargs.get("model")]
            bucket["calls"] += 1
            bucket["prompt"] += getattr(usage, "prompt_tokens", 0) or 0
            bucket["completion"] += getattr(usage, "completion_tokens", 0) or 0
            return response

        mistral.chat.complete_async = counted


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=21)
    parser.add_argument("--concurrency", type=int, default=3)
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")
    claims = rows("claims.jsonl")[: min(args.limit, 60)]
    labels = {row["claim_id"]: row["status"] for row in rows("checks.jsonl")}
    turns = {row["id"]: row for row in rows("turns.jsonl")}
    mistral = Mistral()
    meter = Meter(mistral)
    slots = asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient(headers={"User-Agent": "DespatchFactCheck/0.1"}) as client:
        async def one(claim):
            async with slots:
                started = time.perf_counter()
                try:
                    verdict = await worker.investigate(client, mistral, claim, turns.get(claim["turn_id"]), retriever="official", extra=[])
                except Exception as error:
                    return {"claim_id": claim["id"], "error": f"{type(error).__name__}: {str(error)[:200]}"}
                panel = verdict.panel or {}
                return {"claim_id": claim["id"], "label": labels.get(claim["id"]), "status": verdict.status, "confidence": verdict.confidence,
                        "mode": panel.get("mode"), "a": panel.get("a"), "b": panel.get("b"), "disagreement": verdict.disagreement,
                        "sources": len(verdict.sources), "quotes_found": sum(bool(s.quote_found) for s in verdict.sources),
                        "quotes_not_found": sum(s.quote_found is False for s in verdict.sources), "seconds": round(time.perf_counter() - started, 1)}

        results = await asyncio.gather(*(one(claim) for claim in claims))
    done = [row for row in results if "error" not in row and row["label"]]
    accuracy = lambda key: round(sum(row[key] == row["label"] for row in done if row.get(key)) / max(1, sum(bool(row.get(key)) for row in done)), 3)
    buckets = []
    for low, high, name in BUCKETS:
        inside = [row for row in done if low <= (row["confidence"] or 0) < high]
        buckets.append({"bucket": name, "n": len(inside), "accuracy": round(sum(row["status"] == row["label"] for row in inside) / len(inside), 3) if inside else None,
                        "mean_confidence": round(sum(row["confidence"] for row in inside) / len(inside), 3) if inside else None})
    seconds = sorted(row["seconds"] for row in done)
    report = {
        "n_claims": len(claims), "n_scored": len(done), "errors": [row for row in results if "error" in row],
        "accuracy_final": accuracy("status"), "accuracy_checker_a_alone": accuracy("a"), "accuracy_checker_b_alone": accuracy("b"),
        "panel_modes": Counter(row["mode"] for row in done), "disagreements": sum(bool(row["disagreement"]) for row in done),
        "by_confidence": buckets, "median_seconds": seconds[len(seconds) // 2] if seconds else None,
        "sources_quote_found": sum(row["quotes_found"] for row in done), "sources_quote_not_found": sum(row["quotes_not_found"] for row in done),
        "usage_by_model": {model: dict(counts) for model, counts in meter.usage.items()},
        "label_note": "Labels are unreviewed mistral-large-4 research over fuller passages (demo_2019/checks.jsonl).",
        "rows": results,
    }
    (HERE / "verify_eval.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "rows"}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
