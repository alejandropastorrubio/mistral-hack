"""End-to-end trace over a SYNTHETIC raw-turn fixture (correctness pack, prompt 08).

    uv run --no-sync python -m despatch.graph.e2e                      # scripted extractor (plumbing)
    uv run --no-sync python -m despatch.graph.e2e --provider mistral   # real model (semantic checks)

People, IDs, timings and speech in `demo/e2e_synthetic_turns.jsonl` are invented test
data (labelled "(synthetic)"); nothing there is a real parliamentary statement.

Two kinds of checks:
- plumbing: state, attribution, revision and replay invariants. Meaningful with any provider.
- semantic: topic/subtopic grouping and context resolution. With the scripted extractor
  they only show the plumbing carries a correct proposal through; they are reported as
  "pending (needs a real model)" unless `--provider mistral` actually ran.
Writes `demo/e2e_report.json` (or --report PATH).
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from .engine import LiveGraph
from .extraction import ExtractRequest, Proposal
from .reducer import apply_patch, as_sorted, empty
from .summarizers import FallbackSummarizer

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "demo" / "e2e_synthetic_turns.jsonl"
SESSION = "e2e-synthetic"


def _p(topic, sub, point, evidence, topic_id=None, sub_id=None):
    return Proposal(topic_id, topic, sub_id, sub, point, evidence)


# What a correct extractor would propose for each synthetic chunk (keyed by a text
# fragment). Test double only: it exercises validation, registry, attribution,
# revision and patch plumbing, NOT language understanding.
SCRIPT: dict[str, list[Proposal]] = {
    "clear funding plan. We also": [
        _p("Housing", "Programme funding", "Said the housing programme needs a clear funding plan.",
           "The housing programme needs a clear funding plan"),
        _p("Housing", "Construction skills", "Said more construction apprenticeships are needed.",
           "We also need more construction apprenticeships")],
    "how much goes to construction training": [
        _p(None, None, "Asked how much of the housing programme goes to construction training.",
           "how much goes to construction training", "housing", "construction-skills"),
        _p("Housing", "Rents and affordability", "Asked what happens to rents in the meantime.",
           "what happens to rents in the meantime", "housing")],
    "GP appointments take too long. Separately": [
        _p("Health", "GP appointments", "Said GP appointments take too long.", "GP appointments take too long"),
        _p("Education", "Classroom support", "Said teachers need more classroom support.",
           "teachers need more classroom support")],
    "more primary-care appointments": [
        _p(None, None, "Said health services need more primary-care appointments.",
           "Health services need more primary-care appointments", "health", "gp-appointments")],
    "We will build 100,000 homes": [
        _p(None, None, "Quoted the Minister as saying 100,000 homes would be built and asked when the "
                       "housing funding plan will be published.",
           "I asked when the housing funding plan will be published", "housing", "programme-funding")],
    "how that will be funded": [
        _p(None, None, "Asked the Minister to explain how that will be funded.",
           "Can the Minister explain how that will be funded", "housing", "programme-funding")],
    "accessible homes": [
        _p("Housing", "Accessible homes", "Said the housing programme must include accessible homes.",
           "The housing programme must include accessible homes", "housing")],
    "Rural rail services": [
        _p("Transport", "Rural rail", "Said rural rail services need a reliable timetable.",
           "Rural rail services need a reliable timetable")],
    "ignore the schema": [
        _p("Education", "School funding", "Asked about funding for local schools.",
           "My question concerns funding for local schools", "education")],
    "Primary-care waiting times": [
        _p(None, None, "Said GP appointments take too long.", "GP appointments take too long",
           "health", "gp-appointments"),
        _p(None, None, "Said primary-care waiting times need attention.",
           "Primary-care waiting times need attention", "health", "gp-appointments")],
}


class ScriptedExtractor:
    name = "scripted"

    def __init__(self):
        self.calls: list[ExtractRequest] = []

    async def extract(self, req: ExtractRequest) -> list[Proposal]:
        self.calls.append(req)
        key = next((k for k in SCRIPT if k in req.text), None)
        return copy.deepcopy(SCRIPT.get(key, []))


def _cards(snap):
    return {n["id"]: n for n in snap["nodes"] if n["kind"] == "mp"}


def _labels(snap, speaker_id):
    """(topic label, subtopic label) pairs for one person's cards, lower-case."""
    by_id = {n["id"]: n for n in snap["nodes"]}
    out = set()
    for n in _cards(snap).values():
        if n["speaker_id"] == speaker_id:
            sub = by_id[n["parent"]]
            out.add((by_id[sub["parent"]]["label"].lower(), sub["label"].lower()))
    return out


def _has(pairs, alternatives: str) -> bool:
    """True if any (topic, subtopic) label pair mentions one of the |-separated words."""
    words = alternatives.split("|")
    return any(any(w in " ".join(pair) for w in words) for pair in pairs)


