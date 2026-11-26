"""Measure the fact-checker against the hand-labelled verdict set (verdicts.jsonl), and D8's ordering.

    uv run --no-sync python -m despatch.factcheck.eval_set.run --config base        # current checker, no E1/E2
    uv run --no-sync python -m despatch.factcheck.eval_set.run --config official    # with fact sheets and official sources
    uv run --no-sync python -m despatch.factcheck.eval_set.run --config dual        # official + DESPATCH_DUAL_CHECK
    uv run --no-sync python -m despatch.factcheck.eval_set.run --priority           # D8 only: free, no API calls

Each claim runs the full editor path (`worker.investigate`, official retriever, no web search), as
offline_verify_2019 does. Uses real API calls; tokens are counted per model and priced with PRICES (USD per
million tokens, list prices as assumed on 2026-11-26; override with DESPATCH_PRICE_<MODEL>=in,out).
Results go to _local/eval-verdicts/<config>.json.
"""

import argparse
import asyncio
import json
import os
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from dotenv import load_dotenv

HERE = Path(__file__).parent
ROOT = HERE.parents[3]
OUT = ROOT / "_local/eval-verdicts"
STATUSES = ("supported", "contradicted", "misleading", "context", "unverified")
PRICES = {"mistral-large-4": (0.5, 1.5), "mistral-large-latest": (0.5, 1.5), "mistral-medium-latest": (0.4, 2.0), "mistral-small-latest": (0.1, 0.3)}


def rows() -> list[dict]:
    return [json.loads(line) for line in (HERE / "verdicts.jsonl").read_text().splitlines() if line.strip()]


def price(model: str) -> tuple[float, float]:
    raw = os.getenv("DESPATCH_PRICE_" + model.upper().replace("-", "_"))
    if raw:
        a, b = raw.split(",")
        return float(a), float(b)
    return PRICES.get(model, (0.5, 1.5))


class Meter:
    def __init__(self, mistral):
        self.usage = defaultdict(Counter)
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

    def cost(self) -> float:
        return round(sum(c["prompt"] / 1e6 * price(m)[0] + c["completion"] / 1e6 * price(m)[1] for m, c in self.usage.items()), 4)


def score(results: list[dict]) -> dict:
    def acc(items):
        return {"n": len(items), "accuracy": round(sum(r["status"] == r["label"] for r in items) / len(items), 3) if items else None}
    done = [r for r in results if "status" in r]
    sure = [r for r in done if not r["uncertain"]]
    negative = [r for r in done if r["label"] in ("contradicted", "misleading")]
    confusion = Counter(f"{r['label']}->{r['status']}" for r in done)
    return {"all": acc(done), "certain_labels_only": acc(sure),
            "by_label": {lab: acc([r for r in done if r["label"] == lab]) for lab in STATUSES if any(r["label"] == lab for r in done)},
            "negatives_caught": sum(r["status"] in ("contradicted", "misleading") for r in negative), "negatives": len(negative),
            "false_alarms": sum(r["status"] in ("contradicted", "misleading") and r["label"] not in ("contradicted", "misleading") for r in done),
            "unverified": sum(r["status"] == "unverified" for r in done),
            "errors": [r for r in results if "error" in r],
            "confusion": dict(sorted(confusion.items()))}


