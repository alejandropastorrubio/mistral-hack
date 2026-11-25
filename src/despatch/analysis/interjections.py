"""D4 · Interruptions and procedure as data, by rule (no LLM).

    det = InterjectionDetector(session)
    for event in det.on_turn(turn):        # every closed turn, in order (pass 2 re-evaluates)
        publish(event)
    for event in det.on_floor(floor):      # every published `floor` event (official log)
        publish(event)

Kinds:
- chair_order     the chair/moderator calls for order ("Order", "Silencio", "Señorías",
                  "dejen terminar"). target = a speaker the chair names, if any; holder = who
                  had the floor.
- point_of_order  someone raises a point of order ("point of order", "cuestión de orden",
                  "por alusiones", "rappel au règlement"...), in the first words of their turn,
                  or the official log shows "Point of order" followed by a member.
- intervention    A speaks, B cuts in briefly, A resumes; with "give way" language on either
                  side (Westminster-style interventions).
- heckle          the same A-B-A pattern with a very short B and no give-way language
                  (crosstalk in debates, a remark shouted from the benches that the ASR caught).

Ids: ij_<turn of the interjection> (transcript) or ij_f<ms> (official log only), so re-evaluating
a turn republishes the same id; `interjection.retract` withdraws one that no longer holds.
"""

from __future__ import annotations

import re

from .models import Interjection
from .qa import _who_key, is_chair

ORDER = re.compile(
    r"(?<!point of )(?<!points of )\border\b(?!\s+(?:paper|of\b|to\b|that\b|in council|for\b|book))"
    r"|\b(?:calm down|resume (?:his|her|their) seat|sit down)\b"
    r"|(?<!de )(?<!del )\borden\b(?!\s+del d[ií]a)|\bsilencio\b|\bguarden silencio\b|\bseñor[ií]as,? por favor\b"
    r"|\bpor favor,? señor[ií]as\b|\bno (?:le )?interrump\w*|\brespeten (?:el|los) turnos?\b|\bdejen terminar\b"
    r"|\bd[ée]jele terminar\b"
    r"|\bsilence\b|\bà l'ordre\b|\bzur ordnung\b|\bruhe bitte\b|\bsilenzio\b|\ball'ordine\b|\bsil[êe]ncio\b",
    re.I)

POINT_OF_ORDER = re.compile(
    r"\bpoints? of order\b|\bcuesti[oó]n de orden\b|\bpor alusiones\b|\brappel au r[eè]glement\b"
    r"|\bzur gesch[äa]ftsordnung\b|\brichiamo al regolamento\b|\bsull'ordine dei lavori\b"
    r"|\bquest[aã]o de ordem\b|\bponto de ordem\b", re.I)

GIVE_WAY = re.compile(r"\bgive way\b|\bgiving way\b|\bgive way\?|\bwill (?:the|my) [^.?]{0,60}?(?:give way|allow me)"
                      r"|\bon that (?:very )?point\b|\bintervention\b|\bzwischenfrage\b"
                      r"|\bme permettez-vous de vous interrompre\b", re.I)


def _words(text: str) -> int:
    return len((text or "").split())


def _sentence_at(text: str, pos: int) -> str:
    start = max(text.rfind(".", 0, pos), text.rfind("?", 0, pos), text.rfind("!", 0, pos)) + 1
    ends = [i for i in (text.find(".", pos), text.find("?", pos), text.find("!", pos)) if i >= 0]
    end = (min(ends) + 1) if ends else len(text)
    return text[start:end].strip()


def _t(turn: dict, offset: int = 0) -> float:
    t0, t1 = float(turn.get("t_start") or 0), float(turn.get("t_end") or turn.get("t_start") or 0)
    return round(t0 + (offset / max(1, len(turn.get("text") or ""))) * (t1 - t0), 1)


