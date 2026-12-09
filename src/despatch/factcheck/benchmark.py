"""Replay fixture turns/claims through a temporary hub and measure checks.

Manual release gates only (a real `MISTRAL_API_KEY`, network, billed tokens): never part of `scripts/check.py`. The
second-reader gates (plan 3.5) are computed by `release_gates()` from the replay's check events and the worker's
`SECOND_READ` / `LEGAL_STAGE2` telemetry. Nothing is imputed: a gate with too few samples is `insufficient`, one
whose measurement is incomplete (censored reads, missing claims, expected triggers or legal context that never
appeared, unmatched baseline samples) is `incomplete`, one without the baseline it needs is `missing_baseline`, and a
path the corpus and retriever never exercise is `not_applicable`. None of these is a pass. The release itself can
only pass on the recorded legal corpus (20 UK + 20 ES claims annotated `recorded_legal`); without it the per-path
gates are reported but not claimed.

Claims are keyed by (session, claim id), so two sittings' "c_0001" never collide. Offline:
    --report RESULT.json [--baseline BASE.json]           recompute one saved run's gates
    --pair RUN.json BASE.json [--pair ...] [--run RUN.json]  aggregate several saved UK/ES runs with their baselines,
                                                           counting each (session, claim) and each event once
"""

import argparse
import asyncio
import json
import math
import os
import socket
import sys
import time

import httpx

from despatch.factcheck.messages import is_check_message

TELEMETRY_MARKERS = ("SECOND_READ", "LEGAL_STAGE2", "LEGAL_FLIP")
LEGAL_NEGATIVE = frozenset({"contradicted", "misleading"})
PATHS = ("live", "pack", "deep")
STAGE1_PATHS = ("live", "pack")      # the reads that sit before a claim's first verdict
FAILED_OUTCOMES = frozenset({"timeout", "error", "invalid", "guard_failed"})
MAX_TIMEOUT_RATE = 0.10
MAX_FLIP_TO_SUPPORTED_RATE = 0.01
MAX_TRIGGERED_P95_REGRESSION_S = 4.0
# The plan's "unchanged on untriggered claims": a p95 regression of at most this (default 0 s, configurable).
DEFAULT_UNTRIGGERED_TOLERANCE_S = 0.0
DEFAULT_MIN_SAMPLES = 20  # the recorded legal corpus is 20 UK + 20 ES claims
CORPUS_MINIMUM = 20
RESULT_VERSION = 2


def parse_telemetry(line: str) -> dict | None:
    """`{"marker": ..., **fields}` from a worker log line carrying `<MARKER> {json}`, else None."""
    for marker in TELEMETRY_MARKERS:
        at = line.find(marker + " {")
        if at != -1:
            try:
                fields = json.loads(line[at + len(marker) + 1:])
            except ValueError:
                return None
            return {"marker": marker, **fields} if isinstance(fields, dict) else None
    return None


def p95(values: list[float]) -> float | None:
    """Nearest-rank 95th percentile, or None without samples."""
    ordered = sorted(value for value in values if isinstance(value, (int, float)))
    if not ordered:
        return None
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def first_verdict_latency(revisions: list[dict]) -> float | None:
    """Seconds from claim arrival to its first non-`checking` revision (UK Stage 1, or the pack's only verdict)."""
    for revision in revisions:
        if revision.get("status") != "checking" and revision.get("latency_seconds") is not None:
            return revision["latency_seconds"]
    return None


def claim_key(session, claim) -> str:
    """One claim of one sitting: the unit every count and denominator uses."""
    return f"{session or ''}|{claim}"


def jurisdiction_of(claim: dict) -> str:
    explicit = claim.get("jurisdiction") or claim.get("country")
    if explicit:
        return str(explicit).lower()
    return "es" if str(claim.get("source_lang") or "").lower().startswith("es") else "uk"


def claim_meta(claim: dict, retriever: str | None = None) -> dict:
    """What the gates need to know about a corpus claim (never its text)."""
    return {"session": claim.get("session"), "claim": claim.get("id"), "jurisdiction": jurisdiction_of(claim),
            "checkable": claim.get("checkable") is True, "recorded_legal": claim.get("recorded_legal") is True,
            "expect_trigger": claim.get("expect_trigger") is True, "expect_legal": claim.get("expect_legal") is True,
            "retriever": retriever}


