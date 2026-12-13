"""Recording progress derived from the current analysis, independent of playback position."""
from __future__ import annotations

import math
from collections import Counter

from despatch.factcheck.messages import transient_failure


def merge_spans(intervals, duration=None) -> list[list[float]]:
    """Clip to the recording and count overlapping spans once. Never fill a gap."""
    spans = []
    for pair in intervals:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            continue
        try:
            start, end = map(float, pair)
        except (ValueError, TypeError, OverflowError):
            continue
        if not math.isfinite(start) or not math.isfinite(end):
            continue
        start = max(0.0, start)
        if duration is not None and duration > 0:
            end = min(end, duration)
        if end > start:
            spans.append([start, end])
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def turn_spans(turns):
    return [(t.get("t_start"), t.get("t_end")) for t in turns]


def check_stage(check: dict | None) -> str:
    if not check:
        return "waiting"
    if check.get("budget_capped") or check.get("on_demand_ready"):
        return "deferred"
    if check.get("final") is False or check.get("status") in (None, "", "checking"):
        return "provisional"
    return "failed" if transient_failure(check) else "done"


def check_progress(claims: dict, checks: dict) -> dict:
    counts = Counter(check_stage(checks.get(cid)) for cid, c in claims.items()
                     if c.get("checkable") or c.get("prechecked"))
    total = sum(counts.values())
    return {"checks_total": total, "checks_done": counts["done"], "checks_pending": total - counts["done"],
            "checks_provisional": counts["provisional"], "checks_deferred": counts["deferred"],
            "checks_failed": counts["failed"]}


def recording_progress(state, duration: float | None) -> dict:
    """Old logs only prove the time covered by turns. New logs also record transcribed silence."""
    speech = merge_spans(turn_spans(state.turns.values()), duration)
    spans = merge_spans([*state.processed, *speech], duration)
    covered = sum(b - a for a, b in spans)
    pct = min(100, round(100 * covered / duration)) if duration and duration > 0 else 0
    checks = check_progress(state.claims, state.checks)
    failures = Counter(phase for phase, _ in state.failures)
    retryable = Counter(phase for (phase, _), retry in state.failures.items() if retry)
    if failures or checks["checks_pending"]:
        status = "partial"
    elif not state.turns and not spans:
        status = "empty"
    else:
        status = "complete" if duration and duration > 0 and covered >= 0.9 * duration else "partial"
    return {**checks, "status": status, "coverage": spans, "coverage_s": round(covered, 1), "coverage_pct": pct,
            "speech_s": round(sum(b - a for a, b in speech), 1),
            "resume_at": round(spans[-1][1], 1) if spans else 0.0,
            "next_gap": round(spans[0][1], 1) if spans and spans[0][0] == 0 else 0.0,
            "failed_phases": dict(failures), "retryable_phases": dict(retryable)}