class InterjectionDetector:
    def __init__(self, session: str, heckle_words: int = 20, heckle_seconds: float = 10.0,
                 intervention_words: int = 150):
        self.session = session
        self.heckle_words = heckle_words
        self.heckle_seconds = heckle_seconds
        self.intervention_words = intervention_words
        self._turns: list[dict] = []
        self._index: dict[str, int] = {}
        self._emitted: dict[str, dict] = {}          # interjection turn id -> event
        self._pending_poo: float | None = None       # "Point of order" seen in the floor log
        self._last_chair: str | None = None

    # -- transcript -------------------------------------------------------------------------
    def on_turn(self, turn: dict) -> list[dict]:
        if turn["id"] in self._index:
            self._turns[self._index[turn["id"]]] = turn
        else:
            self._index[turn["id"]] = len(self._turns)
            self._turns.append(turn)
        pos = self._index[turn["id"]]
        out = self._judge(pos)
        if pos >= 1:   # the turn before can only be judged now (A-B-A needs the second A)
            out += self._judge(pos - 1)
        return out

    def _judge(self, pos: int) -> list[dict]:
        turn = self._turns[pos]
        new = self._classify(pos)
        old = self._emitted.get(turn["id"])
        if new is None:
            if old is None:
                return []
            del self._emitted[turn["id"]]
            return [{"type": "interjection.retract", "id": old["id"], "session": old["session"],
                     "turn_id": turn["id"]}]
        if old == new:
            return []
        self._emitted[turn["id"]] = new
        return [new]

    def _holder(self, pos: int, exclude: str | None = None) -> str | None:
        for prev in reversed(self._turns[:pos]):
            if not is_chair(prev) and _who_key(prev) != exclude:
                return prev.get("speaker")
        return None

    def _named(self, text: str, pos: int) -> str | None:
        """A speaker of this sitting named by surname in `text` (most recent first)."""
        seen = set()
        for prev in reversed(self._turns[:pos]):
            name = prev.get("speaker") or ""
            if is_chair(prev) or name in seen or name.lower().startswith("unknown"):
                continue
            seen.add(name)
            surname = name.split()[-1] if name.split() else ""
            if len(surname) > 2 and re.search(rf"\b{re.escape(surname)}\b", text, re.I):
                return name
        return None

    def _event(self, turn: dict, kind: str, by: str, target: str | None, holder: str | None,
               quote: str, offset: int = 0) -> dict:
        return Interjection(id=f"ij_{turn['id'].removeprefix('t_')}", session=turn.get("session", self.session),
                            turn_id=turn["id"], by=by, target=target, holder=holder, t=_t(turn, offset),
                            kind=kind, quote=quote, source="transcript").model_dump()

    def _classify(self, pos: int) -> dict | None:
        turn = self._turns[pos]
        text = turn.get("text") or ""
        who = turn.get("speaker") or "Unknown"
        if is_chair(turn):
            self._last_chair = who
            m = ORDER.search(text)
            if m:
                return self._event(turn, "chair_order", who, self._named(text, pos), self._holder(pos),
                                   _sentence_at(text, m.start()), m.start())
            return None
        head = " ".join(text.split()[:25])
        m = POINT_OF_ORDER.search(head)
        if m and not re.search(r"\b(?:not|no es|no)\s+(?:a\s+|una\s+)?" + re.escape(m.group()), head, re.I):
            return self._event(turn, "point_of_order", who, self._last_chair, self._holder(pos, _who_key(turn)),
                               _sentence_at(text, m.start()), m.start())
        # A - B - A: B cut in on A (only judged once the second A has arrived)
        if pos < 1 or pos + 1 >= len(self._turns):
            return None
        before, after = self._turns[pos - 1], self._turns[pos + 1]
        if is_chair(before) or is_chair(after):
            return None
        a1, b, a2 = _who_key(before), _who_key(turn), _who_key(after)
        if a1 != a2 or a1 == b or not a1 or not b or any(k.startswith("unknown") for k in (a1, b)):
            return None            # not A-B-A, or we cannot tell who is who
        words = _words(text)
        seconds = float(turn.get("t_end") or 0) - float(turn.get("t_start") or 0)
        holder = before.get("speaker")
        give_way = GIVE_WAY.search(text) or GIVE_WAY.search((before.get("text") or "")[-200:])
        if give_way and words <= self.intervention_words:
            return self._event(turn, "intervention", who, holder, holder, text if words <= 40 else _sentence_at(text, 0))
        if words <= self.heckle_words or (words <= 2 * self.heckle_words and 0 < seconds <= self.heckle_seconds):
            return self._event(turn, "heckle", who, holder, holder, text.strip())
        return None

    # -- official log -----------------------------------------------------------------------
    def on_floor(self, entry: dict) -> list[dict]:
        """`floor` events: 'Point of order' in the log, then the member who raised it."""
        label = (entry.get("label") or "").strip()
        t = float(entry.get("t") or 0)
        if entry.get("kind") == "procedure" and POINT_OF_ORDER.search(label):
            self._pending_poo = t
            return []
        if entry.get("kind") == "chair" and entry.get("name"):
            self._last_chair = entry["name"]
        if entry.get("kind") == "member" and self._pending_poo is not None:
            if t - self._pending_poo <= 90:
                self._pending_poo = None
                # the transcript may already have it (same person, close in time): do not double it
                for ev in self._emitted.values():
                    if ev["kind"] == "point_of_order" and abs(ev["t"] - t) < 90:
                        return []
                ms = max(0, round(t * 1000))
                return [Interjection(id=f"ij_f{ms:08d}", session=entry.get("session", self.session), turn_id=None,
                                     by=entry.get("name") or "Unknown", target=self._last_chair, holder=None, t=t,
                                     kind="point_of_order", quote=label, source="floor_log").model_dump()]
            self._pending_poo = None
        return []
