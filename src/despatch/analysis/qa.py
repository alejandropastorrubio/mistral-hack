"""D1 · Did they answer? Question -> answer pairs labelled with the CLARITY taxonomy.

Per closed turn (call `analyse(turn)` for every turn, in order, like TurnAnalyzer):

    qa = QATracker(session, house=house_context_for(cfg))
    for event in await qa.analyse(turn):       # `qa` events, then `qa.retract` for stale ids
        publish(event)

How a pair is found (no assumption about a particular procedure):
1. The turn is a possible ANSWER if its speaker is not the chair/moderator. Consecutive turns by the
   same speaker form one answer "run" (diarisation often splits a speech; the answer to a question
   can also continue after an interruption), identified by the run's first turn.
2. CANDIDATE questions are earlier turns by someone else that look like a question (any language:
   "?", "¿", interrogative openings, "To ask ..."), found walking back from the run until the
   answerer's previous substantial turn (anything before that was theirs to answer then). This
   covers PMQs (question right before), Lords questions (tabled question, then "I beg leave"),
   committees and moderated debates (question several turns back, crosstalk in between).
3. One Mistral call reads the candidates and the answer, keeps the genuine questions put to the
   answerer, and labels each with one of CLARITY's nine evasion types. The clarity level is derived
   from the type (hierarchical labelling, as in the best SemEval-2026 Task 6 systems).
4. Quotes are checked against the transcript with `locate_quote` (literal spans only).

Ids are deterministic: qa_<question turn>_<first answer turn>. When the run grows, or a turn is
re-transcribed (pass 2), the pair is re-judged and republished with the same id; pairs that are no
longer found are retracted with `qa.retract`.
"""

from __future__ import annotations

import asyncio
import re
from difflib import SequenceMatcher

from .house import HouseContext, house_context
from .llm import DEFAULT_MODEL, DEFAULT_REASONING, structured
from .models import QA, AnswerQuality, EvasionType, QAAnalysis, QAFinding, QARetract
from .postprocess import estimate_t_audio, locate_quote

CLARITY: dict[str, AnswerQuality] = {
    "Explicit": "clear_reply",
    "Implicit": "ambivalent", "Dodging": "ambivalent", "General": "ambivalent",
    "Deflection": "ambivalent", "Partial/half-answer": "ambivalent",
    "Declining to answer": "clear_non_reply", "Claims ignorance": "clear_non_reply",
    "Clarification": "clear_non_reply",
}
EVASION_TYPES: tuple[str, ...] = tuple(CLARITY)


def quality_of(evasion_type: str) -> AnswerQuality:
    """CLARITY level of an evasion type (Explicit -> clear_reply, ...)."""
    return CLARITY[evasion_type]


# -- what looks like a question, in several languages -------------------------------------------
_SPLIT = re.compile(r"(?<=[.!?])\s+|(?=[¿¡])")
_OPENERS = re.compile(
    r"^\s*(?:and\s+|but\s+|so\s+|y\s+|pero\s+|entonces\s+)?(?:"
    # English auxiliaries + subject ("Will the Minister...", "Does she agree...")
    r"(?:will|would|can|could|does|do|did|is|are|was|were|has|have|had|should|shall|may|might|must)\s+"
    r"(?:the|he|she|my|you|they|we|it|his|her|this|that|there|any|ministers?|government)\b"
    r"|(?:what|why|when|where|which|who|whom|whose|how)\b"
    r"|to ask\b"                                   # tabled questions ("To ask His Majesty's Government...")
    # Spanish / Catalan / Portuguese / French / Italian / German interrogatives
    # (accented forms only: unaccented "que", "como", "cuando" are conjunctions)
    r"|(?:qué|por\s+qué|cómo|cuándo|cuánt[oa]s?|dónde|quién(?:es)?|cuál(?:es)?)\b"
    r"|(?:pourquoi|comment|quand|combien|est-ce que)\b"
    r"|(?:perch[eé]|quando|quanto|come mai)\b"
    r"|(?:warum|wann|wie viele|wieso|weshalb)\b"
    r")", re.I)


def question_sentences(text: str) -> list[str]:
    """Sentences of `text` that are questions ('?' / '¿' or an interrogative opening)."""
    out = []
    for s in _SPLIT.split(text or ""):
        s = s.strip()
        if len(s.split()) < 2:
            continue
        if "?" in s or "¿" in s or _OPENERS.match(s):
            out.append(s)
    return out


def looks_like_question(text: str) -> bool:
    return bool(question_sentences(text))


