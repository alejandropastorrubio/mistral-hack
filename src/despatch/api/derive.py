"""The dashboard's counting rules, in Python, so the public API and the MCP server agree with it.

A line-by-line port of ui/src/lib/derive.ts over a `Sitting` that is built from hub events the way
ui/src/lib/store.ts builds its LiveStore (same maps, same insertion order, same merges and retracts).
`test_derive.py` and ui/src/lib/derive.parity.test.ts check both against one golden file
(fixtures/api/derive_expected.json): change a rule in one language and the other fails until it follows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# ui/src/lib/format.ts LABEL: the verdicts the dashboard knows how to show
LABEL = {"supported": "True", "contradicted": "False", "misleading": "Misleading", "context": "Needs context",
         "unverified": "Can't verify", "checking": "Checking"}
MEANING = {
    "supported": "Official sources back this up.",
    "contradicted": "Official sources say otherwise.",
    "misleading": "Partly true, but leaves a false impression.",
    "context": "True as far as it goes, but the full picture is different.",
    "unverified": "No official source found that settles it yet.",
}

QUALITY = {"clear_reply": "Answered", "ambivalent": "Partly answered", "clear_non_reply": "Not answered"}
EVASION_WORDS = {
    "explicit": "Answered directly", "implicit": "Answered by implication", "general": "Too general to answer it",
    "partial": "Answered only part of it", "dodging": "Dodged the question", "deflection": "Turned to another subject",
    "declining": "Declined to answer", "claims_ignorance": "Said they did not know", "clarification": "Asked what was meant",
}
FROM_READER = {"direct": "clear_reply", "partial": "ambivalent", "not_addressed": "clear_non_reply"}
VERDICT_COLUMNS = ("supported", "contradicted", "misleading", "context")
_RETRACTS = {"qa.retract": "qas", "commitment.retract": "commitments", "chapter.retract": "chapters",
             "interjection.retract": "interjections"}


@dataclass
class Entry:
    """ui/src/lib/store.ts TurnEntry: a turn (maybe not here yet), its claim ids and merged insight."""
    turn: dict | None = None
    claims: list[str] = field(default_factory=list)
    insight: dict | None = None


class Sitting:
    """The durable part of the dashboard's LiveStore, fed with the same events in the same order."""

    def __init__(self, session: str = ""):
        self.session = session
        self.reset()

    def reset(self) -> None:
        self.speakers: dict[str, dict] = {}
        self.turns: dict[str, Entry] = {}
        self.claims: dict[str, dict] = {}
        self.checks: dict[str, dict] = {}
        self.reviews: dict[str, dict] = {}
        self.points: dict[str, dict] = {}
        self.topics: dict[str, dict] = {}
        self.divisions: dict[str, dict] = {}
        self.qas: dict[str, dict] = {}
        self.commitments: dict[str, dict] = {}
        self.chapters: dict[str, dict] = {}
        self.interjections: dict[str, dict] = {}
        self.floor: list[dict] = []
        self.briefing: dict | None = None
        self.last_seq = 0

    @classmethod
    def from_events(cls, events, session: str = "") -> "Sitting":
        s = cls(session)
        for ev in events:
            s.apply(ev)
        return s

    def _entry(self, turn_id: str) -> Entry:
        e = self.turns.get(turn_id)
        if e is None:
            e = self.turns[turn_id] = Entry()
        return e

    def turn_of(self, turn_id: str | None) -> dict | None:
        if not turn_id:
            return None
        e = self.turns.get(turn_id)
        return e.turn if e else None

    def ordered_turns(self) -> list[dict]:
        return sorted((e.turn for e in self.turns.values() if e.turn), key=lambda t: t["t_start"])

    def apply(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind == "session.reset":
            self.reset()
        elif kind == "speaker":
            self.speakers[ev["id"]] = {**self.speakers.get(ev["id"], {}), **ev}
        elif kind == "turn":
            self._entry(ev["id"]).turn = ev
        elif kind == "claim":
            self.claims[ev["id"]] = ev
            e = self._entry(ev["turn_id"])
            if ev["id"] not in e.claims:
                e.claims.append(ev["id"])
        elif kind == "claim.retract":
            c = self.claims.pop(ev["id"], None)
            e = c and self.turns.get(c["turn_id"])
            if e:
                e.claims = [x for x in e.claims if x != ev["id"]]
        elif kind == "check":
            self.checks[ev["claim_id"]] = ev
        elif kind == "check.review":      # E8: an editor confirmed or overrode the verdict
            self.reviews[ev["claim_id"]] = ev
        elif kind == "briefing":
            self.briefing = ev
        elif kind == "points":
            for cid, p in (ev.get("points") or {}).items():
                self.points[cid] = p
        elif kind == "topic":
            self.topics[ev["id"]] = {**self.topics.get(ev["id"], {}), **ev}
        elif kind == "insight":
            e = self._entry(ev["turn_id"])
            e.insight = {**(e.insight or {}), **ev}
        elif kind == "division":
            self.divisions[ev["id"]] = {**self.divisions.get(ev["id"], {}), **ev}
        elif kind == "qa":
            self.qas[ev["id"]] = ev
        elif kind == "commitment":
            self.commitments[ev["id"]] = ev
        elif kind == "chapter":
            self.chapters[ev["id"]] = ev
        elif kind == "interjection":
            self.interjections[ev["id"]] = ev
        elif kind in _RETRACTS:
            getattr(self, _RETRACTS[kind]).pop(ev["id"], None)
        elif kind == "floor":
            self.floor.append(ev)


# -- shared rules (store.ts pending, derive.ts verdictOf) ------------------------------------------
_CHECKING = re.compile(r"^Checking sources\.?$")
_IN_PROGRESS = re.compile(r"in progress", re.I)


def pending(k: dict | None) -> bool:
    if not k:
        return True
    if k.get("final") is False:
        return True
    if k.get("final") is True:
        return False
    summary = k.get("summary") or ""
    return bool(_CHECKING.search(summary) or _IN_PROGRESS.search(summary))


def checkable(c: dict) -> bool:
    return bool(c.get("checkable") or c.get("prechecked"))


def verdict_of(s: Sitting, c: dict) -> str | None:
    if not checkable(c):
        return None
    k = s.checks.get(c["id"])
    if not k or pending(k):
        return "checking"
    status = k.get("status")
    review = s.reviews.get(c["id"])
    if review and review.get("original_status") == status:   # the editor's decision, while it is about this verdict
        status = review.get("status")
    return status if isinstance(status, str) and status in LABEL else "unverified"


def evasion_words(t: str | None) -> str | None:
    k = str(t or "").lower()
    k = re.sub(r"/.*$", "", k)
    k = re.sub(r" to answer$", "", k).strip()
    return EVASION_WORDS.get(re.sub(r"\s+", "_", k))


# -- answers (D1) ----------------------------------------------------------------------------------
@dataclass
class Answer:
    id: str
    quality: str
    type: str | None
    at: dict
    why: str | None = None
    q: str | None = None
    a: str | None = None
    qt: dict | None = None
    asker: str | None = None
    answerer: str | None = None
    qa: dict | None = None       # the CLARITY event, when there is one


def answers(s: Sitting) -> list[Answer]:
    """Question → answer pairs: the CLARITY pairs, plus the Reader's per-turn rating for older sittings."""
    out: list[Answer] = []
    for q in s.qas.values():
        at = s.turn_of(q.get("answer_turn_id"))
        if not at or q.get("answer_quality") not in QUALITY:
            continue
        out.append(Answer(id=q["id"], quality=q["answer_quality"], type=q.get("evasion_type") or None,
                          why=q.get("evasion_explanation"), q=q.get("question_quote"), a=q.get("answer_quote"),
                          qt=s.turn_of(q.get("question_turn_id")), at=at, asker=q.get("asker"),
                          answerer=q.get("answerer"), qa=q))
    covered = {q.get("answer_turn_id") for q in s.qas.values()}
    for tid, e in s.turns.items():
        ins = e.insight
        if not e.turn or not ins or tid in covered or not ins.get("answer") \
                or ins["answer"] not in FROM_READER or not ins.get("responds_to"):
            continue
        qt = s.turn_of(ins["responds_to"])
        if not qt or qt.get("side") == "chair":
            continue
        out.append(Answer(id=f"r_{tid}", quality=FROM_READER[ins["answer"]], type=None, why=ins.get("answer_note"),
                          qt=qt, at=e.turn))
    return sorted(out, key=lambda x: x.at["t_start"])


# -- per speaker (D2) ------------------------------------------------------------------------------
def _tally() -> dict[str, int]:
    return {"clear_reply": 0, "ambivalent": 0, "clear_non_reply": 0}


@dataclass
class SpeakerRow:
    key: str
    turn: dict
    secs: float = 0
    speeches: int = 0
    words: int = 0
    longest: float = 0
    claims: int = 0
    verdicts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(VERDICT_COLUMNS, 0))
    asked: dict[str, int] = field(default_factory=_tally)
    gave: dict[str, int] = field(default_factory=_tally)
    promises: int = 0
    interrupts: int = 0
    interrupted: int = 0
    first: float = 0


