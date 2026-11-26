"""Early alerts from the call list (F4).

parliamentlive.tv publishes the order of business of an event before and while it runs
(`GetShareVideo` → `stacks`): headings, numbered oral questions with the MP who tabled each one
("Q7. What assessment … | Helen Morgan MP (North Shropshire, Liberal Democrat)"), urgent questions
once granted, statements and debates. The official log (`Event/Logs`) says which item is on now.

From both:
- "Helen Morgan is down for Q7, in about 12 minutes": when a watched person is found on the list,
  and again when their item is `lead_minutes` away. The pace is measured from the log (median time
  between numbered questions so far), 3 minutes a question until there are two to measure.
- "An urgent question on X was just granted": the first time an "Urgent Question" item appears.

Both become ordinary alerts (rule triggers `call_list` and `urgent_question`), with the same
dedupe, digests and channels as the rest.
"""

from __future__ import annotations

import logging
import re
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable

from .rules import Match, Rule, clip, find_term, is_urgent_question, name_key, person_matches, uq_subject

log = logging.getLogger("despatch.alerts")
DEFAULT_PACE = 180.0      # seconds per substantive oral question
TOPICAL_PACE = 90.0
NUMBER = re.compile(r"^\s*(Q|T)(\d+)\.", re.I)
# Typical length of the other business on a call list, in minutes (Commons, rough medians): enough to
# tell "in about 10 minutes" from "this afternoon". Headings of question time take no time themselves.
BUSINESS = (
    (r"^oral questions\b", 0), (r"^topical questions\b", 15), (r"^urgent question\b", 40),
    (r"^(ministerial )?statement\b|^ministerial statement", 45), (r"^business statement\b", 50),
    (r"^select committee statement\b", 10), (r"^(point|points) of order\b", 5), (r"^ten minute rule\b", 15),
    (r"^adjournment\b", 30), (r"^private business\b", 1), (r"^prayers\b", 2),
    (r"debate|bill|motion|opposition day|backbench business|estimates|lords amendments|reading", 150),
)
# The Commons adjournment debate starts at the moment of interruption (Standing Order 9), unless
# business ends early: Monday 22:00, Tuesday and Wednesday 19:00, Thursday 17:00, Friday 14:30 (UK).
INTERRUPTION = {0: (22, 0), 1: (19, 0), 2: (19, 0), 3: (17, 0), 4: (14, 30)}
try:
    from zoneinfo import ZoneInfo
    UK = ZoneInfo("Europe/London")
except Exception:  # noqa: BLE001
    UK = timezone.utc


def interruption(now: datetime) -> datetime | None:
    day = now.astimezone(UK)
    hm = INTERRUPTION.get(day.weekday())
    if not hm:
        return None
    return day.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).astimezone(timezone.utc)
MEMBER_NAME = re.compile(r"^(?:Rt Hon\.? |The Rt Hon\.? )?(?P<name>.+?)(?: MP)?(?:,[^()]*)? \(")


@dataclass
class CallItem:
    index: int
    label: str
    kind: str                 # question | topical | urgent_question | heading
    number: str | None        # Q7 | T3
    member: str | None        # "Helen Morgan"
    member_label: str | None  # as published


def member_name(label: str | None) -> str | None:
    if not label:
        return None
    m = MEMBER_NAME.match(label.strip())
    name = (m["name"] if m else label).strip()
    name = re.sub(r"^(Mr|Mrs|Ms|Miss|Dr|Sir|Dame) ", "", name)
    return name.replace(" KC", "").replace(" QC", "").strip() or None


