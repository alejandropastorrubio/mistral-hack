"""Alert rules and how they match the events of a sitting (F1, F2).

A rule is "who / what" filters plus the kinds of moment that should fire it:

    filters   keywords, organisations, topics (what is talked about) and people (who)
    triggers  mention       a turn mentions a keyword or organisation (by one of `people`, if any)
              speaks        one of `people` takes the floor
              dodge         a question went unanswered (`answer_quality` clear_non_reply; with
                            `include_partial`, also ambivalent answers)
              false_claim   a claim was rated false or misleading (final checks only)
              commitment    a firm commitment
              contradiction a speaker contradicts their own record (`consistency` events, when
                            another feature publishes them)
              call_list     one of `people` is down to speak (F4, from the parliamentlive call list)
              urgent_question  an urgent question was granted (F4)

For the analysis triggers (dodge, false_claim, commitment, contradiction) an empty filter means
"any": "tell me every dodged question". When filters are set, the moment must involve one of the
people *and* mention one of the terms or topics (each side only if it is set).

`SittingContext` keeps what matching needs from earlier events (turn texts, claims). Matching is
pure: the same code runs live and for the preview over logged sittings.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field

TRIGGERS = ("mention", "speaks", "dodge", "false_claim", "commitment", "contradiction",
            "call_list", "urgent_question")
ANALYSIS = ("dodge", "false_claim", "commitment", "contradiction")
EARLY = ("call_list", "urgent_question")
URGENCY = ("now", "digest")
KIND_LABEL = {"mention": "mention", "speaks": "spoke", "dodge": "dodge", "false_claim": "false claim",
              "commitment": "commitment", "contradiction": "contradiction", "call_list": "on the call list",
              "urgent_question": "urgent question"}


def _clean_list(values) -> list[str]:
    out = []
    for v in values or []:
        v = re.sub(r"\s+", " ", str(v)).strip()
        if v and v.lower() not in {x.lower() for x in out}:
            out.append(v[:80])
    return out[:40]


def new_id() -> str:
    return "r_" + uuid.uuid4().hex[:10]


@dataclass
class Rule:
    id: str = field(default_factory=new_id)
    name: str = ""
    sentence: str = ""                         # the sentence it was made from (F3), if any
    keywords: list[str] = field(default_factory=list)
    organisations: list[str] = field(default_factory=list)
    people: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    triggers: list[str] = field(default_factory=lambda: ["mention"])
    include_partial: bool = False              # dodge: ambivalent answers count too
    urgency: str = "now"                       # now | digest
    channels: list[dict] = field(default_factory=list)   # [{kind: email|slack|webhook, ...}]
    sessions: list[str] = field(default_factory=list)    # empty = every sitting
    lead_minutes: int = 15                     # call list: warn again when the turn is this close
    enabled: bool = True
    muted_until: float | None = None           # epoch seconds
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    @classmethod
    def from_dict(cls, data: dict) -> "Rule":
        data = dict(data or {})
        known = {f for f in cls.__dataclass_fields__}
        rule = cls(**{k: v for k, v in data.items() if k in known})
        rule.normalise()
        return rule

    def normalise(self) -> "Rule":
        self.keywords = _clean_list(self.keywords)
        self.organisations = _clean_list(self.organisations)
        self.people = _clean_list(self.people)
        self.topics = _clean_list(self.topics)
        self.sessions = _clean_list(self.sessions)
        self.triggers = [t for t in dict.fromkeys(self.triggers or []) if t in TRIGGERS]
        if self.urgency not in URGENCY:
            self.urgency = "now"
        self.name = (self.name or "").strip()[:120] or self.default_name()
        self.sentence = (self.sentence or "").strip()[:500]
        self.lead_minutes = max(1, min(120, int(self.lead_minutes or 15)))
        self.channels = [c for c in (self.channels or []) if isinstance(c, dict) and c.get("kind")]
        return self

    def default_name(self) -> str:
        what = self.keywords + self.organisations + self.topics
        bits = []
        if self.people:
            bits.append(", ".join(self.people[:2]))
        if what:
            bits.append(", ".join(what[:3]))
        return " · ".join(bits) or "All sittings"

    def to_dict(self) -> dict:
        return {f: getattr(self, f) for f in self.__dataclass_fields__}

    @property
    def terms(self) -> list[str]:
        return self.keywords + self.organisations

    def muted(self, now: float | None = None) -> bool:
        return bool(self.muted_until and (now or time.time()) < self.muted_until)

    def applies_to(self, session: str) -> bool:
        return not self.sessions or session in self.sessions


@dataclass
class Match:
    rule_id: str
    session: str
    kind: str          # one of TRIGGERS
    key: str           # what makes it unique within the rule (one alert per moment)
    text: str          # one line, for people
    t: float | None = None        # second of the sitting
    t_end: float | None = None
    speaker: str | None = None
    quote: str | None = None
    term: str | None = None       # what matched
    utc: str | None = None

    @property
    def id(self) -> str:
        return f"{self.rule_id}|{self.session}|{self.key}"

    def to_dict(self) -> dict:
        return {"id": self.id, "rule_id": self.rule_id, "session": self.session, "kind": self.kind,
                "key": self.key, "text": self.text, "t": self.t, "t_end": self.t_end, "speaker": self.speaker,
                "quote": self.quote, "term": self.term, "utc": self.utc}


# -- text matching ------------------------------------------------------------------------------
_RX: dict[str, re.Pattern] = {}


def term_rx(term: str) -> re.Pattern:
    """Whole words, any case, a plural 's' allowed: 'NHS' matches "the NHS's", not "NHSX"."""
    rx = _RX.get(term)
    if rx is None:
        words = [re.escape(w) for w in term.split()]
        body = r"[\s\-]+".join(words)
        rx = _RX[term] = re.compile(rf"(?<![\w]){body}(?:'?s)?(?![\w])", re.I)
    return rx


def find_term(terms: list[str], *texts: str | None) -> str | None:
    blob = " \n ".join(t for t in texts if t)
    if not blob:
        return None
    for term in terms:
        if term_rx(term).search(blob):
            return term
    return None


def name_key(name: str | None) -> str:
    """'Rt Hon Sir Keir Starmer MP' -> 'keirstarmer' (the same key the live feeds use)."""
    if not name:
        return ""
    name = re.sub(r"\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC)\b\.?", " ", name)
    return re.sub(r"[^a-z]", "", name.lower())


def person_matches(people: list[str], *names: str | None) -> str | None:
    """The watched person among `names`: same name key, or a surname-only watch ('Reeves')."""
    for p in people:
        pk = name_key(p)
        if not pk:
            continue
        for n in names:
            nk = name_key(n)
            if not nk:
                continue
            if nk == pk or (len(p.split()) == 1 and len(pk) >= 4 and nk.endswith(pk)):
                return n
    return None


def clip(text: str | None, n: int = 220) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def snippet(text: str | None, term: str | None, width: int = 90) -> str:
    """A few words either side of the matched term."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not term:
        return clip(text, 2 * width)
    m = term_rx(term).search(text)
    if not m:
        return clip(text, 2 * width)
    a, b = max(0, m.start() - width), min(len(text), m.end() + width)
    out = text[a:b]
    return ("…" if a else "") + out + ("…" if b < len(text) else "")