def _words(text: str) -> int:
    return len(re.split(r"\s+", text or ""))      # JS "".split(/\s+/) is [""]: one, as here


def scoreboard(s: Sitting) -> list[SpeakerRow]:
    """One row per speaker (the chair excluded): time, speeches, claims and checks, answers, promises."""
    rows: dict[str, SpeakerRow] = {}

    def row(t: dict) -> SpeakerRow:
        k = t.get("speaker_key") or "unknown"
        if k not in rows:
            rows[k] = SpeakerRow(key=k, turn=t, first=t["t_start"])
        return rows[k]

    for e in s.turns.values():
        t = e.turn
        if not t or t.get("side") == "chair":
            continue
        r = row(t)
        d = max(0, (t.get("t_end") or t["t_start"]) - t["t_start"])
        r.secs += d
        r.longest = max(r.longest, d)
        r.words += _words(t.get("text") or "")
        if not t.get("continues"):
            r.speeches += 1
        for cid in e.claims:
            c = s.claims.get(cid)
            if not c:
                continue
            r.claims += 1
            v = verdict_of(s, c)
            if v in r.verdicts:
                r.verdicts[v] += 1
    for x in answers(s):
        if x.qt and x.qt.get("side") != "chair":
            row(x.qt).asked[x.quality] += 1
        row(x.at).gave[x.quality] += 1
    for c in s.commitments.values():
        t = s.turn_of(c.get("turn_id"))
        if t:
            row(t).promises += 1
    for j in s.interjections.values():
        for who, attr in ((j.get("by"), "interrupts"), (j.get("target"), "interrupted")):
            if who is None:
                continue
            hit = next((r for r in rows.values() if r.turn.get("speaker") == who or r.key == who), None)
            if hit:
                setattr(hit, attr, getattr(hit, attr) + 1)
    kept = [r for r in rows.values() if r.secs > 0 or sum(r.asked.values()) or sum(r.gave.values())]
    return sorted(kept, key=lambda r: -r.secs)