def is_chair(turn: dict) -> bool:
    """Chair or moderator (turns.py marks them with party 'Speaker' and/or side 'chair')."""
    name = (turn.get("speaker") or "").lower()
    if name.startswith("unknown"):
        return False
    return turn.get("party") == "Speaker" or turn.get("side") == "chair"


def _who_key(turn: dict) -> str:
    return turn.get("speaker_key") or (turn.get("speaker") or "").strip().lower()


def _num(turn_id: str) -> str:
    return turn_id.removeprefix("t_")


def _words(text: str) -> int:
    return len((text or "").split())


def _label(turn: dict) -> str:
    out = turn.get("speaker") or "Unknown"
    extra = [x for x in (turn.get("role"), turn.get("party")) if x and x != "Speaker"]
    if is_chair(turn):
        extra.append("chair/moderator")
    return f"{out} ({', '.join(extra)})" if extra else out


SYSTEM = """\
You judge whether a speaker answered the questions put to them, for a live political-analysis \
dashboard. Be strictly neutral and apply the same standard to every side. You judge only whether \
the requested information was given, never whether it is true or good policy.

HOUSE AND PROCEDURE: {house}

INPUT: some earlier turns for context, the CANDIDATE QUESTION turns (with ids) and THE ANSWER: one \
or more consecutive turns by the same speaker. Everything was transcribed live by speech \
recognition and may contain misheard words or missing punctuation.

STEP 1 - PAIRING. Keep a candidate only if it contains a genuine question or request addressed to \
the answerer, or to the government, side or role they answer for, that this answer responds to or \
was expected to respond to. Skip rhetorical questions inside a speech that expect no reply, \
questions put to someone else, procedural formulas (a question number, "if he will list his \
official engagements", "if she will make a statement") and the chair calling the next speaker. \
A candidate marked "already replied to by X" was answered by someone else: keep it only if it was \
clearly put to this answerer too (e.g. a moderator's question to every candidate). If THE ANSWER \
is mainly a new question or speech of its own put to someone else (a new questioner taking the \
floor), it answers nothing: return []. A question put to the answerer that the answer ignores IS a \
pair. One entry per question turn at most. If nothing qualifies, return "pairs": [].

STEP 2 - For each pair write `asked` (the operative request; with several sub-questions, the main \
one, usually the final explicit ask) and `given` (what the answer provides on that request).

STEP 3 - Label with exactly ONE CLARITY evasion type. Judge the core request, not every detail:
- "Explicit": the requested information or position is stated explicitly: a clear yes or no, "I \
agree", "I will" + the action asked for, the assessment, figure or date requested, a direct \
rejection of the premise ("we have built a million homes"). Extra material around it does not \
change the label. Answering a broad question ("what is your assessment", "what is your balance") \
with a direct assessment is Explicit.
- "Implicit": the information or position is given, but indirectly and has to be inferred: yes \
implied by describing the action, no implied by pointing to an alternative ("apply for a debate"), \
the premise rejected by citing contrary facts, a cause conveyed while talking about remedies.
- "General": engages the request but too vaguely to give what was asked: no date when asked when, \
no figure when asked how many, "we will do everything we can", "in due course".
- "Partial/half-answer": gives only part of what was asked: one sub-question answered and another \
left, or a different or watered-down version of the request (a Minister instead of the Prime \
Minister, a local census instead of a national one).
- "Dodging": does not engage with the subject of the request at all and talks about something else.
- "Deflection": engages the subject at first but turns to a different point instead of giving the \
requested information: attacking the asker or their side, praising its own record, changing the \
question.
- "Declining to answer": openly does not answer now: refuses, will not comment, cannot guarantee, \
a decision or reply will come later, or asks to be allowed to continue first.
- "Claims ignorance": says they do not know, are not aware, or do not have the information.
- "Clarification": does not answer and asks what the question means.
Tie-breaks: thanking or praising the asker is not an answer. Use Dodging only when the answer never \
touches the subject. When the answer gives the requested position indirectly, prefer Implicit over \
Deflection. If they say they are not aware of the facts the question rests on, use Claims ignorance.

QUOTES: question_quote is copied verbatim from the question turn and answer_quote verbatim from the \
answer (for Dodging or Deflection, the words said instead). 5-40 words each, never translated, \
corrected or stitched together from separate places.
Write asked, given and evasion_explanation in {lang}. evasion_explanation: one neutral sentence.
"""


