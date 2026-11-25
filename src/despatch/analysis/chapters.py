"""D7 · Live chapters, from the agenda when there is one and from topic shifts when there is not.

A reducer over the event stream: feed it every event the sitting publishes (turn, floor, claim,
claim.retract, qa, commitment, interjection, division, chapter) and publish what it returns.

    ch = ChapterTracker(session)
    for event in ch.on_event(ev):            # cheap, no LLM: opens/closes/extends chapters
        publish(event)
    for event in await ch.summarise(lang=house.language, house=house):   # LLM, only chapters that are due
        publish(event)

Boundaries:
- agenda: an official-log `item` (or `business` from Parliament Now, or a procedure such as
  "Urgent question" / "Ministerial statement") opens a chapter titled with it and closes the
  previous one. A procedure label followed within 90 s by an item is merged ("Urgent question:
  Rail strikes"). Once a sitting has agenda chapters, topic shifts never cut them.
- topic: without any agenda (TV debates, a microphone session, sittings without an official
  log) a chapter is cut when the main topic of the last `shift_turns` turns with claims is the same
  and differs from the chapter's, at the first of those turns.

Chapter ids are ch_<t_start in ms>: the same chapter is re-emitted with the same id while it grows,
gets a summary, and closes (t_end set). Key moments come from the other analyses: evasive answers,
commitments, points of order and divisions.
"""

from __future__ import annotations

import re
from collections import Counter

from .house import HouseContext, house_context
from .llm import DEFAULT_MODEL, structured
from .models import Chapter, ChapterSummary, KeyMoment
from .qa import is_chair

AGENDA_PROCEDURES = re.compile(r"^(urgent question|ministerial statement|business statement|speaker's statement|"
                               r"adjournment|ten minute rule.*|prayers|business of the house|"
                               r"statement|opposition day.*|backbench business.*)$", re.I)


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


class _Ch:
    def __init__(self, t_start: float, title: str, source: str, topic: str | None = None):
        self.t_start = t_start
        self.t_end: float | None = None
        self.title = title
        self.source = source
        self.topic = topic                  # topic_id for topic chapters
        self.turn_ids: list[str] = []
        self.summary = ""
        self.summary_turns = 0              # how many turns the summary covered
        self.summary_closed = False         # summarised after closing
        self.moments: dict[str, KeyMoment] = {}
        self.weights: dict[str, int] = {}
        self.opened_by_procedure = False

    @property
    def id(self) -> str:
        return f"ch_{max(0, round(self.t_start * 1000)):08d}"