def speaker_stats(s: Sitting, key: str) -> dict[str, Any]:
    """For the card of whoever holds the floor (derive.ts speakerStats)."""
    turns = [e for e in s.turns.values() if e.turn and e.turn.get("speaker_key") == key]
    claims = [s.claims[c] for e in turns for c in e.claims if s.claims.get(c)]
    verdicts: dict[str, int] = {}
    for c in claims:
        v = verdict_of(s, c)
        if v:
            verdicts[v] = verdicts.get(v, 0) + 1
    with_headline = sorted((e for e in turns if (e.insight or {}).get("headline")),
                           key=lambda e: -((e.turn or {}).get("t_start") or 0))
    topics = list(dict.fromkeys(c.get("topic") for c in claims))[:3]
    return {
        "speeches": sum(1 for e in turns if e.turn and not e.turn.get("continues")),
        "points": len(claims),
        "verdicts": verdicts,
        "lastHeadline": with_headline[0].insight["headline"] if with_headline else None,
        "unanswered": sum(1 for x in answers(s) if x.at.get("speaker_key") == key and x.quality == "clear_non_reply"),
        "topics": topics,
    }


def positions(s: Sitting) -> dict[str, dict]:
    """The latest stance each speaker has taken on the question before the House."""
    out: dict[str, dict] = {}
    ordered = sorted((e for e in s.turns.values() if e.insight and e.turn), key=lambda e: e.turn["t_start"])
    for e in ordered:
        ins = e.insight
        if ins.get("position") and ins["position"] not in ("unclear", "not_stated"):
            out[e.turn["speaker_key"]] = {"position": ins["position"], "reason": ins.get("position_reason") or "",
                                          "quote": ins.get("position_quote") or "", "turn_id": e.turn["id"]}
    return out


# -- the parity snapshot (compared with derive.ts on the same events) --------------------------------
def parity_snapshot(s: Sitting) -> dict:
    """What derive.ts computes, as plain JSON with ids instead of objects (see derive.parity.test.ts)."""
    return {
        "verdicts": {cid: verdict_of(s, c) for cid, c in s.claims.items()},
        "answers": [{"id": x.id, "quality": x.quality, "type": x.type, "why": x.why, "q": x.q, "a": x.a,
                     "qt": x.qt["id"] if x.qt else None, "at": x.at["id"], "asker": x.asker,
                     "answerer": x.answerer} for x in answers(s)],
        "scoreboard": [{"key": r.key, "turn": r.turn["id"], "secs": r.secs, "speeches": r.speeches, "words": r.words,
                        "longest": r.longest, "claims": r.claims, "verdicts": r.verdicts, "asked": r.asked,
                        "gave": r.gave, "promises": r.promises, "interrupts": r.interrupts,
                        "interrupted": r.interrupted, "first": r.first} for r in scoreboard(s)],
        "speakerStats": {k: speaker_stats(s, k) for k in
                         dict.fromkeys(e.turn.get("speaker_key") for e in s.turns.values() if e.turn)},
        "positions": [[k, {"position": p["position"], "reason": p["reason"], "quote": p["quote"]}]
                      for k, p in positions(s).items()],
        "evasion": {t: evasion_words(t) for t in sorted({x.type for x in answers(s) if x.type})},
    }
