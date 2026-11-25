"""D5 · Commitments: "I will write to him", "we will publish our response next month", "vamos a
bajar el IVA al 4 %".

Per closed turn (any speaker but the chair; government, opposition and candidates alike):

    cm = CommitmentTracker(session, house=house_context_for(cfg))
    for event in await cm.analyse(turn):       # `commitment` events, then `commitment.retract`
        publish(event)

A cheap multilingual cue filter (future/volitive forms: "I will", "we shall", "vamos a",
"-remos", "nous allons", "wir werden"...) decides whether the turn is worth an LLM call. The quote
is verified against the transcript with `locate_quote`; a commitment whose quote cannot be found
in the turn is dropped. Ids are cm_<turn>_<n>, so re-analysing a turn (pass 2) replaces its
commitments and retracts the ones that no longer appear.
"""

from __future__ import annotations

import asyncio
import re
from difflib import SequenceMatcher

from .house import HouseContext, house_context
from .llm import DEFAULT_MODEL, DEFAULT_REASONING, structured
from .models import Commitment, CommitmentAnalysis, CommitmentFinding, CommitmentRetract
from .postprocess import estimate_t_audio, locate_quote
from .qa import is_chair

# Future, volitive and pledge forms in the languages we follow. Recall over precision: the LLM
# makes the decision, this only avoids calls on turns that cannot contain a commitment.
CUES = re.compile(
    r"\b(?:i|we|they|government|ministers?|the department)\s*(?:['’]ll|will|shall|am going to|are going to|"
    r"intend to|plan to|commit|undertake|pledge|promise|have committed|are committed)\b"
    r"|\b(?:will|shall)\s+(?:ensure|make sure|write|publish|meet|look|come back|bring forward|set out|"
    r"consider|review|introduce|legislate|fund|invest|report|update|raise|arrange|take (?:it|that|this))\b"
    r"|\bhappy to\b|\bcommit(?:ted)? to\b|\bundertake to\b|\blook(?:ing)? forward to\b|\bhope to\b"
    r"|\b(?:can|could|would)\s+(?:commit|bring forward|introduce|publish|legislate)\b"
    r"|\b(?:we|i) (?:are|am) (?:launching|introducing|bringing forward|publishing|setting up|creating|appointing)\b"
    r"|\b(?:vamos|voy) a\b|\bme comprometo\b|\bnos comprometemos\b|\bproponemos\b|\bqueremos\b"
    r"|\b\w{2,}(?:aremos|eremos|iremos|aré|eré|iré)\b"                          # es/pt futures
    r"|\b(?:nous allons|je vais|je m'engage|nous nous engageons)\b|\b\w{2,}(?:erons|irons)\b"   # fr
    r"|\b(?:wir werden|ich werde|verpflichte)\b"                               # de
    r"|\b(?:mi impegno|ci impegniamo)\b|\b\w{2,}(?:eremo|iremo)\b"             # it
    r"|\b(?:comprometo|comprometemos)\b",                                      # pt
    re.I)


def has_commitment_cue(text: str) -> bool:
    return bool(CUES.search(text or ""))


SYSTEM = """\
You extract COMMITMENTS from one intervention for a register that tracks whether they are kept. \
Be strictly neutral and apply the same standard to every side.

HOUSE AND PROCEDURE: {house}

A commitment is a pledge by the speaker that they, or the government, department, party, \
organisation or campaign they speak for, WILL do a specific thing in the future. Include:
- undertakings to write, publish, meet, legislate, fund, review, or take another concrete action;
- campaign pledges ("we will cut VAT to 4%");
- official targets the speaker owns and restates ("we have committed to halve X by 2030");
- conditional or hedged offers, marked soft ("if he seeks a meeting, I will help arrange one").
NOT commitments: what has already been done, approved or announced before (even if it takes \
effect later), or is merely ongoing ("we will continue to do so"); values, slogans and rhetoric \
("we will give hope to young people", "we will always stand by them", "we will not let them down"); \
predictions about others; demands that someone else act ("the Government must..."); questions; \
explicit refusals ("I cannot guarantee when"); reporting someone else's promise without owning it.

For each commitment (usually 0-3 per intervention; one per distinct action):
- quote: copy verbatim the span (5-40 words) that contains the pledge. Never translate or correct.
- summary: what was committed and by whom, max 20 words, neutral, in {lang}.
- kind: "write" (write to, send details, keep someone updated in writing), "publish" (publish a \
report, response, strategy, data or statement; come to the House with a statement), "meet" \
(meet or arrange a meeting), "legislate" (introduce or change a law, rule, regulation or tax), \
"fund" (money, grants, investment, spending), "review" (look into, consider, reflect, assess, \
take away and examine, raise with colleagues to see what can be done), "other" (any other action).
- due: the deadline or timing exactly as stated ("next month", "early next year", "by 2030", \
"on Friday"), or null if none was given.
- firmness is about WHAT is promised, not the grammar. "firm": an unconditional promise of a \
specific, checkable action or outcome ("I will write to her", "we will publish it next month", "a \
Minister will meet him", "we will cut VAT to 4%"). "soft": hedged, conditional, or vague in \
substance, so that nothing checkable is promised: "I will look into it", "I will reflect on it", \
"we will consider", "we will see if", "we hope to", "if appropriate", "as soon as we can", "I am \
sure the Minister will", "I will support the industry", "I will work with him on that".
Return "commitments": [] when there are none.
"""


