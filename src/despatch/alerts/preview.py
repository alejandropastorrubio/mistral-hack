"""Preview a rule over sittings already in the log (F3): "it would have fired 3 times last week".

The same matcher as the live engine runs over each sitting's events (after its last reset), in
order, with nothing stored or sent. Call-list alerts (F4) need the call list as it was at the time,
which the log does not keep, so they are not replayed; urgent questions are, from the floor log.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from typing import Callable, Iterable

from .rules import Rule, SittingContext, match_event


def sittings_in(events: Iterable[dict]) -> dict[str, list[dict]]:
    """Events of each sitting after its last reset, in log order."""
    out: dict[str, list[dict]] = {}
    for ev in events:
        s = ev.get("session")
        if not s:
            continue
        if ev.get("type") == "session.reset":
            out[s] = []
            continue
        out.setdefault(s, []).append(ev)
    return {s: evs for s, evs in out.items() if evs}


def replay_one(rule: Rule, session: str, events: list[dict]) -> list[dict]:
    ctx = SittingContext(session)
    seen, out = set(), []
    for ev in events:
        ctx.observe(ev)
        for m in match_event(rule, ev, ctx):
            if m.key in seen:
                continue
            seen.add(m.key)
            out.append(m.to_dict())
    return out


def _date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def replay(rule: Rule, sittings: dict[str, list[dict]], info: Callable[[str], dict | None],
           today: date, examples: int = 5) -> dict:
    """{total, last_week, sentence, sittings: [{session, title, date, count, kinds, matches}]}"""
    rule = replace(rule, enabled=True, muted_until=None)
    rows, total, last_week = [], 0, 0
    week_start = today - timedelta(days=7)
    for session, events in sittings.items():
        if not rule.applies_to(session):
            continue
        found = replay_one(rule, session, events)
        meta = info(session) or {}
        day = _date(meta.get("date")) or _date(session)
        if found:
            rows.append({"session": session, "title": meta.get("title") or session,
                         "date": day.isoformat() if day else None, "count": len(found),
                         "kinds": dict(Counter(m["kind"] for m in found)), "matches": found[:examples]})
        total += len(found)
        if day and week_start <= day <= today:
            last_week += len(found)
    rows.sort(key=lambda r: (r["date"] or "", r["count"]), reverse=True)
    checked = sum(1 for s in sittings if rule.applies_to(s))
    early = [t for t in rule.triggers if t == "call_list"]
    return {"total": total, "last_week": last_week, "checked": checked, "sittings": rows,
            "sentence": sentence(total, last_week, checked, len(rows)),
            "not_replayed": early and "Call-list alerts are not replayed: the log does not keep the call list as it was."}


def times(n: int) -> str:
    return {0: "never", 1: "once", 2: "twice"}.get(n, f"{n} times")


def sentence(total: int, last_week: int, checked: int, hit: int) -> str:
    if not checked:
        return "There are no sittings in the log yet."
    if not total:
        return f"It would not have fired in any of the {checked} sittings in the log."
    across = f"{times(total)} across {hit} of the {checked} sittings in the log"
    if not last_week:
        return f"It would not have fired in the last 7 days, but {across}."
    if last_week == total:
        return f"It would have fired {times(last_week)} in the last 7 days ({hit} of the {checked} sittings in the log)."
    return f"It would have fired {times(last_week)} in the last 7 days, and {across}."