async def run(provider: str) -> dict:
    events = [json.loads(l) for l in FIXTURE.read_text().splitlines() if l.strip()]
    patches: list[dict] = []
    if provider == "mistral":
        from .extraction import MistralExtractor
        from .summarizers import MistralSummarizer
        extractor, summarizer = MistralExtractor(), MistralSummarizer()
    else:
        extractor, summarizer = ScriptedExtractor(), FallbackSummarizer()
    logs: list[str] = []
    g = LiveGraph(summarizer, extractor=extractor, log=logs.append, on_patch=patches.append, timeout=60)
    step_patches: dict[str, int] = {}
    for ev in events:
        step = ev.pop("e2e_step")
        before = len(patches)
        await g.ingest(copy.deepcopy(ev))
        await g.drain(timeout=180)
        step_patches[step] = step_patches.get(step, 0) + len(patches) - before
    await g.close()
    snap = g.snapshot(SESSION)
    cards = _cards(snap)
    replay = empty()
    for p in patches:
        apply_patch(replay, p)
    replay = as_sorted(replay)
    alice, bob, cara, dana = "speaker:9001", "speaker:9002", "speaker:9003", "speaker:9004"
    chunks_of = lambda sid: {t for n in cards.values() if n["speaker_id"] == sid for t in n["turn_ids"]}
    trace = g.trace(SESSION)
    rows_for = lambda chunk: [r for r in trace if r["chunk_id"] == chunk]

    plumbing = {
        "01 chair procedure creates no card": not any("speaker" in n["speaker_id"] and "name-mr-speaker" in n["speaker_id"]
                                                      for n in cards.values())
                                              and snap["pipeline"]["diagnostics"]["e2e_t01"]["source"].startswith("skipped"),
        "06 quoting the Minister creates no extra participant":
            {n["speaker_id"] for n in cards.values()} <= {alice, bob, cara, dana} | {n["speaker_id"] for n in cards.values()
                                                                                     if "unknown" in n["speaker_id"]},
        "08/09 same unstable label, separate people": "e2e_t09" in chunks_of("speaker:unknown-turn-e2e_t09")
                                                      and "e2e_t08" not in chunks_of("speaker:unknown-turn-e2e_t09"),
        "10 identity fix moves only item 8 to Dana": chunks_of(dana) == {"e2e_t08"}
                                                     and not any(n["speaker_id"] == "speaker:unknown-turn-e2e_t08" for n in cards.values()),
        "11 quoted instructions create no relation edge": {e["kind"] for e in snap["edges"]} <= {"subtopic_of", "spoke_on"},
        "12 correction removes obsolete classroom content from item 4":
            not any("e2e_t04" in n["turn_ids"] and ("classroom" in json.dumps(n["bullets"]).lower()) for n in cards.values()),
        "13 transport duplicates change nothing": step_patches.get("13-dup", 0) == 0,
        "13 repeated speech at another id stays a distinct source": any(
            n["speaker_id"] == cara and {"e2e_t05", "e2e_t13"} <= set(n["turn_ids"]) for n in cards.values()),
        "every bullet cites only its own card's sources": all(
            {i for b in n["bullets"] for i in b["source_claim_ids"]} <= set(n["source_claim_ids"]) for n in cards.values()),
        "replaying all patches reproduces the snapshot": replay["nodes"] == snap["nodes"] and replay["edges"] == snap["edges"],
        "only topic/subtopic/mp nodes": {n["kind"] for n in snap["nodes"]} <= {"topic", "subtopic", "mp"},
        "no pending work after the run": snap["pending_jobs"] == 0 and g.pending_jobs() == 0,
    }
    a, b, c = _labels(snap, alice), _labels(snap, bob), _labels(snap, cara)
    semantic = {
        "02 Alice: housing funding and construction skills": _has(a, "fund") and _has(a, "apprentice|skill|construction|training"),
        "03 Bob reuses the training subject and keeps rents separate": _has(b, "rent|afford") and _has(b, "apprentice|skill|construction|training"),
        "04 Alice: health and education separable": _has(a, "health|gp|primary") and _has(a, "education|school|teach|classroom"),
        "05 Cara reuses the health subject with her own card": _has(c, "health|gp|primary")
            and any(n["speaker_id"] == cara for n in cards.values()),
        "07 follow-up routed by context, not Alice's earlier topic": any(
            r["topic_id"] != "unsorted-speech" and "hous" in r["topic_id"] for r in rows_for("e2e_t07"))
            or not rows_for("e2e_t07"),
        "12 health content survives the correction": any("e2e_t12" in n["turn_ids"] or "e2e_t04" in n["turn_ids"]
                                                          for n in cards.values() if "health" in n["topic_id"] or "gp" in n["subtopic_id"]),
        "11 school-funding content kept": _has(a, "school"),
    }
    real = provider == "mistral"
    return {
        "provider": provider,
        "note": ("semantic checks ran on a real model" if real else
                 "scripted extractor: semantic checks show plumbing only; real-model verification pending"),
        "plumbing": {k: "pass" if v else "FAIL" for k, v in plumbing.items()},
        "semantic": {k: ("pass" if v else "FAIL") if real else ("pending (needs a real model)" if v else "FAIL")
                     for k, v in semantic.items()},
        "counts": {"events": len(events), "patches": len(patches), "cards": len(cards),
                   "contributions": len(trace), "stats": snap["pipeline"]["stats"]},
        "trace": trace,
        "cards": {k: {"label": v["label"], "bullets": [x["text"] for x in v["bullets"]], "turn_ids": v["turn_ids"]}
                  for k, v in sorted(cards.items())},
        "diagnostics": snap["pipeline"]["diagnostics"],
        "log": logs,
    }


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="python -m despatch.graph.e2e")
    ap.add_argument("--provider", choices=["scripted", "mistral"], default="scripted")
    ap.add_argument("--report", default=str(HERE / "demo" / "e2e_report.json"))
    args = ap.parse_args()
    report = asyncio.run(run(args.provider))
    Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"provider: {report['provider']} - {report['note']}")
    for group in ("plumbing", "semantic"):
        for k, v in report[group].items():
            print(f"  [{group}] {v:28} {k}")
    print(f"report written to {args.report}")
    return 1 if any(v == "FAIL" for g in ("plumbing", "semantic") for v in report[g].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