def parse_stacks(stacks: list[dict]) -> list[CallItem]:
    items = []
    for i, s in enumerate(sorted(stacks or [], key=lambda s: s.get("sortOrder") or 0)):
        label = re.sub(r"\s+", " ", s.get("description") or "").strip()
        who = (s.get("iasDisplayAs") or "").strip() or None
        m = NUMBER.match(label)
        if m:
            kind, number = ("topical" if m[1].upper() == "T" else "question"), f"{m[1].upper()}{m[2]}"
        elif is_urgent_question(label):
            kind, number = "urgent_question", None
        else:
            kind, number = "heading", None
        items.append(CallItem(i, label, kind, number, member_name(who), who))
    return items


def business_minutes(label: str) -> float:
    for rx, minutes_ in BUSINESS:
        if re.search(rx, label or "", re.I):
            return float(minutes_)
    return 20.0


def _same_item(stack_label: str, log_label: str) -> bool:
    a, b = NUMBER.match(stack_label), NUMBER.match(log_label)
    if a and b:
        return a[1].upper() == b[1].upper() and a[2] == b[2]
    return name_key(stack_label)[:60] == name_key(log_label)[:60] and bool(name_key(stack_label))


def where_now(items: list[CallItem], log: list[tuple[str, str]]) -> tuple[int | None, str | None]:
    """Index of the call-list item on now, and when it started (UTC ISO), from the latest matching log entry."""
    for utc, label in reversed(log):
        for item in items:
            if _same_item(item.label, label):
                return item.index, utc
    return None, None


def _t(utc: str) -> datetime:
    return datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(timezone.utc)


def pace(log: list[tuple[str, str]]) -> float:
    """Median seconds between consecutive numbered questions in the log so far."""
    times = [_t(u) for u, label in log if NUMBER.match(label)]
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:]) if 20 <= (b - a).total_seconds() <= 1200]
    return statistics.median(gaps) if len(gaps) >= 2 else DEFAULT_PACE


def eta_seconds(items: list[CallItem], target: int, now: datetime, log: list[tuple[str, str]],
                start: datetime | None = None) -> float | None:
    """Seconds until item `target` is reached; None when it has passed."""
    current, since = where_now(items, log)
    if current is not None and target < current:
        return None
    if items[target].kind == "heading" and re.match(r"^adjournment\b", items[target].label, re.I) and current != target:
        moment = interruption(start or now)
        if moment and moment > now:
            return (moment - now).total_seconds()
    step = pace(log)
    has_topicals = any(it.kind == "topical" for it in items)

    def cost(it: CallItem) -> float:
        if it.kind == "question":
            return step
        if it.kind == "topical":
            return TOPICAL_PACE
        if it.kind == "heading" and re.match(r"^topical questions\b", it.label, re.I) and has_topicals:
            return 0.0          # the numbered topicals carry the time
        return business_minutes(it.label) * 60
    if current is None:
        wait = max(0.0, (start - now).total_seconds()) if start else 0.0
        return wait + sum(cost(it) for it in items[:target])
    if target < current:
        return None
    if target == current:
        return 0.0
    spent = (now - _t(since)).total_seconds() if since else 0.0
    left_here = max(0.0, cost(items[current]) - spent)
    return left_here + sum(cost(it) for it in items[current + 1:target])


def minutes(seconds: float) -> str:
    m = round(seconds / 60)
    if m <= 1:
        return "in a minute or so"
    if m < 90:
        return f"in about {m} minutes"
    half = round(m / 30) / 2
    whole, frac = int(half), half - int(half)
    return f"in about {whole}{'½' if frac else ''} hours"