class QATracker:
    def __init__(self, session: str, house: HouseContext | None = None, briefing: str = "",
                 model: str = DEFAULT_MODEL, reasoning: str | None = DEFAULT_REASONING,
                 window: int = 10, max_candidates: int = 3, min_answer_words: int = 5,
                 substantial_words: int = 25):
        self.session = session
        self.house = house or house_context("", "en")
        self.briefing = briefing
        self.model = model
        self.reasoning = reasoning
        self.window = window
        self.max_candidates = max_candidates
        self.min_answer_words = min_answer_words
        self.substantial_words = substantial_words
        self._turns: list[dict] = []
        self._index: dict[str, int] = {}
        self._cache: dict[str, tuple[tuple, str, list[QAFinding]]] = {}   # run start -> (cands, text, findings)
        self._published: dict[str, list[str]] = {}                        # run start -> qa ids
        self._locks: dict[str, asyncio.Lock] = {}
        self._last: dict[str, dict] = {}                                  # qa id -> what was last published

    # -- state --------------------------------------------------------------------------------
    def observe(self, turn: dict) -> None:
        if turn["id"] in self._index:
            self._turns[self._index[turn["id"]]] = turn
        else:
            self._index[turn["id"]] = len(self._turns)
            self._turns.append(turn)

    def run_of(self, turn: dict) -> list[dict]:
        """The answerer's consecutive turns ending at `turn` (oldest first)."""
        pos = self._index[turn["id"]]
        who = _who_key(turn)
        start = pos
        while start > 0 and _who_key(self._turns[start - 1]) == who:
            start -= 1
        return self._turns[start:pos + 1]

    def candidates(self, turn: dict) -> list[dict]:
        """Earlier turns by others that may hold a question this turn answers (newest first)."""
        if turn["id"] not in self._index:
            self.observe(turn)
        if is_chair(turn) or _words(turn.get("text", "")) < self.min_answer_words:
            return []
        run = self.run_of(turn)
        who = _who_key(turn)
        start = self._index[run[0]["id"]]
        out = []
        for j in range(start - 1, max(-1, start - 1 - self.window), -1):
            prev = self._turns[j]
            if _who_key(prev) == who:
                if _words(prev.get("text", "")) >= self.substantial_words:
                    break          # they had the floor before: earlier questions were theirs to answer then
                continue
            if is_chair(prev) and _words(prev.get("text", "")) < 6:
                continue           # "Order." / "I call ..."
            if looks_like_question(prev.get("text", "")):
                out.append(prev)
                if len(out) >= self.max_candidates:
                    break
        return out

    # -- analysis -----------------------------------------------------------------------------
    async def analyse(self, turn: dict, model: str | None = None, force: bool = False) -> list[dict]:
        """`qa` events for the answer run that ends with `turn`, then `qa.retract` for stale ids.

        model/force: re-judge with another model (e.g. a slow mistral-large-latest pass after the fast
        live one); the result replaces the earlier pairs under the same ids."""
        self.observe(turn)
        run = self.run_of(turn)
        key = run[0]["id"]
        async with self._locks.setdefault(key, asyncio.Lock()):
            run = self.run_of(turn)
            cands = self.candidates(turn)
            text = " ".join(t.get("text", "") for t in run)
            sig = tuple(c["id"] for c in cands)
            cached = self._cache.get(key)
            if not cands:
                findings: list[QAFinding] = []
            elif not force and cached and cached[0] == sig and SequenceMatcher(None, cached[1], text).ratio() >= 0.95:
                findings = cached[2]      # same text (e.g. only the speaker's name was corrected)
            else:
                findings = await self._ask(cands, run, model)
                self._cache[key] = (sig, text, findings)
            events = self._events(findings, cands, run)
            ids = [e["id"] for e in events]
            stale = [i for i in self._published.get(key, []) if i not in ids]
            self._published[key] = ids
            for i in stale:
                self._last.pop(i, None)
            changed = [e for e in events if self._last.get(e["id"]) != _core(e)]
            for e in changed:
                self._last[e["id"]] = _core(e)
            session = turn.get("session", self.session)
            return changed + [QARetract(id=i, session=session, answer_turn_id=key).model_dump() for i in stale]

    def prompt(self, cands: list[dict], run: list[dict]) -> tuple[str, str]:
        system = SYSTEM.format(house=self.house.prompt_block(), lang=self.house.language)
        parts = []
        if self.briefing:
            parts.append(f"SESSION BRIEFING:\n{self.briefing[:1500]}")
        start = self._index[run[0]["id"]]
        cand_ids = {c["id"] for c in cands}
        oldest = min((self._index[c["id"]] for c in cands), default=start)
        context = [t for t in self._turns[max(0, oldest - 2):start] if t["id"] not in cand_ids][-4:]
        if context:
            parts.append("EARLIER TURNS FOR CONTEXT (oldest first):\n" + "\n".join(
                f"[{t['id']}] {_label(t)}: {t.get('text', '')[-500:]}" for t in context))
        parts.append("CANDIDATE QUESTION TURNS (oldest first):\n" + "\n\n".join(
            f"[{c['id']}] {_label(c)}{self._replied(c, run)}:\n\"\"\"{_clip(c.get('text', ''), 2500)}\"\"\""
            for c in reversed(cands)))
        answer = " ".join(t.get("text", "") for t in run)
        parts.append(f"THE ANSWER by {_label(run[-1])} (turns {', '.join(t['id'] for t in run)}):\n"
                     f"\"\"\"{_clip(answer, 5000)}\"\"\"")
        return system, "\n\n".join(parts)

    def _replied(self, cand: dict, run: list[dict]) -> str:
        """' (already replied to by X at [id])' when a third person spoke at length in between."""
        who, asker = _who_key(run[-1]), _who_key(cand)
        for t in self._turns[self._index[cand["id"]] + 1:self._index[run[0]["id"]]]:
            if not is_chair(t) and _who_key(t) not in (who, asker) and _words(t.get("text", "")) >= self.substantial_words:
                return f" (already replied to by {t.get('speaker')} at [{t['id']}])"
        return ""

    async def _ask(self, cands: list[dict], run: list[dict], model: str | None = None) -> list[QAFinding]:
        system, user = self.prompt(cands, run)
        out = await structured(system, user, QAAnalysis, model=model or self.model, reasoning=self.reasoning,
                               max_tokens=2500)
        return out.pairs

    def _events(self, findings: list[QAFinding], cands: list[dict], run: list[dict]) -> list[dict]:
        by_id = {c["id"]: c for c in cands}
        answerer = run[-1]
        events, seen = [], set()
        for f in findings:
            q = by_id.get(f.question_turn_id)
            if q is None or q["id"] in seen or f.evasion_type not in CLARITY:
                continue
            seen.add(q["id"])
            q_quote = self._question_quote(q, f.question_quote)
            a_quote, a_turn, a_offset = "", run[0], 0
            for t in run:
                hit = locate_quote(t.get("text", ""), f.answer_quote)
                if hit:
                    a_quote, a_turn, a_offset = hit[0], t, hit[1]
                    break
            q_hit = locate_quote(q.get("text", ""), q_quote) if q_quote else None
            events.append(QA(
                id=f"qa_{_num(q['id'])}_{_num(run[0]['id'])}",
                session=answerer.get("session", self.session),
                question_turn_id=q["id"], answer_turn_id=run[0]["id"],
                answer_turn_ids=[t["id"] for t in run],
                asker=q.get("speaker") or "Unknown", asker_member_id=q.get("member_id"),
                answerer=answerer.get("speaker") or "Unknown", answerer_member_id=answerer.get("member_id"),
                asked=f.asked.strip(), given=f.given.strip(),
                question_quote=q_quote, answer_quote=a_quote,
                answer_quality=quality_of(f.evasion_type), evasion_type=f.evasion_type,
                evasion_explanation=f.evasion_explanation.strip(),
                t=_t(a_turn, a_offset), t_question=_t(q, q_hit[1] if q_hit else 0),
            ).model_dump())
        return events

    @staticmethod
    def _question_quote(q: dict, quote: str) -> str:
        """Literal span of the question turn: the model's quote if it is really there, otherwise the
        last question sentence of the turn (still literal), otherwise ''."""
        hit = locate_quote(q.get("text", ""), quote) if quote else None
        if hit:
            return hit[0]
        sentences = question_sentences(q.get("text", ""))
        return sentences[-1] if sentences else ""


def _core(event: dict) -> dict:
    """What makes a qa event worth republishing (not the growing list of answer turns or the time)."""
    return {k: event[k] for k in ("question_turn_id", "asker", "answerer", "evasion_type", "question_quote",
                                  "answer_quote")}


def _clip(text: str, limit: int) -> str:
    """Long turns keep their beginning (where answers usually start) and their end."""
    if len(text) <= limit:
        return text
    head = int(limit * 0.65)
    return text[:head] + " [...] " + text[-(limit - head):]


def _t(turn: dict, offset: int) -> float:
    if "t_start" in turn and "t_end" in turn:
        return estimate_t_audio(turn, offset)
    return float(turn.get("t_start") or 0.0)