class ChapterTracker:
    def __init__(self, session: str, shift_turns: int = 3, max_moments: int = 8, emit_every: int = 4,
                 summary_every: int = 6):
        self.session = session
        self.shift_turns = shift_turns
        self.max_moments = max_moments
        self.emit_every = emit_every
        self.summary_every = summary_every
        self.chapters: list[_Ch] = []
        self.agenda = False
        self.turns: dict[str, dict] = {}
        self.turn_topic: dict[str, str] = {}          # turn id -> main topic id (from its claims)
        self.claims: dict[str, dict] = {}
        self.labels: dict[str, str] = {}              # topic id -> label
        self._last_emit: dict[str, dict] = {}

    # -- input ------------------------------------------------------------------------------
    def on_event(self, ev: dict) -> list[dict]:
        kind = ev.get("type")
        if kind == "turn":
            return self._on_turn(ev)
        if kind == "floor":
            return self._on_floor(ev)
        if kind == "claim":
            return self._on_claim(ev)
        if kind == "claim.retract":
            self.claims.pop(ev.get("id"), None)
            return []
        if kind == "qa" and ev.get("answer_quality") in ("ambivalent", "clear_non_reply"):
            return self._moment(ev["t"], f"{ev.get('answerer')}: {ev.get('evasion_type')} — {ev.get('asked')}",
                                ev["id"], weight=2 if ev["answer_quality"] == "clear_non_reply" else 1)
        if kind == "qa.retract":
            return self._drop_moment(ev.get("id"))
        if kind == "commitment":
            return self._moment(ev["t"], f"{ev.get('speaker')}: {ev.get('summary')}", ev["id"],
                                weight=2 if ev.get("firmness") == "firm" else 1)
        if kind == "commitment.retract":
            return self._drop_moment(ev.get("id"))
        if kind == "interjection" and ev.get("kind") == "point_of_order":
            return self._moment(ev["t"], f"{ev.get('by')}: {ev.get('quote')}", ev["id"], weight=1)
        if kind == "division" and ev.get("status") == "result":
            return self._moment(ev.get("t", 0.0), f"{ev.get('title')}: {ev.get('ayes')}–{ev.get('noes')}",
                                ev["id"], weight=3)
        if kind == "chapter":
            self._restore(ev)
        return []

    def _restore(self, ev: dict) -> None:
        """A chapter event from the log (restart): keep its summary so it is not regenerated."""
        for ch in self.chapters:
            if ch.id == ev.get("id"):
                ch.summary = ev.get("summary") or ch.summary
                if ev.get("source") == "topic" and ev.get("title"):
                    ch.title = ev["title"]
                ch.summary_turns = len(ch.turn_ids)
                ch.summary_closed = ev.get("t_end") is not None and bool(ch.summary)
                self._last_emit[ch.id] = self._event(ch)

    # -- agenda -----------------------------------------------------------------------------
    def _on_floor(self, ev: dict) -> list[dict]:
        kind, label = ev.get("kind"), (ev.get("label") or "").strip()
        t = float(ev.get("t") or 0)
        if not label:
            return []
        if kind == "procedure" and label.lower().startswith("division"):
            return self._moment(t, label, f"floor_{round(t * 1000)}", weight=1)
        if kind in ("item", "business") or (kind == "procedure" and AGENDA_PROCEDURES.match(label)):
            cur = self.current
            if cur and _norm(cur.title).endswith(_norm(label)):
                return []                                       # same business again
            if cur and cur.source == "agenda" and cur.opened_by_procedure and not cur.turn_ids \
                    and kind != "procedure" and t - cur.t_start <= 90:
                cur.title = f"{cur.title}: {label}"             # "Urgent question: Rail strikes"
                cur.opened_by_procedure = False
                return self._emit(cur, force=True)
            if cur and not cur.turn_ids and cur.source == "agenda":
                cur.title = label                               # nothing said yet: just rename
                return self._emit(cur, force=True)
            out = self._open(t, label, "agenda")
            self.current.opened_by_procedure = kind == "procedure"
            self.agenda = True
            return out
        return []

    def _open(self, t: float, title: str, source: str, topic: str | None = None) -> list[dict]:
        out = []
        cur = self.current
        if cur and cur.t_end is None:
            if not cur.turn_ids and not cur.summary and (cur.source == "topic" or source == "agenda"):
                self.chapters.pop()                             # empty placeholder: replace it
                out.append(self._retract(cur))
            else:
                cur.t_end = t
                out += self._emit(cur, force=True)
        self.chapters.append(_Ch(t, title, source, topic))
        return out + self._emit(self.current, force=True)

    def _retract(self, ch: _Ch) -> dict:
        self._last_emit.pop(ch.id, None)
        return {"type": "chapter.retract", "id": ch.id, "session": self.session}

    @property
    def current(self) -> _Ch | None:
        return self.chapters[-1] if self.chapters else None

    # -- turns and topics -------------------------------------------------------------------
    def _on_turn(self, turn: dict) -> list[dict]:
        new = turn["id"] not in self.turns
        self.turns[turn["id"]] = turn
        if not new:
            return []
        t = float(turn.get("t_start") or 0)
        out = []
        if not self.chapters:
            out += self._open(t, "", "topic")
        ch = self._chapter_at(t)
        ch.turn_ids.append(turn["id"])
        return out + self._emit(ch)

    def _chapter_at(self, t: float) -> _Ch:
        for ch in reversed(self.chapters):
            if ch.t_start <= t + 1e-6:
                return ch
        return self.chapters[0]

    def _on_claim(self, claim: dict) -> list[dict]:
        self.claims[claim["id"]] = claim
        if claim.get("topic_id"):
            self.labels[claim["topic_id"]] = claim.get("topic") or claim["topic_id"]
        tid = claim.get("turn_id")
        topics = Counter(c.get("topic_id") for c in self.claims.values() if c.get("turn_id") == tid and c.get("topic_id"))
        if not topics:
            return []
        self.turn_topic[tid] = topics.most_common(1)[0][0]
        if self.agenda or tid not in self.turns:
            return []
        return self._topic_shift()

    def _topic_of(self, ch: _Ch) -> str | None:
        counts = Counter(self.turn_topic[t] for t in ch.turn_ids if t in self.turn_topic)
        return counts.most_common(1)[0][0] if counts else None

    def _topic_shift(self) -> list[dict]:
        ch = self.current
        if ch is None or ch.source != "topic":
            return []
        out = []
        if not ch.title:                                    # first topic chapter gets its title
            topic = self._topic_of(ch)
            if topic:
                ch.topic, ch.title = topic, self.labels.get(topic, topic)
                out += self._emit(ch, force=True)
        with_topic = [t for t in ch.turn_ids if t in self.turn_topic]
        recent = with_topic[-self.shift_turns:]
        if len(recent) < self.shift_turns or len(with_topic) < 2 * self.shift_turns - 1:
            return out
        topics = {self.turn_topic[t] for t in recent}
        if len(topics) != 1:
            return out
        new_topic = topics.pop()
        old_topic = Counter(self.turn_topic[t] for t in with_topic[:-self.shift_turns]).most_common(1)[0][0]
        if new_topic == old_topic:
            return out
        first = recent[0]
        cut = ch.turn_ids.index(first)
        moved = ch.turn_ids[cut:]
        ch.turn_ids = ch.turn_ids[:cut]
        t = float(self.turns[first].get("t_start") or 0)
        for mid, m in list(ch.moments.items()):
            if m.t >= t:
                del ch.moments[mid]
        out += self._open(t, self.labels.get(new_topic, new_topic), "topic", new_topic)
        self.current.turn_ids = moved
        return out + self._emit(self.current, force=True)

    # -- key moments ------------------------------------------------------------------------
    def _moment(self, t: float, label: str, ref: str, weight: int = 1) -> list[dict]:
        if not self.chapters:
            return []
        ch = self._chapter_at(float(t))
        ch.moments[ref] = KeyMoment(t=round(float(t), 1), label=label[:140])
        ch.weights[ref] = weight
        return self._emit(ch, force=True)

    def _drop_moment(self, ref: str | None) -> list[dict]:
        for ch in self.chapters:
            if ref in ch.moments:
                del ch.moments[ref]
                return self._emit(ch, force=True)
        return []

    # -- output -----------------------------------------------------------------------------
    def _lead(self, ch: _Ch) -> list[str]:
        time: Counter = Counter()
        for tid in ch.turn_ids:
            t = self.turns.get(tid)
            if t and not is_chair(t) and not (t.get("speaker") or "").lower().startswith("unknown"):
                time[t.get("speaker")] += max(0.0, float(t.get("t_end") or 0) - float(t.get("t_start") or 0)) or 1.0
        return [name for name, _ in time.most_common(3)]

    def _event(self, ch: _Ch) -> dict:
        ranked = sorted(ch.moments, key=lambda r: (-ch.weights.get(r, 1), ch.moments[r].t))[:self.max_moments]
        moments = [ch.moments[r] for r in ranked]
        return Chapter(id=ch.id, session=self.session, title=ch.title, source=ch.source, t_start=round(ch.t_start, 1),
                       t_end=None if ch.t_end is None else round(ch.t_end, 1), lead_speakers=self._lead(ch),
                       summary=ch.summary, key_moments=sorted((KeyMoment(t=m.t, label=m.label) for m in moments),
                                                             key=lambda m: m.t),
                       turn_ids=list(ch.turn_ids)).model_dump()

    def _emit(self, ch: _Ch, force: bool = False) -> list[dict]:
        ev = self._event(ch)
        last = self._last_emit.get(ch.id)
        if last == ev:
            return []
        if not force and last is not None:
            same = {k: v for k, v in ev.items() if k != "turn_ids"} == {k: v for k, v in last.items() if k != "turn_ids"}
            if same and len(ev["turn_ids"]) - len(last["turn_ids"]) < self.emit_every:
                return []                                       # only more turns: batch them
        self._last_emit[ch.id] = ev
        return [ev]

    def snapshot(self) -> list[dict]:
        return [self._event(ch) for ch in self.chapters]

    # -- summaries (LLM) --------------------------------------------------------------------
    def due(self) -> list[_Ch]:
        out = []
        for ch in self.chapters:
            if not ch.turn_ids:
                continue
            if ch.t_end is not None and not ch.summary_closed:
                out.append(ch)
            elif ch.t_end is None and len(ch.turn_ids) - ch.summary_turns >= self.summary_every:
                out.append(ch)
        return out

    async def summarise(self, house: HouseContext | None = None, model: str = DEFAULT_MODEL,
                        max_chars: int = 9000) -> list[dict]:
        """Summarise the chapters that are due (closed and not yet summarised, or the current one every
        `summary_every` turns). Returns the updated chapter events."""
        house = house or house_context("", "en")
        out = []
        for ch in self.due():
            n_turns = len(ch.turn_ids)
            closed = ch.t_end is not None
            lines = []
            for tid in ch.turn_ids:
                t = self.turns.get(tid)
                if not t:
                    continue
                args = [c.get("point") or c.get("argument") for c in self.claims.values() if c.get("turn_id") == tid]
                body = "; ".join(a for a in args if a) or (t.get("text") or "")[:400]
                lines.append(f"- {t.get('speaker')}: {body}")
            material = "\n".join(lines)[-max_chars:]
            system = (f"You write neutral chapter summaries for a live political-analysis dashboard.\n"
                      f"HOUSE AND PROCEDURE: {house.prompt_block()}\n"
                      f"Say what was discussed and who argued what, never who is right. Do not invent "
                      f"anything that is not in the material. Write in {house.language}.")
            user = (f"CHAPTER{' (agenda item: ' + ch.title + ')' if ch.source == 'agenda' else ''}, "
                    f"{'finished' if closed else 'still going on'}.\nWHAT WAS SAID (oldest first):\n{material}")
            try:
                res = await structured(system, user, ChapterSummary, model=model, max_tokens=600)
            except Exception:  # noqa: BLE001 - a failed summary is retried next time
                continue
            ch.summary = res.summary.strip()
            if ch.source == "topic" and res.title.strip():
                ch.title = res.title.strip()
            ch.summary_turns = n_turns
            ch.summary_closed = closed
            out += self._emit(ch, force=True)
        return out