def _legal_negative(revision: dict) -> bool:
    return revision.get("status") in LEGAL_NEGATIVE and any(
        isinstance(source, dict) and source.get("legal_kind") for source in revision.get("sources") or [])


def _held(revision: dict) -> bool:
    return bool(revision.get("hold")) or is_check_message(revision.get("summary"), "legal_review")


def _held_before_first_verdict(revisions: list[dict]) -> bool:
    for revision in revisions:
        if revision.get("status") != "checking":
            return False
        if _held(revision):
            return True
    return False


def _final(revisions: list[dict]) -> dict | None:
    return revisions[-1] if revisions and revisions[-1].get("final") else None


def normalise(result: dict, *, prefix: str = "") -> dict:
    """A saved run with every claim keyed by `claim_key`. A legacy (version 1) result keyed observations by claim id
    alone: its keys carry no session (`prefix` keeps two legacy runs apart when aggregating)."""
    legacy = int(result.get("version") or 1) < RESULT_VERSION
    retriever = result.get("retriever")

    def key_for(session, claim):
        return claim_key(prefix + ("" if legacy else (session or "")), claim)

    observed = {}
    for raw, revisions in (result.get("observed") or {}).items():
        observed[key_for(None, raw) if legacy else (prefix + raw if prefix else raw)] = list(revisions or [])
    claims = {}
    for raw, meta in (result.get("claims") or {}).items():
        entry = dict(meta or {})
        if entry.get("retriever") is None:
            entry["retriever"] = retriever
        claims[prefix + raw if prefix else raw] = entry
    telemetry = [{**event, "key": key_for(event.get("session"), event.get("claim"))}
                 for event in result.get("telemetry") or [] if isinstance(event, dict)]
    missing = [key_for(None, item) if legacy else (prefix + item if prefix else item) for item in result.get("missing") or []]
    return {"version": RESULT_VERSION, "legacy": legacy, "retriever": retriever, "observed": observed,
            "claims": claims, "telemetry": telemetry, "missing": missing}


def _dedupe(telemetry: list[dict]) -> tuple[list[dict], int]:
    """One SECOND_READ per (claim, path) and one LEGAL_STAGE2 per claim (the last logged): a repeated log line or a
    re-processed claim never counts twice."""
    kept: dict[tuple, dict] = {}
    for event in telemetry:
        marker = event.get("marker")
        if marker == "SECOND_READ":
            kept[(marker, event["key"], event.get("path"))] = event
        elif marker == "LEGAL_STAGE2":
            kept[(marker, event["key"])] = event
    return list(kept.values()), sum(1 for event in telemetry if event.get("marker") in {"SECOND_READ", "LEGAL_STAGE2"}) - len(kept)


def _applicable(claims: dict, default_retriever: str | None) -> tuple[set[str], str]:
    """The paths this corpus and retriever exercise: UK claims run live + deep (official) or deep only (web); every
    other jurisdiction runs the single-stage pack path. Without corpus metadata every path counts as applicable."""
    if not claims:
        return set(PATHS), "corpus metadata unavailable: every path treated as applicable"
    paths: set[str] = set()
    for meta in claims.values():
        if meta.get("jurisdiction") == "uk":
            paths |= {"deep"} if (meta.get("retriever") or default_retriever) == "web" else {"live", "deep"}
        else:
            paths.add("pack")
    return paths, "from corpus jurisdictions and retriever"