class CommitmentTracker:
    def __init__(self, session: str, house: HouseContext | None = None, briefing: str = "",
                 model: str = DEFAULT_MODEL, reasoning: str | None = DEFAULT_REASONING,
                 min_words: int = 6, prefilter: bool = True):
        self.session = session
        self.house = house or house_context("", "en")
        self.briefing = briefing
        self.model = model
        self.reasoning = reasoning
        self.min_words = min_words
        self.prefilter = prefilter
        self._analysed: dict[str, tuple[str, list[CommitmentFinding]]] = {}
        self._published: dict[str, list[str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def should_analyse(self, turn: dict) -> bool:
        text = turn.get("text") or ""
        if is_chair(turn) or len(text.split()) < self.min_words:
            return False
        return has_commitment_cue(text) if self.prefilter else True

    async def analyse(self, turn: dict) -> list[dict]:
        tid = turn["id"]
        async with self._locks.setdefault(tid, asyncio.Lock()):
            text = turn.get("text") or ""
            done = self._analysed.get(tid)
            if not self.should_analyse(turn):
                findings: list[CommitmentFinding] = []
            elif done and SequenceMatcher(None, done[0], text).ratio() >= 0.9:
                findings = done[1]      # same words: keep the analysis, refresh the attribution
            else:
                findings = await self._ask(turn)
                self._analysed[tid] = (text, findings)
            events = self._events(turn, findings)
            ids = [e["id"] for e in events]
            stale = [i for i in self._published.get(tid, []) if i not in ids]
            self._published[tid] = ids
            session = turn.get("session", self.session)
            return events + [CommitmentRetract(id=i, session=session, turn_id=tid).model_dump() for i in stale]

    def prompt(self, turn: dict) -> tuple[str, str]:
        system = SYSTEM.format(house=self.house.prompt_block(), lang=self.house.language)
        who = turn.get("speaker") or "Unknown"
        extra = ", ".join(x for x in (turn.get("role"), turn.get("party")) if x)
        parts = []
        if self.briefing:
            parts.append(f"SESSION BRIEFING:\n{self.briefing[:1500]}")
        parts.append(f"INTERVENTION by {who}{f' ({extra})' if extra else ''}:\n\"\"\"{turn.get('text', '')}\"\"\"")
        return system, "\n\n".join(parts)

    async def _ask(self, turn: dict) -> list[CommitmentFinding]:
        system, user = self.prompt(turn)
        out = await structured(system, user, CommitmentAnalysis, model=self.model, reasoning=self.reasoning,
                               max_tokens=2000)
        return out.commitments

    def _events(self, turn: dict, findings: list[CommitmentFinding]) -> list[dict]:
        events, seen = [], set()
        text = turn.get("text") or ""
        for f in findings:
            hit = locate_quote(text, f.quote)
            if not hit or hit[1] in seen:
                continue            # not literally in the turn (or a duplicate): not published
            seen.add(hit[1])
            due = (f.due or "").strip() or None
            if due and due.lower() in {"null", "none", "n/a"}:
                due = None
            t = estimate_t_audio(turn, hit[1]) if "t_start" in turn and "t_end" in turn else 0.0
            events.append(Commitment(
                id=f"cm_{turn['id'].removeprefix('t_')}_{len(events) + 1}",
                session=turn.get("session", self.session), turn_id=turn["id"],
                speaker=turn.get("speaker") or "Unknown", member_id=turn.get("member_id"),
                party=turn.get("party"), quote=hit[0], summary=f.summary.strip(), kind=f.kind,
                due=due, firmness=f.firmness, t=t,
            ).model_dump())
        return events