async def run(config: str, limit: int, concurrency: int) -> dict:
    load_dotenv(ROOT / ".env")
    os.environ["DESPATCH_OFFICIAL"] = "0" if config == "base" else "1"
    os.environ["DESPATCH_DUAL_CHECK"] = "1" if config == "dual" else "0"
    from mistralai.client import Mistral
    from despatch.factcheck import worker
    worker.OFFICIAL = config != "base"
    worker.DUAL_CHECK = config == "dual"
    items = rows()[:limit]
    mistral = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
    meter = Meter(mistral)
    slots = asyncio.Semaphore(concurrency)
    started_all = time.perf_counter()
    async with httpx.AsyncClient(headers={"User-Agent": "DespatchFactCheck/0.2"}) as client:
        async def one(item):
            async with slots:
                started = time.perf_counter()
                base = {"id": item["id"], "label": item["label"], "uncertain": item["uncertain"], "claim": item["claim"]["argument"][:160]}
                try:
                    verdict = await worker.investigate(client, mistral, item["claim"], item["turn"], retriever="official", extra=[])
                except Exception as error:      # noqa: BLE001
                    return {**base, "error": f"{type(error).__name__}: {str(error)[:200]}"}
                panel = verdict.panel or {}
                return {**base, "status": verdict.status, "confidence": verdict.confidence, "mode": panel.get("mode"),
                        "a": panel.get("a"), "b": panel.get("b"), "sources": [s.url for s in verdict.sources],
                        "official_sources": sum(any(k in s.url for k in ("ons.gov.uk", "questions-statements", "bills.parliament", "legislation.gov.uk", "hansard.parliament", "europa.eu", "ine.es")) for s in verdict.sources),
                        "seconds": round(time.perf_counter() - started, 1)}
        results = await asyncio.gather(*(one(item) for item in items))
    report = {"config": config, "n": len(items), **score(results), "cost_usd": meter.cost(),
              "usage": {m: dict(c) for m, c in meter.usage.items()}, "wall_seconds": round(time.perf_counter() - started_all, 1),
              "median_seconds": sorted(r.get("seconds", 0) for r in results)[len(results) // 2], "rows": results}
    if config == "dual":
        done = [r for r in results if r.get("a")]
        report["checker_a_alone"] = round(sum(r["a"] == r["label"] for r in done) / len(done), 3) if done else None
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{config}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    return report


# ------------------------------------------------------------------------------------ D8
def priority_report() -> dict:
    """Does D8 put the labelled false/misleading claims earlier than arrival order does?

    For each sitting, claims arrive in speech order (t_audio). Under load, the worker serves the highest-scored
    claim first. We compare where the negatives land: mean percentile rank (0 = first, 1 = last) by arrival vs
    by D8 score, and average precision of the negatives at the top of the queue. A simulated burst (all of a
    sitting's claims queued at once, 2 checker slots, 60 s per check) gives the wait before each negative starts.
    """
    from despatch.factcheck.priority import worthiness
    by_sitting = defaultdict(list)
    for r in rows():
        by_sitting[r["claim"]["session"][:10]].append(r)

    def ranks(items, key):
        order = sorted(items, key=key)
        n = len(order)
        return {r["id"]: (i / (n - 1) if n > 1 else 0.0) for i, r in enumerate(order)}, order

    def ap(order):
        hits, total = 0, 0.0
        for i, r in enumerate(order, 1):
            if r["label"] in ("contradicted", "misleading"):
                hits += 1
                total += hits / i
        return total / hits if hits else None

    out, arrival_pct, d8_pct, arrival_wait, d8_wait, aps = {}, [], [], [], [], {"arrival": [], "d8": []}
    for day, items in sorted(by_sitting.items()):
        negatives = [r for r in items if r["label"] in ("contradicted", "misleading")]
        if not negatives or len(items) < 2:
            continue
        score = {r["id"]: worthiness(r["claim"], (r.get("turn") or {}).get("role")).score for r in items}
        ra, oa = ranks(items, lambda r: (r["claim"].get("t_audio") or 0, r["id"]))
        rd, od = ranks(items, lambda r: (-score[r["id"]], r["claim"].get("t_audio") or 0))
        wait = lambda order, r: (order.index(r) // 2) * 60
        for r in negatives:
            arrival_pct.append(ra[r["id"]])
            d8_pct.append(rd[r["id"]])
            arrival_wait.append(wait(oa, r))
            d8_wait.append(wait(od, r))
        aps["arrival"].append(ap(oa))
        aps["d8"].append(ap(od))
        out[day] = {"claims": len(items), "negatives": len(negatives),
                    "negative_rank_arrival": [round(ra[r["id"]], 2) for r in negatives],
                    "negative_rank_d8": [round(rd[r["id"]], 2) for r in negatives],
                    "ap_arrival": round(ap(oa), 3), "ap_d8": round(ap(od), 3)}
    mean = lambda xs: round(sum(xs) / len(xs), 3) if xs else None
    return {"sittings": out, "negatives": len(arrival_pct),
            "mean_percentile_arrival": mean(arrival_pct), "mean_percentile_d8": mean(d8_pct),
            "mean_ap_arrival": mean(aps["arrival"]), "mean_ap_d8": mean(aps["d8"]),
            "burst_wait_s_arrival": mean(arrival_wait), "burst_wait_s_d8": mean(d8_wait)}


def priority_logged(hubs: Path) -> dict:
    """The same comparison on every logged sitting, with the checker's own final verdicts standing in for labels
    (contradicted/misleading = negative). Proxy labels: they measure ordering, not truth."""
    import sqlite3
    from despatch.factcheck.priority import worthiness
    pct_a, pct_d, n_claims, n_neg, sittings = [], [], 0, 0, 0
    for db_path in sorted(hubs.glob("hub-*.sqlite3")):
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        for (session,) in db.execute("SELECT DISTINCT session FROM events WHERE type='claim'"):
            claims, checks, turns = {}, {}, {}
            for (body,) in db.execute("SELECT body FROM events WHERE session=? ORDER BY seq", (session,)):
                e = json.loads(body)
                if e["type"] == "session.reset":
                    claims, checks, turns = {}, {}, {}
                elif e["type"] == "turn":
                    turns[e["id"]] = e
                elif e["type"] == "claim" and e.get("checkable"):
                    claims[e["id"]] = e
                elif e["type"] == "check" and e.get("final") is not False:
                    checks[e["claim_id"]] = e["status"]
            items = [c for c in claims.values() if c["id"] in checks]
            negatives = [c for c in items if checks[c["id"]] in ("contradicted", "misleading")]
            if len(items) < 2 or not negatives:
                continue
            sittings += 1
            n_claims += len(items)
            n_neg += len(negatives)
            score = {c["id"]: worthiness(c, (turns.get(c["turn_id"]) or {}).get("role")).score for c in items}
            arrival = sorted(items, key=lambda c: c.get("t_audio") or 0)
            d8 = sorted(items, key=lambda c: (-score[c["id"]], c.get("t_audio") or 0))
            for c in negatives:
                pct_a.append(arrival.index(c) / (len(items) - 1))
                pct_d.append(d8.index(c) / (len(items) - 1))
    mean = lambda xs: round(sum(xs) / len(xs), 3) if xs else None
    return {"sittings": sittings, "claims": n_claims, "negatives": n_neg,
            "mean_percentile_arrival": mean(pct_a), "mean_percentile_d8": mean(pct_d),
            "negatives_in_first_quarter_arrival": round(sum(x <= 0.25 for x in pct_a) / len(pct_a), 3) if pct_a else None,
            "negatives_in_first_quarter_d8": round(sum(x <= 0.25 for x in pct_d) / len(pct_d), 3) if pct_d else None}


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", choices=("base", "official", "dual"))
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--priority", action="store_true")
    p.add_argument("--hubs", type=Path, help="with --priority: also the logged sittings in these hub-log copies")
    args = p.parse_args()
    if args.priority:
        report = priority_report()
        if args.hubs:
            report["logged_sittings_proxy_labels"] = priority_logged(args.hubs)
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "priority.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
    if args.config:
        report = asyncio.run(run(args.config, args.limit, args.concurrency))
        print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main()