def _path_for_trigger(meta: dict, default_retriever: str | None) -> str:
    if meta.get("jurisdiction") != "uk":
        return "pack"
    return "deep" if (meta.get("retriever") or default_retriever) == "web" else "live"


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _latency_gate(observed: dict, baseline: dict | None, keys: set, limit: float, minimum: int, spec: str) -> dict:
    """p95 time-to-first-verdict regression over the SAME (session, claim) cohort in both runs. A cohort member
    without a sample in either run makes the gate `incomplete`, never a pass on the matched remainder."""
    report = {"cohort": len(keys), "limit_s": limit, "specification": spec}
    current = {key: first_verdict_latency(observed.get(key, [])) for key in keys}
    missing_now = sorted(key for key, value in current.items() if value is None)
    report["missing_samples"] = missing_now
    if baseline is None:
        report.update(samples=len(keys) - len(missing_now), p95_s=p95([v for v in current.values() if v is not None]),
                      baseline_p95_s=None, regression_s=None, gate="missing_baseline")
        return report
    before = {key: first_verdict_latency((baseline.get("observed") or {}).get(key, [])) for key in keys}
    missing_before = sorted(key for key, value in before.items() if value is None)
    matched = [key for key in keys if current[key] is not None and before[key] is not None]
    report.update(samples=len(matched), missing_baseline_samples=missing_before,
                  p95_s=p95([current[key] for key in matched]), baseline_p95_s=p95([before[key] for key in matched]))
    if report["p95_s"] is None or report["baseline_p95_s"] is None:
        report.update(regression_s=None, gate="incomplete" if (missing_now or missing_before) else "insufficient")
        return report
    report["regression_s"] = round(report["p95_s"] - report["baseline_p95_s"], 3)
    if missing_now or missing_before:
        report["gate"] = "incomplete"
    elif len(matched) < minimum:
        report["gate"] = "insufficient"
    else:
        report["gate"] = "pass" if report["regression_s"] <= limit else "fail"
    return report


