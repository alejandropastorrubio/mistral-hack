"""One object per sitting that runs the analysis layer beyond claims: Q->A (D1), commitments (D5),
interjections (D4) and chapters (D7). It only produces events; the caller publishes them.

    analyst = SessionAnalyst(cfg.id, house=house_context_for(cfg), briefing=cfg.briefing)
    analyst.replay(hub_events)                         # on restart: rebuild state, publishes nothing

    # every event the sitting publishes (turn, floor, claim, claim.retract, division, ...):
    for ev in analyst.observe(event):                  # sync, rule-based (interjections, chapters)
        publish(ev)

    # every CLOSED turn (also pass-2 re-transcriptions), after observe(turn):
    for ev in await analyst.analyse_turn(turn):        # LLM: qa, commitment (+ retracts) and the
        publish(ev)                                    # chapter updates they cause

    # now and then (e.g. after each closed turn, in the background):
    for ev in await analyst.refresh_chapters():        # LLM summaries of chapters that are due
        publish(ev)
"""

from __future__ import annotations

import asyncio
import logging

from .chapters import ChapterTracker
from .commitments import CommitmentTracker
from .house import HouseContext, house_context
from .interjections import InterjectionDetector
from .llm import DEFAULT_MODEL
from .qa import QATracker

log = logging.getLogger("despatch.analysis")

OWN = {"qa", "qa.retract", "commitment", "commitment.retract", "interjection", "interjection.retract",
       "chapter", "chapter.retract"}


class SessionAnalyst:
    def __init__(self, session: str, house: HouseContext | None = None, briefing: str = "",
                 model: str = DEFAULT_MODEL, qa: bool = True, commitments: bool = True):
        self.session = session
        self.house = house or house_context("", "en")
        self.model = model
        self.qa = QATracker(session, house=self.house, briefing=briefing, model=model) if qa else None
        self.commitments = CommitmentTracker(session, house=self.house, briefing=briefing, model=model) \
            if commitments else None
        self.interjections = InterjectionDetector(session)
        self.chapters = ChapterTracker(session)

    def replay(self, events: list[dict]) -> None:
        """Rebuild from the log after a restart. Nothing is returned: it was all published already.
        (QA and commitments re-judge a turn only if it comes again with different text.)"""
        for ev in events:
            if ev.get("session") not in (None, self.session):
                continue
            self.observe(ev)
            kind = ev.get("type")   # remember what is out there, so a later pass retracts what it drops
            if self.qa and kind in ("qa", "qa.retract"):
                ids = self.qa._published.setdefault(ev["answer_turn_id"], [])
                if kind == "qa" and ev["id"] not in ids:
                    ids.append(ev["id"])
                if kind == "qa":
                    self.qa._last[ev["id"]] = {k: ev.get(k) for k in ("question_turn_id", "asker", "answerer",
                                                                      "evasion_type", "question_quote", "answer_quote")}
                elif kind == "qa.retract" and ev["id"] in ids:
                    ids.remove(ev["id"])
            if self.commitments and kind in ("commitment", "commitment.retract"):
                ids = self.commitments._published.setdefault(ev["turn_id"], [])
                if kind == "commitment" and ev["id"] not in ids:
                    ids.append(ev["id"])
                elif kind == "commitment.retract" and ev["id"] in ids:
                    ids.remove(ev["id"])

    def observe(self, event: dict) -> list[dict]:
        kind = event.get("type")
        out: list[dict] = []
        if kind == "turn":
            if self.qa:
                self.qa.observe(event)
            out += self.interjections.on_turn(event)
        elif kind == "floor":
            out += self.interjections.on_floor(event)
        out += self.chapters.on_event(event)
        for ev in list(out):                       # interjections become key moments too
            if ev.get("type") in ("interjection",):
                out += self.chapters.on_event(ev)
        return out

    async def analyse_turn(self, turn: dict) -> list[dict]:
        if turn["id"] not in self.chapters.turns:
            self.observe(turn)
        jobs = []
        if self.qa:
            jobs.append(self.qa.analyse(turn))
        if self.commitments:
            jobs.append(self.commitments.analyse(turn))
        out: list[dict] = []
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, BaseException):     # one failed analysis must not stop the other;
                log.warning("analysis of %s failed: %s: %s", turn["id"], type(result).__name__, result)
                continue                              # the turn is re-judged if it comes again
            out += result
        for ev in list(out):
            out += self.chapters.on_event(ev)
        return out

    async def review_turn(self, turn: dict, model: str = "mistral-large-latest") -> list[dict]:
        """Optional slow second opinion on D1 (mistral-large-latest: ~70 s per answer, clearly more
        accurate on the eval). Re-judges the answer run ending at `turn` and returns qa events with the
        same ids (they replace the live ones) plus any qa.retract. Call it in the background after
        analyse_turn, for the last turn of an answer run; skip it if the run has grown since."""
        if not self.qa or not self.qa.candidates(turn):
            return []
        out = await self.qa.analyse(turn, model=model, force=True)
        for ev in list(out):
            out += self.chapters.on_event(ev)
        return out

    async def refresh_chapters(self) -> list[dict]:
        return await self.chapters.summarise(house=self.house, model=self.model)