# -- what earlier events tell us ------------------------------------------------------------------
class SittingContext:
    """Turns and claims of one sitting (after its last reset), for events that refer back to them."""

    def __init__(self, session: str):
        self.session = session
        self.turns: dict[str, dict] = {}
        self.claims: dict[str, dict] = {}
        self.retracted: set[str] = set()

    def observe(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "session.reset":
            self.turns.clear(), self.claims.clear(), self.retracted.clear()
        elif kind == "turn" and event.get("id"):
            self.turns[event["id"]] = {**self.turns.get(event["id"], {}), **event}
        elif kind == "claim" and event.get("id"):
            self.claims[event["id"]] = event
        elif kind == "claim.retract" and event.get("id"):
            self.claims.pop(event["id"], None)
            self.retracted.add(event["id"])

    def turn_text(self, turn_id: str | None) -> str:
        return (self.turns.get(turn_id or "") or {}).get("text") or ""

    def turn(self, turn_id: str | None) -> dict:
        return self.turns.get(turn_id or "") or {}


def is_urgent_question(label: str | None) -> bool:
    return bool(re.match(r"^\s*urgent question\b", label or "", re.I))


def uq_subject(label: str) -> str:
    """'Urgent Question: To ask the Secretary of State for Transport if he will make a statement on X'
    -> 'To ask the Secretary of State for Transport if he will make a statement on X'."""
    return re.sub(r"^\s*urgent question\s*[:\-–]?\s*", "", label or "", flags=re.I).strip() or "granted"


def text_terms(rule: Rule) -> list[str]:
    """What to look for in what is said: the specific words; broad topics only when there are none."""
    return rule.terms or rule.topics


def _filters_ok(rule: Rule, names: tuple, texts: tuple, topic: str | None = None) -> tuple[bool, str | None]:
    """Analysis triggers: people (if set) and words/topics (if set) must both match. A topic also
    matches the structured topic the analysis gave the moment (a claim's topic)."""
    if rule.people and not person_matches(rule.people, *names):
        return False, None
    if not (rule.terms or rule.topics):
        return True, None
    if topic and rule.topics:
        for tp in rule.topics:
            if name_key(tp) and name_key(tp) in name_key(topic):
                return True, tp
    hit = find_term(text_terms(rule), *texts)
    return (hit is not None), hit


def match_event(rule: Rule, event: dict, ctx: SittingContext) -> list[Match]:
    """What this event fires for this rule (usually nothing)."""
    if not rule.enabled or not rule.applies_to(event.get("session") or ""):
        return []
    kind, session, trig = event.get("type"), event.get("session") or "", set(rule.triggers)
    out: list[Match] = []

    if kind == "turn" and event.get("text") and event.get("id"):
        speaker = event.get("speaker")
        is_person = person_matches(rule.people, speaker) if rule.people else None
        wanted = text_terms(rule)
        term = find_term(wanted, event.get("text")) if wanted else None
        if "mention" in trig and term and (not rule.people or is_person):
            verb = f"mentioned “{term}”" if rule.terms else f"spoke about {term}"
            out.append(Match(rule.id, session, "mention", f"mention:{event['id']}",
                             f"{speaker or 'Someone'} {verb}: {snippet(event.get('text'), term)}",
                             t=event.get("t_start"), t_end=event.get("t_end"), speaker=speaker,
                             quote=snippet(event.get("text"), term), term=term))
        elif "speaks" in trig and is_person and (term or not wanted):
            about = f" on {term}" if term else ""
            out.append(Match(rule.id, session, "speaks", f"speaks:{event['id']}",
                             f"{speaker} spoke{about}: {snippet(event.get('text'), term) if term else clip(event.get('text'), 160)}",
                             t=event.get("t_start"), t_end=event.get("t_end"), speaker=speaker,
                             quote=snippet(event.get("text"), term) if term else clip(event.get("text"), 220), term=term))

    elif kind == "qa" and "dodge" in trig and event.get("id"):
        quality = event.get("answer_quality")
        if quality == "clear_non_reply" or (rule.include_partial and quality == "ambivalent"):
            q_text, a_text = ctx.turn_text(event.get("question_turn_id")), ctx.turn_text(event.get("answer_turn_id"))
            ok, hit = _filters_ok(rule, (event.get("answerer"),),
                                  (event.get("asked"), event.get("given"), event.get("question_quote"),
                                   event.get("answer_quote"), q_text, a_text))
            if ok:
                who = event.get("answerer") or "The minister"
                how = "did not answer" if quality == "clear_non_reply" else "only partly answered"
                about = f" on {hit}" if hit else ""
                asked = clip(event.get("asked"), 140)
                out.append(Match(rule.id, session, "dodge", f"qa:{event['id']}",
                                 f"{who} {how} {event.get('asker') or 'a question'}{about}: “{asked}”",
                                 t=event.get("t_question") or event.get("t"),
                                 t_end=ctx.turn(event.get("answer_turn_id")).get("t_end"),
                                 speaker=event.get("answerer"), quote=clip(event.get("answer_quote"), 220), term=hit))

    elif kind in ("check", "check.review") and "false_claim" in trig and event.get("claim_id"):
        # E8: in editor mode only a verdict an editor confirmed or set raises an alert; an editor's
        # override of a false verdict to anything else never does (same dedupe key either way)
        from despatch.live.editor import editor_mode
        reviewed = kind == "check.review"
        if not reviewed and editor_mode():
            return out
        if event.get("status") in ("contradicted", "misleading") and (reviewed or event.get("final") is not False) \
                and event["claim_id"] not in ctx.retracted:
            claim = ctx.claims.get(event["claim_id"]) or {}
            ok, hit = _filters_ok(rule, (claim.get("speaker"),),
                                  (claim.get("quote"), claim.get("argument"), claim.get("topic"),
                                   event.get("summary")), topic=claim.get("topic"))
            if ok:
                rated = "false" if event["status"] == "contradicted" else "misleading"
                out.append(Match(rule.id, session, "false_claim", f"check:{event['claim_id']}",
                                 f"{claim.get('speaker') or 'A speaker'}: a claim"
                                 f"{' on ' + hit if hit else ''} was rated {rated}. {clip(claim.get('argument') or claim.get('quote'), 160)}",
                                 t=claim.get("t_audio") or event.get("t_audio"), speaker=claim.get("speaker"),
                                 quote=clip(claim.get("quote"), 220), term=hit))

    elif kind == "commitment" and "commitment" in trig and event.get("id"):
        if event.get("firmness") != "soft":
            ok, hit = _filters_ok(rule, (event.get("speaker"),), (event.get("summary"), event.get("quote"),
                                                                   ctx.turn_text(event.get("turn_id"))))
            if ok:
                out.append(Match(rule.id, session, "commitment", f"commitment:{event['id']}",
                                 f"{event.get('speaker') or 'A speaker'} made a firm commitment: "
                                 f"{clip(event.get('summary') or event.get('quote'), 180)}",
                                 t=event.get("t"), speaker=event.get("speaker"),
                                 quote=clip(event.get("quote"), 220), term=hit))

    elif kind == "floor" and "urgent_question" in trig and event.get("kind") == "item":
        label = event.get("label") or ""
        if is_urgent_question(label) and (not text_terms(rule) or find_term(text_terms(rule), label)):
            out.append(Match(rule.id, session, "urgent_question", f"uq:{name_key(uq_subject(label))[:80]}",
                             f"Urgent question: {clip(uq_subject(label), 200)}", t=event.get("t"),
                             utc=event.get("utc"), term=find_term(text_terms(rule), label) if text_terms(rule) else None))

    elif kind == "consistency" and "contradiction" in trig:
        # D6 (another feature): a speaker contradicts their own record. The schema is not fixed yet,
        # so read the fields it is likely to carry and only fire on an actual contradiction.
        verdict = str(event.get("verdict") or event.get("status") or event.get("kind") or "contradiction").lower()
        if any(w in verdict for w in ("contradict", "inconsistent", "reversal", "u-turn")):
            speaker = event.get("speaker") or event.get("name")
            text = event.get("summary") or event.get("explanation") or event.get("text") or ""
            ok, hit = _filters_ok(rule, (speaker,), (text, event.get("quote"), event.get("record"),
                                                      event.get("topic"), ctx.turn_text(event.get("turn_id"))),
                                  topic=event.get("topic"))
            if ok:
                ref = event.get("id") or f"{event.get('turn_id')}:{speaker}"
                out.append(Match(rule.id, session, "contradiction", f"consistency:{ref}",
                                 f"{speaker or 'A speaker'} contradicts their own record: {clip(text, 180)}",
                                 t=event.get("t") or ctx.turn(event.get("turn_id")).get("t_start"), speaker=speaker,
                                 quote=clip(event.get("quote"), 220), term=hit))
    return out


def import_watch_rules(watch: dict) -> list[Rule]:
    """The old list could mix "any dodge" with "these people": split it so nothing changes meaning."""
    terms, people = _clean_list(watch.get("terms")), _clean_list(watch.get("people"))
    rules = []
    if terms:
        rules.append(Rule(name=f"Words: {', '.join(terms[:3])}", keywords=terms, triggers=["mention"]).normalise())
    if people:
        rules.append(Rule(name=f"People: {', '.join(people[:3])}", people=people, triggers=["speaks"]).normalise())
    analysis = [t for t, on in (("false_claim", watch.get("falsehood")), ("dodge", watch.get("dodge")),
                                 ("commitment", watch.get("promise"))) if on]
    if analysis:
        rules.append(Rule(name="Analysis findings", triggers=analysis).normalise())
    return rules