def release_gates(result: dict, baseline: dict | None = None, *, min_samples: int = DEFAULT_MIN_SAMPLES,
                  untriggered_tolerance_s: float = DEFAULT_UNTRIGGERED_TOLERANCE_S,
                  max_failure_rate: float | None = None, corpus_minimum: int = CORPUS_MINIMUM) -> dict:
    """Plan 3.5 gates from one replay `result` (and an optional comparison `baseline`, e.g. a run of the same corpus
    with `DESPATCH_SECOND_READER=0`). Nothing is imputed: every count and denominator is reported as measured."""
    run = result if result.get("version") == RESULT_VERSION and "legacy" in result else normalise(result)
    base = None if baseline is None else (
        baseline if baseline.get("version") == RESULT_VERSION and "legacy" in baseline else normalise(baseline))
    observed, claims = run["observed"], run["claims"]
    telemetry, duplicates = _dedupe(run["telemetry"])
    reads = [event for event in telemetry if event.get("marker") == "SECOND_READ" and event.get("outcome") != "disabled"]
    disabled = [event for event in telemetry if event.get("marker") == "SECOND_READ" and event.get("outcome") == "disabled"]
    applicable, applicability = _applicable(claims, run["retriever"])
    applicable |= {event.get("path") for event in reads if event.get("path") in PATHS}  # measured means applicable
    by_key_path = {(event["key"], event.get("path")): event for event in reads}

    # Expected triggers (corpus annotation) that never produced a read on their path.
    missing_triggers: dict[str, list[str]] = {path: [] for path in PATHS}
    for key, meta in claims.items():
        if meta.get("expect_trigger"):
            path = _path_for_trigger(meta, run["retriever"])
            if (key, path) not in by_key_path:
                missing_triggers[path].append(key)
    paths = {}
    for path in PATHS:
        mine = [event for event in reads if event.get("path") == path]
        outcomes: dict[str, int] = {}
        causes: dict[str, int] = {}
        for event in mine:
            outcomes[event.get("outcome")] = outcomes.get(event.get("outcome"), 0) + 1
            if event.get("outcome") in FAILED_OUTCOMES:
                cause = event.get("cause") or event.get("outcome")
                causes[cause] = causes.get(cause, 0) + 1
        timeouts = outcomes.get("timeout", 0)
        failures = sum(count for outcome, count in outcomes.items() if outcome in FAILED_OUTCOMES)
        prompt = [event["prompt_tokens"] for event in mine if isinstance(event.get("prompt_tokens"), int)]
        completion = [event["completion_tokens"] for event in mine if isinstance(event.get("completion_tokens"), int)]
        report = {"applicable": path in applicable, "triggered": len(mine), "timeouts": timeouts,
                  "timeout_rate": _rate(timeouts, len(mine)), "timeout_limit": MAX_TIMEOUT_RATE,
                  "failures": failures, "failure_rate": _rate(failures, len(mine)), "failure_limit": max_failure_rate,
                  "failure_definition": "timeout + error + invalid + guard_failed (every read that did not decide)",
                  "outcomes": outcomes, "failure_causes": causes,
                  "latency_p95_s": p95([event.get("latency_s") for event in mine]),
                  "prompt_tokens": sum(prompt) if prompt else None,
                  "completion_tokens": sum(completion) if completion else None, "token_samples": len(prompt),
                  "missing_expected_triggers": sorted(missing_triggers[path])}
        if path not in applicable:
            gate = "not_applicable"
        elif report["missing_expected_triggers"]:
            gate = "incomplete"
        elif len(mine) < min_samples:
            gate = "insufficient"
        elif failures == len(mine) or report["timeout_rate"] > MAX_TIMEOUT_RATE or (
                max_failure_rate is not None and report["failure_rate"] > max_failure_rate):
            gate = "fail"
        else:
            gate = "pass"
        if len(mine) and failures == len(mine) and gate in {"insufficient", "incomplete"}:
            gate = "fail"  # every read broke: never merely "not enough data"
        report["gate"] = gate
        paths[path] = report

    # legal_flip: the plan's gate over DISTINCT live-triggered UK claims (whatever the live read decided).
    live_keys = sorted({event["key"] for event in reads if event.get("path") == "live"})
    stage2 = {event["key"]: event for event in telemetry if event.get("marker") == "LEGAL_STAGE2"}
    every_trigger_logged = any("upheld" in event for event in stage2.values())  # PR 4 telemetry, not legacy
    censored = sorted(key for key in live_keys if key not in stage2 and (
        every_trigger_logged or by_key_path[(key, "live")].get("outcome") == "uphold"))

    def upheld(event):
        return event.get("upheld", True)  # legacy telemetry logged upheld reads only

    def to_supported(event):
        return bool(event.get("to_supported")) and upheld(event)

    flipped = sorted(key for key in live_keys if key in stage2 and to_supported(stage2[key]))
    upheld_keys = [key for key in live_keys if key in stage2 and upheld(stage2[key])]
    flips = {"applicable": "live" in applicable, "denominator": len(live_keys),
             "denominator_definition": "distinct UK claims (session, claim) whose Stage 1 draft triggered the live "
                                       "read, whatever it decided",
             "measured": len(live_keys) - len(censored),
             "to_supported": len(flipped), "to_supported_rate": _rate(len(flipped), len(live_keys) - len(censored)),
             "limit": MAX_FLIP_TO_SUPPORTED_RATE, "censored_claims": censored,
             "supplemental_upheld_only": {
                 "denominator": len(upheld_keys),
                 "flips": sum(1 for key in upheld_keys if stage2[key].get("flip")),
                 "to_supported": sum(1 for key in upheld_keys if to_supported(stage2[key])),
                 "to_supported_rate": _rate(sum(1 for key in upheld_keys if to_supported(stage2[key])), len(upheld_keys)),
                 "note": "reported only; the gate uses every live-triggered claim"},
             "draft_to_supported": sum(1 for key in live_keys if key in stage2 and stage2[key].get("draft_to_supported"))}
    if "live" not in applicable:
        flips["gate"] = "not_applicable"
    elif censored:
        flips["gate"] = "incomplete"
    elif len(live_keys) < min_samples:
        flips["gate"] = "insufficient"
    else:
        flips["gate"] = "pass" if flips["to_supported_rate"] <= MAX_FLIP_TO_SUPPORTED_RATE else "fail"

    unreviewed = sorted({key for key, revisions in observed.items()
                         for revision in revisions if _legal_negative(revision) and not revision.get("review")})
    reviewed = sorted({key for key, revisions in observed.items()
                       for revision in revisions if _legal_negative(revision) and revision.get("review")})
    negatives = {"unreviewed_claims": unreviewed, "reviewed_claims": len(reviewed), "triggered_reads": len(reads),
                 "disabled_triggers": len(disabled),
                 "gate": "fail" if unreviewed else ("pass" if reads else "insufficient")}

    # Reads that held a claim but never logged (a crash, a killed worker): the measurement is censored.
    read_keys = {event["key"] for event in reads}
    held_unlogged = sorted(key for key, revisions in observed.items()
                           if any(_held(revision) for revision in revisions) and key not in read_keys)
    # Claims the corpus expects legal evidence for whose final check shows none.
    missing_legal = sorted(key for key, meta in claims.items() if meta.get("expect_legal") and not any(
        isinstance(source, dict) and source.get("legal_kind")
        for source in ((_final(observed.get(key, [])) or {}).get("sources") or [])))

    # Stage 1 time-to-verdict: claims whose FIRST verdict waited on a live/pack read vs every other claim.
    stage1_triggered = {key for key, path in by_key_path if path in STAGE1_PATHS}
    stage1_triggered |= {key for key, revisions in observed.items() if _held_before_first_verdict(revisions)}
    cohort = {key for key, meta in claims.items() if meta.get("checkable")} if claims else set(observed)
    cohort |= stage1_triggered
    latency = {
        "triggered": _latency_gate(observed, base, cohort & stage1_triggered, MAX_TRIGGERED_P95_REGRESSION_S,
                                   min_samples, "p95 regression <= 4 s on claims whose first verdict waited on a live "
                                                "or pack read (plan 3.5)"),
        "untriggered": _latency_gate(observed, base, cohort - stage1_triggered, untriggered_tolerance_s, min_samples,
                                     f"unchanged: p95 regression <= {untriggered_tolerance_s} s (configurable "
                                     "--untriggered-tolerance-s; default 0)"),
    }
    if base is not None:
        latency["baseline_only_claims"] = len(set(base["observed"]) - set(observed))

    # Trigger rate against checkable claims (informational: the plan estimates 2-5%).
    triggered_keys = read_keys
    checkable = {key for key, meta in claims.items() if meta.get("checkable")}
    by_jurisdiction = {}
    for jurisdiction in sorted({meta.get("jurisdiction") for meta in claims.values()}):
        mine = {key for key in checkable if claims[key].get("jurisdiction") == jurisdiction}
        hits = len(triggered_keys & mine)
        by_jurisdiction[jurisdiction] = {"checkable": len(mine), "triggered": hits, "rate": _rate(hits, len(mine))}
    trigger_rate = {"checkable_claims": len(checkable), "triggered_claims": len(triggered_keys & checkable),
                    "rate": _rate(len(triggered_keys & checkable), len(checkable)), "by_jurisdiction": by_jurisdiction,
                    "triggered_outside_corpus": len(triggered_keys - checkable),
                    "note": "denominator: distinct checkable corpus claims" if claims else
                            "corpus metadata unavailable: no checkable denominator"}

    recorded = {}
    for jurisdiction in ("uk", "es"):
        recorded[jurisdiction] = len({key for key, meta in claims.items()
                                      if meta.get("recorded_legal") and meta.get("jurisdiction") == jurisdiction})
    corpus = {"recorded_legal_claims": recorded, "required_each": corpus_minimum,
              "ready": all(count >= corpus_minimum for count in recorded.values()),
              "note": "release gates are claimed only on the recorded legal corpus (claims annotated recorded_legal)"}

    missing = list(run["missing"])
    gate_values = {**{f"timeout_rate.{path}": paths[path]["gate"] for path in PATHS}, "legal_flip": flips["gate"],
                   "unreviewed_negatives": negatives["gate"], "stage1_latency.triggered": latency["triggered"]["gate"],
                   "stage1_latency.untriggered": latency["untriggered"]["gate"]}
    counted = {name: value for name, value in gate_values.items() if value != "not_applicable"}
    blocking = []
    if missing:
        blocking.append(f"{len(missing)} expected claims without a final check (censored)")
    if held_unlogged:
        blocking.append(f"{len(held_unlogged)} held claims without SECOND_READ telemetry (censored)")
    if missing_legal:
        blocking.append(f"{len(missing_legal)} claims expected to carry legal evidence carry none")
    if not corpus["ready"]:
        blocking.append(f"recorded legal corpus not available ({recorded['uk']} UK + {recorded['es']} ES of "
                        f"{corpus_minimum} each): gates reported, not claimed")
    if "fail" in counted.values():
        overall = "fail"
    elif missing or held_unlogged or missing_legal or "incomplete" in counted.values():
        overall = "incomplete"
    elif all(value == "pass" for value in counted.values()) and corpus["ready"]:
        overall = "pass"
    else:
        overall = "insufficient"
    return {"overall": overall, "blocking": blocking, "gates": gate_values, "min_samples": min_samples,
            "applicable_paths": sorted(applicable), "applicability": applicability, "corpus": corpus,
            "missing_claims": missing, "held_without_telemetry": held_unlogged, "missing_expected_legal": missing_legal,
            "duplicate_events_ignored": duplicates, "unique_claims": len(observed), "timeout_rate": paths,
            "trigger_rate": trigger_rate, "legal_flip": flips, "unreviewed_negatives": negatives,
            "stage1_latency": latency,
            "note": "manual release gate: insufficient/incomplete/missing_baseline/not_applicable are not a pass"}


