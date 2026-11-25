"""Offline evaluation of D1 (Q->A, CLARITY) and D5 (commitments) on the hand-labelled sets in
eval_data/ (Hansard: Commons PMQs, Cabinet Office questions, Business of the House, Lords oral
questions, a Public Bill Committee; and the Spanish TV debate in demo/). Calls Mistral.

    uv run --no-sync python -m despatch.analysis.evaluate                        # both tasks, medium
    uv run --no-sync python -m despatch.analysis.evaluate --task qa --models mistral-medium-latest,mistral-large-latest

Runs the real pipeline (QATracker / CommitmentTracker), not a bare classifier: a pair the tracker
does not find counts as an error ("none"). Predictions are saved under _local/analysis-eval/.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from .commitments import CommitmentTracker, has_commitment_cue
from .house import house_context
from .qa import CLARITY, EVASION_TYPES, QATracker

HERE = Path(__file__).parent
ROOT = HERE.parents[2]
DATA = HERE / "eval_data"
OUT = ROOT / "_local/analysis-eval"
LEVELS = ("clear_reply", "ambivalent", "clear_non_reply")
KINDS = ("write", "publish", "meet", "legislate", "fund", "review", "other")


# -- metrics -------------------------------------------------------------------------------------
def macro_f1(pairs: list[tuple[str, str]], labels: tuple[str, ...]) -> float:
    """Macro-F1 over the gold `labels` (a prediction outside them, e.g. 'none', only costs recall)."""
    f1s = []
    for c in labels:
        tp = sum(1 for g, p in pairs if g == c and p == c)
        fp = sum(1 for g, p in pairs if g != c and p == c)
        fn = sum(1 for g, p in pairs if g == c and p != c)
        if tp + fp + fn == 0:
            continue
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    return sum(f1s) / len(f1s) if f1s else 0.0


def accuracy(pairs: list[tuple[str, str]]) -> float:
    return sum(g == p for g, p in pairs) / len(pairs) if pairs else 0.0


def confusion(pairs: list[tuple[str, str]], labels: tuple[str, ...], short: dict[str, str] | None = None) -> str:
    cols = list(labels) + sorted({p for _, p in pairs} - set(labels))
    rows = [g for g in labels if any(x == g for x, _ in pairs)]
    name = (lambda x: (short or {}).get(x, x))
    width = max(len(name(c)) for c in cols + rows) + 1
    head = "gold \\ pred".ljust(width) + "".join(name(c)[:9].rjust(10) for c in cols)
    lines = [head]
    counts = Counter(pairs)
    for g in rows:
        lines.append(name(g).ljust(width) + "".join(str(counts[(g, c)] or ".").rjust(10) for c in cols))
    return "\n".join(lines)


def latency(values: list[float]) -> str:
    if not values:
        return "n/a"
    v = sorted(values)
    p90 = v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))]
    return f"mean {statistics.mean(v):.1f}s · p50 {statistics.median(v):.1f}s · p90 {p90:.1f}s · n={len(v)}"


SHORT = {"Partial/half-answer": "Partial", "Declining to answer": "Declining", "Claims ignorance": "Ignorance",
         "Clarification": "Clarif.", "clear_reply": "clear", "clear_non_reply": "non-reply"}


# -- D1 ------------------------------------------------------------------------------------------
def _key(name: str) -> str:
    return re.sub(r"[^a-z]", "", (name or "").lower())


def as_turns(item: dict) -> list[dict]:
    out = []
    for i, t in enumerate(item["turns"]):
        t0 = float(t.get("t_start", i * 60.0))
        t1 = float(t.get("t_end", t0 + max(5.0, len(t["text"].split()) / 2.5)))
        side = t.get("side") or ("chair" if t.get("party") == "Speaker" else None)
        out.append({"type": "turn", "id": t["id"], "session": "eval", "speaker": t["speaker"],
                    "party": t.get("party"), "member_id": t.get("member_id"), "side": side,
                    "speaker_key": _key(t["speaker"]), "t_start": t0, "t_end": t1, "text": t["text"]})
    return out


def load(name: str, split: str) -> list[dict]:
    items = [json.loads(line) for line in (DATA / name).open()]
    return [i for i in items if split == "all" or i.get("split", "dev") == split]


async def run_qa(model: str, concurrency: int, split: str = "all") -> dict:
    items = load("qa.jsonl", split)
    sem = asyncio.Semaphore(concurrency)

    async def one(item: dict) -> dict:
        turns = as_turns(item)
        last = item["answer_turn_ids"][-1]
        tracker = QATracker("eval", house=house_context(item["house"], item["lang"]), model=model)
        for t in turns:
            tracker.observe(t)
            if t["id"] == last:
                break
        answer = next(t for t in turns if t["id"] == last)
        async with sem:
            t0 = time.perf_counter()
            try:
                events = await tracker.analyse(answer)
                error = None
            except Exception as exc:  # noqa: BLE001
                events, error = [], f"{type(exc).__name__}: {exc}"
            seconds = time.perf_counter() - t0
        hit = next((e for e in events if e["type"] == "qa" and e["question_turn_id"] == item["question_turn_id"]), None)
        return {"id": item["id"], "source": item["source"], "gold": item["gold"]["evasion_type"],
                "pred": hit["evasion_type"] if hit else "none", "seconds": seconds, "error": error,
                "called": bool(tracker.candidates(answer)), "event": hit, "note": item.get("note")}

    results = await asyncio.gather(*(one(i) for i in items))
    pos = [r for r in results if r["gold"] != "none"]
    neg = [r for r in results if r["gold"] == "none"]
    fine = [(r["gold"], r["pred"]) for r in pos]
    coarse = [(CLARITY[r["gold"]], CLARITY.get(r["pred"], "none")) for r in pos]
    quotes = [r["event"] for r in pos if r["event"]]
    report = {
        "model": model, "split": split, "items": len(results), "positives": len(pos), "negatives": len(neg),
        "pair_recall": sum(r["pred"] != "none" for r in pos) / len(pos) if pos else 0.0,
        "negatives_rejected": sum(r["pred"] == "none" for r in neg) / len(neg) if neg else None,
        "clarity_accuracy": accuracy(coarse), "clarity_macro_f1": macro_f1(coarse, LEVELS),
        "evasion_accuracy": accuracy(fine), "evasion_macro_f1": macro_f1(fine, EVASION_TYPES),
        "answer_quote_verified": sum(bool(e["answer_quote"]) for e in quotes) / len(quotes) if quotes else None,
        "errors": sum(bool(r["error"]) for r in results),
        "latency": latency([r["seconds"] for r in results if r["called"] and not r["error"]]),
        "by_source": {s: accuracy([(CLARITY[r["gold"]], CLARITY.get(r["pred"], "none")) for r in pos if r["source"] == s])
                      for s in sorted({r["source"] for r in pos})},
        "results": results,
    }
    report["confusion_clarity"] = confusion(coarse, LEVELS, SHORT)
    report["confusion_evasion"] = confusion(fine, EVASION_TYPES, SHORT)
    return report


def print_qa(r: dict) -> None:
    print(f"\n=== D1 Q->A · {r['model']} · split {r['split']} · {r['positives']} pairs + {r['negatives']} pairing negatives")
    print(f"pair found (recall)        {r['pair_recall']:.2f}")
    if r["negatives_rejected"] is not None:
        print(f"negatives rejected         {r['negatives_rejected']:.2f}")
    print(f"clarity (3) accuracy       {r['clarity_accuracy']:.2f}   macro-F1 {r['clarity_macro_f1']:.2f}")
    print(f"evasion (9) accuracy       {r['evasion_accuracy']:.2f}   macro-F1 {r['evasion_macro_f1']:.2f}")
    if r["answer_quote_verified"] is not None:
        print(f"answer quote verified      {r['answer_quote_verified']:.2f}")
    print(f"clarity accuracy by source {', '.join(f'{k} {v:.2f}' for k, v in r['by_source'].items())}")
    print(f"latency per answer         {r['latency']}   errors {r['errors']}")
    print("\nclarity confusion:\n" + r["confusion_clarity"])
    print("\nevasion confusion:\n" + r["confusion_evasion"])


# -- D5 ------------------------------------------------------------------------------------------
_W = re.compile(r"\w+", re.U)


def overlap(a: str, b: str) -> float:
    x, y = set(_W.findall(a.lower())), set(_W.findall(b.lower()))
    return len(x & y) / min(len(x), len(y)) if x and y else 0.0


def _near(text: str, a: str, b: str, gap: int = 40) -> bool:
    """The two quotes are the same or adjacent spans of the turn (the same pledge, quoted differently)."""
    i, j = text.find(a), text.find(b)
    if i < 0 or j < 0:
        return False
    return i <= j + len(b) + gap and j <= i + len(a) + gap


def match(gold: list[dict], pred: list[dict], text: str = "", threshold: float = 0.5) -> list[tuple[dict, dict]]:
    """One-to-one: a prediction matches a gold commitment if their quotes share most words or are
    overlapping/adjacent spans of the turn."""
    pairs, used = [], set()
    for g in gold:
        best, score = None, 0.0
        for i, p in enumerate(pred):
            if i in used:
                continue
            s = overlap(g["quote"], p["quote"])
            if s < threshold and not _near(text, g["quote"], p["quote"]):
                continue
            s = max(s, 0.01)
            if s > score:
                best, score = i, s
        if best is not None:
            used.add(best)
            pairs.append((g, pred[best]))
    return pairs


def due_ok(g: str | None, p: str | None) -> bool:
    if not g or not p:
        return not g and not p
    return overlap(g, p) >= 0.5


async def run_commitments(model: str, concurrency: int, split: str = "all") -> dict:
    items = load("commitments.jsonl", split)
    sem = asyncio.Semaphore(concurrency)

    async def one(item: dict) -> dict:
        turn = as_turns({"turns": [item["turn"]]})[0]
        tracker = CommitmentTracker("eval", house=house_context(item["house"], item["lang"]), model=model)
        called = tracker.should_analyse(turn)
        async with sem:
            t0 = time.perf_counter()
            try:
                events = [e for e in await tracker.analyse(turn) if e["type"] == "commitment"]
                error = None
            except Exception as exc:  # noqa: BLE001
                events, error = [], f"{type(exc).__name__}: {exc}"
            seconds = time.perf_counter() - t0
        return {"id": item["id"], "source": item["source"], "gold": item["gold"], "pred": events, "called": called,
                "cue": has_commitment_cue(item["turn"]["text"]), "seconds": seconds, "error": error}

    results = await asyncio.gather(*(one(i) for i in items))
    n_gold = sum(len(r["gold"]) for r in results)
    n_pred = sum(len(r["pred"]) for r in results)
    texts = {i["id"]: i["turn"]["text"] for i in items}
    matched = [m for r in results for m in match(r["gold"], r["pred"], texts[r["id"]])]
    tp = len(matched)
    prec, rec = (tp / n_pred if n_pred else 0.0), (tp / n_gold if n_gold else 0.0)
    kinds = [(g["kind"], p["kind"]) for g, p in matched]
    report = {
        "model": model, "split": split, "turns": len(results), "gold": n_gold, "predicted": n_pred, "matched": tp,
        "precision": prec, "recall": rec, "f1": 2 * prec * rec / (prec + rec) if prec + rec else 0.0,
        "empty_turns_clean": sum(not r["pred"] for r in results if not r["gold"]) / max(1, sum(not r["gold"] for r in results)),
        "prefilter_recall": sum(r["cue"] for r in results if r["gold"]) / max(1, sum(bool(r["gold"]) for r in results)),
        "kind_accuracy": accuracy(kinds), "kind_macro_f1": macro_f1(kinds, KINDS),
        "firmness_accuracy": accuracy([(g["firmness"], p["firmness"]) for g, p in matched]),
        "due_accuracy": sum(due_ok(g["due"], p["due"]) for g, p in matched) / tp if tp else 0.0,
        "errors": sum(bool(r["error"]) for r in results),
        "latency": latency([r["seconds"] for r in results if r["called"] and not r["error"]]),
        "results": results,
    }
    report["confusion_kind"] = confusion(kinds, KINDS)
    report["confusion_firmness"] = confusion([(g["firmness"], p["firmness"]) for g, p in matched], ("firm", "soft"))
    return report


def print_commitments(r: dict) -> None:
    print(f"\n=== D5 commitments · {r['model']} · split {r['split']} · {r['turns']} turns, {r['gold']} gold commitments")
    print(f"detection  precision {r['precision']:.2f}  recall {r['recall']:.2f}  F1 {r['f1']:.2f}  "
          f"(predicted {r['predicted']}, matched {r['matched']})")
    print(f"turns without commitments left empty {r['empty_turns_clean']:.2f} · cue prefilter recall {r['prefilter_recall']:.2f}")
    print(f"kind (7) accuracy {r['kind_accuracy']:.2f}  macro-F1 {r['kind_macro_f1']:.2f} · "
          f"firmness accuracy {r['firmness_accuracy']:.2f} · due accuracy {r['due_accuracy']:.2f}")
    print(f"latency per analysed turn {r['latency']}   errors {r['errors']}")
    print("\nkind confusion (matched):\n" + r["confusion_kind"])
    print("\nfirmness confusion (matched):\n" + r["confusion_firmness"])


async def main() -> None:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", choices=("qa", "commitments", "all"), default="all")
    ap.add_argument("--models", default="mistral-medium-latest")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--split", choices=("dev", "heldout", "all"), default="all",
                    help="dev = the set the prompts were revised on; heldout = labelled afterwards, never tuned on")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    summary = []
    for model in [m.strip() for m in args.models.split(",") if m.strip()]:
        if args.task in ("qa", "all"):
            r = await run_qa(model, args.concurrency, args.split)
            print_qa(r)
            (OUT / f"qa-{model}-{args.split}.json").write_text(json.dumps(r, indent=1, ensure_ascii=False))
            summary.append(("qa", model, args.split, r["clarity_accuracy"], r["clarity_macro_f1"], r["evasion_macro_f1"], r["latency"]))
        if args.task in ("commitments", "all"):
            r = await run_commitments(model, args.concurrency, args.split)
            print_commitments(r)
            (OUT / f"commitments-{model}-{args.split}.json").write_text(json.dumps(r, indent=1, ensure_ascii=False))
            summary.append(("commitments", model, args.split, r["f1"], r["kind_macro_f1"], r["firmness_accuracy"], r["latency"]))
    print("\nsummary")
    for row in summary:
        print("  " + " · ".join(f"{x:.2f}" if isinstance(x, float) else str(x) for x in row))


if __name__ == "__main__":
    asyncio.run(main())