def early_matches(rule: Rule, session: str, event_id: str, items: list[CallItem], log: list[tuple[str, str]],
                  now: datetime, start: datetime | None = None) -> list[Match]:
    out: list[Match] = []
    trig = set(rule.triggers)
    if "call_list" in trig and rule.people:
        current, _ = where_now(items, log)
        for it in items:
            if not it.member:
                continue
            who = person_matches(rule.people, it.member)
            if not who:
                continue
            eta = eta_seconds(items, it.index, now, log, start)
            if eta is None:
                continue
            what = it.number or clip(it.label, 80)
            pk = name_key(it.member)
            if eta <= rule.lead_minutes * 60:
                text = (f"{it.member} is on now: {what}." if current == it.index
                        else f"{it.member} is up soon: {what}, {minutes(eta)}.")
                out.append(Match(rule.id, session, "call_list", f"call:{event_id}:{it.index}:{pk}:soon", text,
                                 speaker=it.member, quote=clip(it.label, 200)))
            else:
                out.append(Match(rule.id, session, "call_list", f"call:{event_id}:{it.index}:{pk}:listed",
                                 f"{it.member} is down for {what}, {minutes(eta)}.", speaker=it.member,
                                 quote=clip(it.label, 200)))
    if "urgent_question" in trig:
        for it in items:
            if it.kind != "urgent_question":
                continue
            subject = uq_subject(it.label)
            wanted = rule.terms or rule.topics
            if wanted and not find_term(wanted, it.label):
                continue
            asker = f" (asked by {it.member})" if it.member else ""
            out.append(Match(rule.id, session, "urgent_question", f"uq:{name_key(subject)[:80]}",
                             f"An urgent question was just granted{asker}: {clip(subject, 200)}",
                             speaker=it.member, quote=clip(it.label, 200)))
    return out


Fetch = Callable[[str], Awaitable[dict]]


class CallListWatcher:
    """Polls the call list of today's Commons events while rules ask for early alerts."""

    def __init__(self, engine, *, events: Callable[[], Awaitable[list[dict]]], share: Fetch,
                 log: Callable[[str, str], Awaitable[list[tuple[str, str]]]],
                 session_for: Callable[[str], str | None] = lambda e: None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.engine = engine
        self.events = events          # [{id, title, start (UTC ISO), started, status}]
        self.share = share            # event id -> GetShareVideo JSON
        self.log = log                # (event id, video start) -> [(utc, label)]
        self.session_for = session_for
        self.now = now
        self.last: dict[str, dict] = {}

    def wanted(self) -> list[Rule]:
        return [r for r in self.engine.rules() if r.enabled and {"call_list", "urgent_question"} & set(r.triggers)]

    async def tick(self) -> list[dict]:
        rules = self.wanted()
        if not rules:
            return []
        raised = []
        for ev in await self.events():
            try:
                data = await self.share(ev["id"])
            except Exception as error:  # noqa: BLE001
                log.info("alerts: call list of %s unavailable: %s", ev.get("id"), type(error).__name__)
                continue
            info = data.get("event") or {}
            if info.get("actualEndTime"):
                continue
            items = parse_stacks(data.get("stacks") or [])
            video_start = info.get("publishedStartTime") or info.get("actualLiveStartTime")
            entries: list[tuple[str, str]] = []
            if video_start and (info.get("actualStartTime") or ev.get("started")):
                try:
                    entries = await self.log(ev["id"], video_start)
                except Exception as error:  # noqa: BLE001
                    log.info("alerts: log of %s unavailable: %s", ev.get("id"), type(error).__name__)
            start = None
            for value in (info.get("actualStartTime"), info.get("scheduledStartTime"), ev.get("start")):
                if value:
                    start = _t(value)
                    break
            session = self.session_for(ev["id"]) or f"parliamentlive:{ev['id']}"
            title = ev.get("channel") or info.get("title") or ev.get("title") or "House of Commons"
            self.engine.extra_sittings[session] = {"title": title, "date": (start or self.now()).date().isoformat(),
                                                   "parliamentlive_event": ev["id"], "clip_start_utc": video_start}
            self.last[ev["id"]] = {"items": len(items), "log": len(entries), "title": title}
            for rule in rules:
                if not rule.applies_to(session) and not rule.applies_to(ev["id"]):
                    continue
                for m in early_matches(rule, session, ev["id"], items, entries, self.now(), start):
                    got = await self.engine.raise_alert(rule, m)
                    if got:
                        raised.append(got)
        return raised