def aggregate(runs: list[tuple[dict, dict | None]]) -> tuple[dict, dict | None, list[dict]]:
    """Several saved runs (each with its own optional baseline, e.g. a UK and an ES replay) as one run and one
    baseline. Each (session, claim) counts once: a claim repeated in a later run is ignored (with its telemetry), and
    a baseline sample counts only for a claim its own paired run measured. Legacy runs (no session in their keys) are
    kept apart per run, since their claims cannot be matched across runs."""
    merged = {"version": RESULT_VERSION, "legacy": False, "retriever": None, "observed": {}, "claims": {},
              "telemetry": [], "missing": []}
    merged_base = {"version": RESULT_VERSION, "legacy": False, "retriever": None, "observed": {}, "claims": {},
                   "telemetry": [], "missing": []}
    have_baseline = False
    sources = []
    for number, (result, baseline) in enumerate(runs):
        prefix = f"legacy#{number}:" if int(result.get("version") or 1) < RESULT_VERSION else ""
        run = normalise(result, prefix=prefix)
        keys = set(run["observed"]) | set(run["claims"]) | set(run["missing"])
        fresh = {key for key in keys if key not in merged["observed"] and key not in merged["claims"]
                 and key not in merged["missing"]}
        for key in fresh:
            if key in run["observed"]:
                merged["observed"][key] = run["observed"][key]
            if key in run["claims"]:
                merged["claims"][key] = run["claims"][key]
        merged["missing"].extend(key for key in run["missing"] if key in fresh)
        merged["telemetry"].extend(event for event in run["telemetry"] if event["key"] in fresh)
        entry = {"run": number, "legacy": run["legacy"], "retriever": run["retriever"], "claims": len(keys),
                 "counted": len(fresh), "repeated_ignored": len(keys - fresh), "baseline": baseline is not None}
        if baseline is not None:
            have_baseline = True
            base_prefix = f"legacy#{number}:" if int(baseline.get("version") or 1) < RESULT_VERSION else ""
            if bool(base_prefix) != bool(prefix):
                entry["baseline_key_mismatch"] = "run and baseline differ in format; claims may not match"
            base = normalise(baseline, prefix=prefix if base_prefix else "")
            matched = {key: value for key, value in base["observed"].items()
                       if key in fresh and key not in merged_base["observed"]}
            merged_base["observed"].update(matched)
            entry["baseline_claims_matched"] = len(matched)
        sources.append(entry)
    retrievers = {source["retriever"] for source in sources}
    merged["retriever"] = retrievers.pop() if len(retrievers) == 1 else None
    return merged, (merged_base if have_baseline else None), sources


