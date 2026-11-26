"""D8 · What to check first: a check-worthiness score with auditable reasons, and a priority queue.

The score mixes
- the analysis layer's own `priority` (60 % model check-worthiness + 40 % claim type, see analysis/postprocess.py),
  when the claim has one;
- the claim type: figures and comparisons first, then records, causal claims, predictions, promises;
  inferred from the wording when the claim predates `claim_type`;
- potential harm if the claim is false: health, safety, money people live on, migration, vulnerable groups,
  elections; and reach: a minister or party leader saying it;
- specific figures (a number that can be matched to an official series).

`reasons` lists what raised the score, so a reader can see why a claim was checked before another
("figure", "health", "said by a minister"). Under load the worker runs the highest-scored claim first
(`PriorityGate`); with free slots nothing waits, so the order only matters when claims queue.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

TYPE_WEIGHT = {"number": 1.0, "comparison": 0.9, "record": 0.75, "causal": 0.6, "prediction": 0.3, "promise": 0.25, "other": 0.1}
TYPE_LABEL = {"number": "figure", "comparison": "comparison", "record": "record of fact", "causal": "causal claim",
              "prediction": "prediction", "promise": "promise", "other": "opinion or rhetoric"}

HARM = {   # area -> (pattern, weight): how much damage a false claim here could do
    "health": (r"\b(NHS|hospital|patients?|cancer|waiting (?:list|times?)|A&E|ambulance|vaccin\w*|GP|doctors?|nurses?|"
               r"mental health|deaths?|died|dying|disease|care homes?|social care)\b", 1.0),
    "safety": (r"\b(crime|police|knife|murder|terror\w*|violence|rape|prisons?|prisoners?|security|attack|grooming|"
               r"abuse|war|weapons?|nuclear|defence)\b", 0.9),
    "money people live on": (r"\b(benefits?|universal credit|pensions?|pensioners?|wages?|pay|energy bills?|bills|"
                             r"inflation|prices?|mortgages?|rents?|cost of living|tax(?:es)?|winter fuel|child poverty|poverty|"
                             r"food banks?|minimum wage)\b", 0.85),
    "migration": (r"\b(migra\w+|asylum|small boats?|immigra\w+|deport\w*|refugees?|visas?|border)\b", 0.8),
    "vulnerable groups": (r"\b(children|disabled|disabilit\w+|elderly|veterans?|carers?|SEND|vulnerable)\b", 0.75),
    "elections and democracy": (r"\b(elections?|referendum|voters?|electoral|democra\w+)\b", 0.6),
    "public finances": (r"\b(debt|borrowing|deficit|GDP|growth|spending|budget|billion|unemployment|jobs|economy)\b", 0.55),
}
REACH = re.compile(r"\b(Prime Minister|Chancellor|Secretary of State|Minister|Leader of the Opposition|Leader of|"
                   r"Shadow|Presidente|Ministr[oa]|Vicepresident[ea])\b", re.IGNORECASE)
FIGURE = re.compile(r"(?<![\w.])(?:£|\$|€)?\d[\d,]*(?:\.\d+)?\s*(?:%|per cent|percent|bn|billion|million|m\b|k\b|thousand)?", re.IGNORECASE)
COMPARISON = re.compile(r"\b(more than|less than|fewer|higher|lower|highest|lowest|record|since \d{4}|doubled|halved|"
                        r"fastest|slowest|biggest|smallest|worst|best|compared|than (?:the|any|ever))\b", re.IGNORECASE)
CAUSAL = re.compile(r"\b(because|caused?|causing|led to|leads to|result(?:ed)? in|as a result|due to|thanks to|means that|driv(?:e|en|ing))\b", re.IGNORECASE)
PROMISE = re.compile(r"\b(we will|I will|we are going to|we'll|I'll|commit(?:ted|ment)?|promise[ds]?|pledge[ds]?)\b", re.IGNORECASE)
PREDICTION = re.compile(r"\b(will|would|going to|forecast|expected to|by 20\d\d)\b", re.IGNORECASE)
RECORD = re.compile(r"\b(vot(?:ed|es|e)|said|announced|published|agreed|signed|introduced|abolished|cut|scrapped|"
                    r"in 20\d\d|in 19\d\d|last (?:year|month|week)|yesterday)\b", re.IGNORECASE)


def text_of(claim: dict) -> str:
    return " ".join(str(claim.get(k) or "") for k in ("argument", "quote", "topic"))


def figures(claim: dict) -> list[str]:
    """Figures that could match an official series: the claim's own `numbers`, else digits in its words
    (a bare year or a tiny count is not a figure)."""
    found = [str(n) for n in claim.get("numbers") or [] if re.search(r"\d", str(n))]
    if found:
        return found
    out = []
    for m in FIGURE.finditer(str(claim.get("argument") or "") + " " + str(claim.get("quote") or "")):
        token = m.group().strip()
        digits = re.sub(r"[^\d.]", "", token)
        if not digits or re.fullmatch(r"(19|20)\d\d", digits) or (len(digits) < 2 and not re.search(r"%|per cent|bn|billion|million", token, re.I)):
            continue
        out.append(token)
    return out


def infer_type(claim: dict) -> str:
    """The claim type when the analysis did not give one (older claims, other sources)."""
    if claim.get("claim_type") in TYPE_WEIGHT:
        return claim["claim_type"]
    text = text_of(claim)
    quote = str(claim.get("quote") or "")
    if figures(claim):
        return "comparison" if COMPARISON.search(text) else "number"
    if COMPARISON.search(text):
        return "comparison"
    if PROMISE.search(quote) or str(claim.get("stance")) == "proposal":
        return "promise"
    if CAUSAL.search(text):
        return "causal"
    if RECORD.search(text):
        return "record"
    if PREDICTION.search(text):
        return "prediction"
    return "other"


@dataclass
class Worthiness:
    score: float
    claim_type: str
    reasons: list[str] = field(default_factory=list)
    harm: float = 0.0

    def event_fields(self) -> dict:
        return {"priority": self.score, "priority_reasons": self.reasons}


def worthiness(claim: dict, role: str | None = None) -> Worthiness:
    """0-1: how much this claim should be checked before others, and why."""
    kind = infer_type(claim)
    text = text_of(claim)
    reasons = [TYPE_LABEL[kind]]
    harm, areas = 0.0, []
    for area, (pattern, weight) in HARM.items():
        if re.search(pattern, text, re.IGNORECASE):
            areas.append(area)
            harm = max(harm, weight)
    reasons += areas[:2]
    who = " ".join(str(x or "") for x in (role, claim.get("role"), claim.get("speaker_role")))
    reach = 1.0 if REACH.search(who) else 0.0
    if reach:
        reasons.append("said by a minister or party leader")
    figs = figures(claim)
    if figs and kind not in ("number", "comparison"):
        reasons.append("contains a figure")
    base = claim.get("priority")
    model = float(base) if isinstance(base, (int, float)) and base > 0 else TYPE_WEIGHT[kind]
    score = 0.45 * model + 0.25 * TYPE_WEIGHT[kind] + 0.2 * harm + 0.05 * reach + (0.05 if figs else 0.0)
    if claim.get("checkable") is False:
        score *= 0.5
    return Worthiness(round(min(1.0, max(0.0, score)), 3), kind, reasons, harm)


class PriorityGate:
    """A semaphore that, when full, admits the waiting holder with the highest priority first (FIFO on ties)."""

    def __init__(self, slots: int):
        self.free = slots
        self._heap: list[tuple[float, int, asyncio.Future]] = []
        self._order = itertools.count()

    @property
    def waiting(self) -> int:
        return sum(not fut.done() for _, _, fut in self._heap)

    @asynccontextmanager
    async def slot(self, priority: float = 0.0):
        if self.free > 0 and not self.waiting:
            self.free -= 1
        else:
            fut = asyncio.get_running_loop().create_future()
            heapq.heappush(self._heap, (-priority, next(self._order), fut))
            try:
                await fut
            except asyncio.CancelledError:
                if fut.done() and not fut.cancelled():
                    self._release()        # handed a slot just as we were cancelled: pass it on
                else:
                    fut.cancel()
                raise
        try:
            yield
        finally:
            self._release()

    def _release(self) -> None:
        while self._heap:
            _, _, fut = heapq.heappop(self._heap)
            if not fut.done():
                fut.set_result(None)
                return
        self.free += 1


def hold(gate, priority: float):
    """`async with hold(gate, p)`: a PriorityGate by priority; a plain semaphore (or a test double) as it is."""
    return gate.slot(priority) if isinstance(gate, PriorityGate) else gate
