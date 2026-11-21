"""Replay the full transcript through the real pipeline and write a manual review sheet.

    uv run --no-sync python -m despatch.graph.review                       # no model: deterministic checks only
    uv run --no-sync python -m despatch.graph.review --provider mistral    # real extraction + summaries

Input: every turn in fixtures/turns_pmqs_2026-11-18.jsonl (83 real PMQs turns), sent
through the turns path (our extractor) or, with `--inputs claims`, through Block 2
(`despatch.analysis.analyse_turns`) and then the claims path.

Output: demo/review_sheet.md and demo/review_sheet.json.
- Deterministic checks (always run): ledger states, pending/failed chunks, chunks with
  no contributions and why, attribution/scope invariants, figure-fidelity flags on
  bullets, near-duplicate category labels.
- A review sample covering short follow-ups, long interventions, sparse speech (unknown
  speakers), topic changes and returning subjects, mostly OUTSIDE the welfare segment
  (380-560 s) that the prompts and tests were written around. Each sample has the
  speech, the extracted contributions with evidence, their assignments, and checkboxes
  for a human reviewer: missed contributions, wrong topic/subtopic, duplicate
  categories, wrong speaker, unsupported summary content, pending/failed.
- Semantic results are only reported for a real model run. Without one the sheet says
  PENDING; it never marks a semantic check as passed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from . import fidelity
from .engine import LiveGraph
from .models import speaker_of
from .summarizers import FallbackSummarizer
from .taxonomy import _tokens

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
TURNS = ROOT / "fixtures" / "turns_pmqs_2026-11-18.jsonl"
TUNING_WINDOW = (380.0, 560.0)


def _near_duplicates(labels: list[tuple[str, str]]) -> list[dict]:
    out = []
    for i, (ka, la) in enumerate(labels):
        for kb, lb in labels[i + 1:]:
            ta, tb = _tokens(la), _tokens(lb)
            if ta and tb and len(ta & tb) / len(ta | tb) >= 0.4:
                out.append({"a": la, "b": lb, "ids": [ka, kb]})
    return out


def _sample(turns: list[dict], trace: list[dict]) -> list[tuple[str, dict]]:
    by_id = {t["id"]: t for t in turns}
    subst = [t for t in turns if t.get("party") != "Speaker" and len(t["text"].split()) >= 2]
    outside = [t for t in subst if not (TUNING_WINDOW[0] <= t["t_start"] <= TUNING_WINDOW[1])]
    picks: list[tuple[str, dict]] = []
    seen: set[str] = set()

    def add(why, t):
        if t and t["id"] not in seen:
            seen.add(t["id"])
            picks.append((why, t))

    for t in sorted(outside, key=lambda t: len(t["text"].split()))[:3]:
        add("short follow-up", t)
    for t in sorted(outside, key=lambda t: -len(t["text"].split()))[:3]:
        add("long intervention", t)
    for t in [t for t in outside if (t.get("speaker") or "").startswith("Unknown")][:3]:
        add("sparse speech / unknown speaker", t)
    topics_by_turn: dict[str, set[str]] = {}
    for r in trace:
        topics_by_turn.setdefault(r["chunk_id"], set()).add(r["topic_id"])
    if topics_by_turn:
        last: dict[str, set[str]] = {}
        first_seen: dict[str, float] = {}
        for t in sorted(turns, key=lambda t: t["t_start"]):
            tops = topics_by_turn.get(t["id"], set()) - {"unsorted-speech"}
            spk = t.get("speaker")
            if tops and spk in last and last[spk] and not (tops & last[spk]):
                add("topic change by the same speaker", t)
            for tp in tops:
                if tp in first_seen and t["t_start"] - first_seen[tp] > 300:
                    add("returning subject", t)
                first_seen.setdefault(tp, t["t_start"])
            if tops:
                last[spk] = tops
    else:
        for t in [by_id.get(x) for x in ("t_0060", "t_0064")]:
            add("topic change / returning subject (needs model topics; picked by position)", t)
    return picks[:14]


async def run(args) -> dict:
    turns = sorted((json.loads(l) for l in TURNS.read_text().splitlines() if l.strip()),
                   key=lambda t: t["t_start"])
    real = args.provider == "mistral"
    if real and not os.getenv("MISTRAL_API_KEY"):
        raise SystemExit("--provider mistral needs MISTRAL_API_KEY in .env")
    if real:
        from .extraction import MistralExtractor
        from .summarizers import MistralSummarizer
        summarizer, extractor = MistralSummarizer(), MistralExtractor()
    else:
        summarizer, extractor = FallbackSummarizer(), None
    logs: list[str] = []
    g = LiveGraph(summarizer, extractor=extractor, log=logs.append, timeout=args.timeout)
    if args.inputs == "claims":
        if not real:
            raise SystemExit("--inputs claims runs Block 2 with the model; use --provider mistral")
        from despatch.analysis import analyse_turns  # Block 2 (read-only use)
        claims = await analyse_turns(turns, session=turns[0]["session"])
        for c in claims:
            await g.ingest(c.model_dump())
    else:
        for t in turns:
            await g.ingest(t)
    await g.drain(timeout=args.drain_timeout)
    await g.close()
    session = turns[0]["session"]
    snap, trace = g.snapshot(session), g.trace(session)
    state = g._sessions[session]
    pipeline = snap["pipeline"]

    invariant_errors, fidelity_flags = [], []
    for n in snap["nodes"]:
        if n["kind"] != "mp":
            continue
        for cid in n["source_claim_ids"]:
            c = state.claims[cid]
            if speaker_of(c).speaker_id != n["speaker_id"] or c.topic_id != n["topic_id"]:
                invariant_errors.append({"card": n["id"], "source": cid})
        if n["summary_source"] == "model":
            for b in n["bullets"]:
                src = " ".join(f"{state.claims[i].argument} {state.claims[i].quote or ''}" for i in b["source_claim_ids"])
                if (p := fidelity.issues(b["text"], src)):
                    fidelity_flags.append({"card": n["id"], "bullet": b["text"], "issues": p})
    subs = [(n["id"], n["label"]) for n in snap["nodes"] if n["kind"] == "subtopic"]
    tops = [(n["id"], n["label"]) for n in snap["nodes"] if n["kind"] == "topic"]
    samples = []
    for why, t in _sample(turns, trace):
        rows = [r for r in trace if r["chunk_id"] == t["id"]]
        samples.append({
            "why": why, "turn_id": t["id"], "speaker": t.get("speaker"), "t_start": t["t_start"],
            "outside_tuning_window": not (TUNING_WINDOW[0] <= t["t_start"] <= TUNING_WINDOW[1]),
            "words": len(t["text"].split()), "text": t["text"],
            "ledger": [e for e in pipeline["ledger"] if e["chunk_id"] == t["id"]],
            "contributions": [{k: r[k] for k in ("point", "evidence", "topic_id", "subtopic_id", "basis",
                                                 "assignment", "referent", "mp_node_id")} for r in rows],
            "diagnostics": pipeline["diagnostics"].get(t["id"], {}),
        })
    return {
        "provider": args.provider, "inputs": args.inputs,
        "semantic_evaluation": "real model run: review the samples below" if real else
                               "PENDING: no live model run (MISTRAL_API_KEY not set). Nothing semantic is passed.",
        "counts": {"turns": len(turns), "topics": len(tops), "subtopics": len(subs),
                   "cards": sum(n["kind"] == "mp" for n in snap["nodes"]), "contributions": len(trace),
                   "ledger_states": dict(Counter(e["state"] for e in pipeline["ledger"]))},
        "pending_or_failed": [e for e in pipeline["ledger"] if e["state"] in ("pending", "processing", "failed")],
        "no_contributions": pipeline["no_contributions"],
        "invariant_errors": invariant_errors, "fidelity_flags": fidelity_flags,
        "near_duplicate_categories": {"topics": _near_duplicates(tops), "subtopics": _near_duplicates(subs)},
        "samples": samples, "log_tail": logs[-20:],
    }


def _markdown(r: dict) -> str:
    L = [f"# Graph review sheet ({r['provider']}, inputs: {r['inputs']})", "",
         f"**Semantic evaluation:** {r['semantic_evaluation']}", "",
         "## Deterministic checks", "",
         f"- Counts: {r['counts']}",
         f"- Pending or failed chunks: {len(r['pending_or_failed'])}",
         f"- Chunks with no accepted contributions: {len(r['no_contributions'])} "
         f"(reasons: {dict(Counter(x['reason'] for x in r['no_contributions']))})",
         f"- Attribution/scope invariant errors: {len(r['invariant_errors'])}",
         f"- Figure-fidelity flags on model bullets: {len(r['fidelity_flags'])}",
         f"- Near-duplicate category labels: {r['near_duplicate_categories']}", "",
         "## Review sample", "",
         "Tick each box after reading the speech and its contributions.", ""]
    for i, s in enumerate(r["samples"], 1):
        L += [f"### {i}. {s['turn_id']} · {s['speaker']} · {s['t_start']:.0f}s · {s['words']} words · {s['why']}"
              + (" · outside the tuning window" if s["outside_tuning_window"] else ""), "",
              "> " + s["text"][:700].replace("\n", " ") + ("…" if len(s["text"]) > 700 else ""), "",
              f"Ledger: {[(e['state'], e['reason']) for e in s['ledger']]}", ""]
        if s["contributions"]:
            L.append("| Point | Evidence | Topic › subtopic | Basis | Assignment |")
            L.append("|---|---|---|---|---|")
            for c in s["contributions"]:
                L.append(f"| {c['point']} | “{c['evidence']}” | {c['topic_id']} › {c['subtopic_id']} | "
                         f"{c['basis'] or '-'} | {c['assignment'] or '-'} |")
        else:
            L.append("_No contributions._")
        d = s["diagnostics"]
        if d.get("dropped") or d.get("unassigned"):
            L.append(f"\nDropped: {d.get('dropped')}  \nUnassigned sentences: {d.get('unassigned')}")
        L += ["", "- [ ] No substantive contribution missed", "- [ ] Topic and subtopic correct",
              "- [ ] No duplicate category", "- [ ] Speaker attribution correct",
              "- [ ] Summary content supported by the speech", "- [ ] Not pending or failed", ""]
    return "\n".join(L)


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="python -m despatch.graph.review")
    ap.add_argument("--provider", choices=["fallback", "mistral"], default="fallback")
    ap.add_argument("--inputs", choices=["chunks", "claims"], default="chunks")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--drain-timeout", type=float, default=900.0)
    ap.add_argument("--out", default=str(HERE / "demo" / "review_sheet"))
    args = ap.parse_args()
    report = asyncio.run(run(args))
    Path(args.out + ".json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    Path(args.out + ".md").write_text(_markdown(report))
    print(report["semantic_evaluation"])
    print({k: report["counts"][k] for k in ("turns", "topics", "subtopics", "cards", "contributions")},
          "ledger:", report["counts"]["ledger_states"])
    print(f"invariant errors: {len(report['invariant_errors'])}, fidelity flags: {len(report['fidelity_flags'])}, "
          f"no-contribution chunks: {len(report['no_contributions'])}, samples: {len(report['samples'])}")
    print(f"written {args.out}.md and .json")
    return 1 if report["invariant_errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