def load_result(path: str) -> dict:
    """A saved run: the RESULT JSON written by `--out`, or a log whose last `RESULT {...}` line holds it."""
    with open(path, encoding="utf-8") as stream:
        text = stream.read()
    try:
        return json.loads(text)
    except ValueError:
        lines = [line[len("RESULT "):] for line in text.splitlines() if line.startswith("RESULT ")]
        if not lines:
            raise ValueError(f"No RESULT in {path}")
        return json.loads(lines[-1])


def read_jsonl(path):
    with open(path, encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def offline_report(args) -> dict:
    """The gates for `--report` (one saved run) or `--pair`/`--run` (several, aggregated), without any model call."""
    options = {"min_samples": args.min_samples, "untriggered_tolerance_s": args.untriggered_tolerance_s,
               "max_failure_rate": args.max_failure_rate, "corpus_minimum": args.corpus_minimum}
    if args.pair or args.run:
        runs = [(load_result(run), load_result(base)) for run, base in args.pair or []]
        runs += [(load_result(run), None) for run in args.run or []]
        merged, baseline, sources = aggregate(runs)
        report = release_gates(merged, baseline, **options)
        report["aggregated_runs"] = sources
        return report
    baseline = load_result(args.baseline) if args.baseline else None
    return release_gates(load_result(args.report), baseline, **options)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--claims", default="fixtures/claims_example.jsonl")
    parser.add_argument("--turns", default="fixtures/turns_pmqs_2026-11-18.jsonl")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--analysis-delay", type=float, default=0.0)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--retriever", choices=["official", "web"], default="official")
    parser.add_argument("--prechecked", default="")
    parser.add_argument("--baseline", default="", help="saved RESULT of the comparison run (e.g. second reader off)")
    parser.add_argument("--out", default="", help="write this run's RESULT JSON here (a future --baseline)")
    parser.add_argument("--report", default="", help="only recompute the release gates from a saved RESULT")
    parser.add_argument("--pair", nargs=2, action="append", metavar=("RUN", "BASELINE"),
                        help="aggregate saved runs offline: a run and its baseline (repeatable)")
    parser.add_argument("--run", action="append", metavar="RUN", help="aggregate a saved run without a baseline")
    parser.add_argument("--min-samples", type=int, default=DEFAULT_MIN_SAMPLES)
    parser.add_argument("--untriggered-tolerance-s", type=float, default=DEFAULT_UNTRIGGERED_TOLERANCE_S)
    parser.add_argument("--max-failure-rate", type=float, help="optional limit on all failed reads, as a fraction")
    parser.add_argument("--corpus-minimum", type=int, default=CORPUS_MINIMUM)
    return parser


async def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.report or args.pair or args.run:
        print("GATES " + json.dumps(offline_report(args), ensure_ascii=False), flush=True)
        return
    baseline = load_result(args.baseline) if args.baseline else None
    if args.speed <= 0 or args.analysis_delay < 0 or args.timeout <= 0:
        parser.error("speed and timeout must be positive and analysis delay nonnegative")
    claims = read_jsonl(args.claims)
    turns = {turn["id"]: turn for turn in read_jsonl(args.turns)}
    timeline = []
    for claim in claims:
        turn = turns.get(claim.get("turn_id"))
        if not turn:
            raise ValueError(f"Missing turn for {claim.get('id')}")
        timeline.append((float(turn["t_end"]), 0, turn))
        timeline.append((max(float(turn["t_end"]), float(claim.get("t_audio", 0))) + args.analysis_delay, 1, claim))
    timeline.sort(key=lambda item: (item[0], item[1]))
    base = timeline[0][0]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    hub = await asyncio.create_subprocess_exec(sys.executable, "-m", "uvicorn", "--factory", "despatch.hub.app:create_app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    worker = None
    arrivals = {}
    observed = {}
    telemetry = []
    expected = {claim_key(claim.get("session"), claim["id"]) for claim in claims if claim.get("checkable") is True}
    corpus = {claim_key(claim.get("session"), claim["id"]): claim_meta(claim, args.retriever) for claim in claims}
    done = asyncio.Event()
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            for _ in range(100):
                try:
                    response = await client.get(url + "/state", params={"session": "benchmark-ready"})
                    response.raise_for_status()
                    break
                except httpx.HTTPError:
                    await asyncio.sleep(0.1)
            else:
                raise RuntimeError("Hub did not start")
            env = {**os.environ, "DESPATCH_HUB": url, "DESPATCH_RETRIEVER": args.retriever, "DESPATCH_PRECHECKED_FILE": args.prechecked}
            worker = await asyncio.create_subprocess_exec(sys.executable, "-m", "despatch.factcheck.worker", env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)

            async def diagnostics():
                async for line in worker.stderr:
                    message = line.decode(errors="replace").strip()
                    event = parse_telemetry(message)
                    if event is not None:
                        telemetry.append(event)
                    if (event is not None or " timings " in message or "WARNING" in message
                            or "Listening for claims" in message):
                        print("WORKER " + message, flush=True)

            diagnostic_task = asyncio.create_task(diagnostics())

            async def receive():
                async with client.stream("GET", url + "/stream", params={"types": "check"}, timeout=None) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        event = json.loads(line[6:])
                        claim_id = event["claim_id"]
                        key = claim_key(event.get("session"), claim_id)
                        latency = time.monotonic() - arrivals[key] if key in arrivals else None
                        observed.setdefault(key, []).append({
                            "latency_seconds": round(latency, 3) if latency is not None else None, "status": event["status"],
                            "summary": event["summary"], "conclusion": event.get("conclusion"), "final": event.get("final"),
                            "sources": event.get("sources", []), "review": event.get("review"),
                            "review_checks": event.get("review_checks", []), "revision": event.get("revision"),
                            "hold": is_check_message(event.get("summary"), "legal_review")})
                        shown = f"{latency:.3f}s" if latency is not None else "n/a"
                        print(f"CHECK {claim_id} {event['status']} {shown} sources={len(event.get('sources', []))}"
                              f"{' review=' + event['review'] if event.get('review') else ''}", flush=True)
                        if expected and all(observed.get(identifier) and observed[identifier][-1].get("final") for identifier in expected):
                            done.set()

            listener = asyncio.create_task(receive())
            await asyncio.sleep(4)
            if worker.returncode is not None:
                raise RuntimeError(f"Worker exited with status {worker.returncode}; check MISTRAL_API_KEY")
            start = time.monotonic()
            for timestamp, _, event in timeline:
                await asyncio.sleep(max(0, start + (timestamp - base) / args.speed - time.monotonic()))
                if event["type"] == "claim":
                    arrivals[claim_key(event.get("session"), event["id"])] = time.monotonic()
                response = await client.post(url + "/events", json=event)
                response.raise_for_status()
                print(f"SEND {event['type']} {event['id']} audio={timestamp:.1f}", flush=True)
            try:
                await asyncio.wait_for(done.wait(), args.timeout)
            except asyncio.TimeoutError:
                print("TIMEOUT: unfinished claims are censored, not zero-latency", flush=True)
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
            await asyncio.sleep(0.5)  # let the last telemetry lines drain
            diagnostic_task.cancel()
            await asyncio.gather(diagnostic_task, return_exceptions=True)
            result = {"version": RESULT_VERSION, "claims": corpus, "speed": args.speed, "analysis_delay": args.analysis_delay, "retriever": args.retriever,
                      "second_reader": os.getenv("DESPATCH_SECOND_READER", "1"), "audio_origin_seconds": base,
                      "observed": observed, "telemetry": telemetry,
                      "missing": sorted(identifier for identifier in expected if not observed.get(identifier) or not observed[identifier][-1].get("final"))}
            print("RESULT " + json.dumps(result, ensure_ascii=False), flush=True)
            if args.out:
                with open(args.out, "w", encoding="utf-8") as stream:
                    json.dump(result, stream, ensure_ascii=False)
            gates = release_gates(result, baseline, min_samples=args.min_samples,
                                  untriggered_tolerance_s=args.untriggered_tolerance_s,
                                  max_failure_rate=args.max_failure_rate, corpus_minimum=args.corpus_minimum)
            print("GATES " + json.dumps(gates, ensure_ascii=False), flush=True)
    finally:
        for process in (worker, hub):
            if process and process.returncode is None:
                process.terminate()
                await process.wait()


if __name__ == "__main__":
    asyncio.run(main())
