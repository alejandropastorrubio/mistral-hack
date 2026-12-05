"""Salience gate: only substantive points reach the visible live graph.

Every incoming claim (and every contribution on the turns path) gets an internal
decision BEFORE it can create a topic, subtopic, card or bullet:

    visible   importance >= 2: a policy claim or clarification, a specific question or
              answer, a proposal or commitment, attributed evidence or a figure, a concrete
              case or consequence, a criticism with specific substance (3 = central)
    held      importance 1: generic rhetoric, a slogan or insult with no specific content,
              a point with no information. Kept in the ledger, not on the map; promoted
              when the same MP later makes a substantive point on the same subject.
    filtered  importance 0: a complete procedural or ceremonial unit (the chair, calls,
              "Order", thanks, tributes, condolences, congratulations, the engagements
              ritual, bill presentations, reading dates...)
    merged    the same MP repeating a point already visible: the claim is added to that
              bullet's sources (kept as a distinct source record), never a new bullet
    pending   (model mode) waiting for the model's verdict, which rides on the existing
              placement call: no extra model call per claim

The gate is conservative: substance is the default. A rule removes only a complete
routine unit, and any substance cue (a figure, a question, a policy noun, a second
reporting clause) sends procedural wording on instead of dropping it. A model failure is
never read as "procedural": the deterministic decision stays, labelled as such.

Nothing is deleted. Every decision, with its reason, source and history, is in
`LiveGraph.snapshot()["pipeline"]["salience"]`.

Neutrality: this is a filter on content TYPE, not a political judgement. The inputs are
the reported argument, its quote, its figures and its topic labels. `stance`, `party`
and the speaker's name are never read. The only speaker fact used is whether the speaker
is the chair (a role, README §3). Duplicates are looked for only among the SAME
speaker's visible points, compared by text. No minimum length, number of speakers or
number of supporting claims is ever required.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from despatch.text import parse_numbers

from .extraction import has_substance, is_chair
from .models import Claim, slug

VISIBLE, HELD, FILTERED, MERGED, PENDING = "visible", "held", "filtered", "merged", "pending"

# Fixed reason labels (the model must pick one of these; anything else is normalised).
REASONS = ("procedural", "ceremonial", "courtesy", "chair", "rhetoric", "no-information",
           "repetition", "policy-claim", "question", "proposal", "figure", "evidence",
           "constituency-case", "consequence", "central")
_REASON_CAP = {"procedural": 0, "ceremonial": 0, "courtesy": 0, "chair": 0,
               "rhetoric": 1, "no-information": 1, "repetition": 1}

# ----------------------------------------------------------------------- stage A lists

# Topic / subtopic labels or slugs that are never a subject. A claim filed under one of
# these is filtered if it carries no substance, and moved to the honest holding topic
# ("Unsorted speech") if it does: procedural vocabulary can describe a real consequence.
PROCEDURAL_SLUGS = re.compile(
    r"^(procedur\w*|parliamentary-(business|procedure|process|ritual)|house-business|"
    r"business-of-the-house|engagements?|points?-of-order|order-paper|"
    r"tributes?|condolences?|thanks|thanking|greetings?|welcomes?|ritual\w*|courtes\w*|"
    r"presentation-of-bills?|bills?-presentation|ten-minute-rule\w*|speaker-s-calls?|"
    r"chair(ing)?|pmqs-opening|opening-remarks|sympath\w*|congratulations?|"
    r"questions?|government-response|criticism|attacks?|rhetoric)(-|$)"
    r"|(^|-)(tributes?|condolences?|points?-of-order|engagements-question)(-|$)"
)

_LEAD = r"^\s*(also\s+|again\s+|first\s+|then\s+)?"
# (reason, pattern) on the reported argument ("Said…", "Asked…"), case-insensitive.
_CEREMONY_RAW = [
    ("ceremonial", r"\b(paid|pays|pay|paying|added (his|her|their|a)) (warm |a |my |our )?tributes?\b"),
    ("ceremonial", r"\b(add|send|offer|extend)(ing)? (my|our|the house's) (deepest |sincere |heartfelt )?(condolences|sympathies)\b"),
    ("ceremonial", r"\btributes? to\b"),
    ("ceremonial", r"\bcondolences?\b"),
    ("ceremonial", r"\b(expressed|offered|sent|extended) (his|her|their|the house's|deep(est)? )?\s*"
                   r"(sympathy|sympathies|best wishes|gratitude|thanks)\b"),
    ("ceremonial", r"\bwished .{0,60}\b(well|happy|a speedy recovery|good luck|the best)\b"),
    ("ceremonial", r"\b(the late|passed away|died suddenly|sad news)\b"),
    ("ceremonial", r"^\s*(he|she) was (a|an|the) (very )?(kind|good|great|generous|wonderful|dedicated|fine|"
                   r"much[- ]loved|loyal|true|decent|brilliant|devoted)\b[\w ,'-]{0,80}\b(friend|whip|colleague|mp|"
                   r"member|servant|man|woman|parliamentarian|campaigner)\b"),
    ("ceremonial", r"\b(remember|remembered) (him|her|them|[\w' ]{0,30}) with (love|affection|fondness)\b"),
    ("ceremonial", r"^\s*[\w' -]{0,40}\bis a (phenomenal|remarkable|fantastic|great|historic|tremendous) "
                   r"(achievement|victory|result|win)\.?\s*$"),
    ("ceremonial", r"\bcongratulat\w*\b"),
    ("ceremonial", r"^\s*(tomorrow|today|this week|this month|next week) (is|marks) (the )?(international|national|world|global) "
                   r"[\w' ]{0,40}\b(day|week|month)\b"),
    ("ceremonial", r"\bjoin(ed)? (him|her|them|me|others|the house)? ?in (congratulating|thanking|"
                   r"welcoming|paying tribute|celebrating|recognising|recognizing|marking|wishing|"
                   r"sending|offering|remembering)\b"),
    ("courtesy", _LEAD + r"thanked\b"),
    ("courtesy", _LEAD + r"(said|stated) (he|she|they|it) (was|were) (grateful|delighted|pleased|"
                         r"proud|honoured|glad) to (welcome|meet|join|see|visit|hear)\b"),
    ("courtesy", _LEAD + r"(said|stated) it (was|had been) a (pleasure|privilege|delight) to\b"),
    ("courtesy", _LEAD + r"welcomed (the|his|her|their|my)?\s*(right )?(hon(ourable)?\.? )?"
                         r"(friend|colleague|members?|visitors?|guests?|delegation|everyone)\b"),
    ("courtesy", _LEAD + r"(credited|commended|praised) (the|his|her|their|my)?\s*"
                         r"(right )?(hon(ourable)?\.? )?(member|friend|gentleman|lady|colleague)\b"),
    ("courtesy", r"\b(gave|give|giving|would not give|refused to give) way\b"),
    ("courtesy", r"\bcredit to (my|the|her|his) (right )?(hon(ourable)?\.? )?(friend|member|gentleman|lady|colleague)\b"),
    ("courtesy", r"\b(has been|is|was) (a|an) (formidable|tireless|brilliant|great|fantastic|passionate|doughty|"
                 r"outstanding|wonderful|real) (campaigner|champion|advocate|servant|colleague|friend)\b"),
    ("courtesy", r"\bit (was|is|has been) (a|an) (real |great )?(pleasure|privilege|delight|honour) to\b"),
    ("courtesy", r"\b(speaks|spoke) (very )?highly of\b"),
    ("courtesy", r"^\s*(can|may|could) i (thank|welcome|commend|praise)\b"),
    ("procedural", r"^\s*(the )?[A-Z][\w'()-]*( [A-Z(][\w'()-]*){0,8} Bill\.?\s*$"),
    ("procedural", _LEAD + r"(said|stated|noted) (he|she|they) had (had )?meetings with ministerial colleagues\b"),
    ("procedural", r"\bmeetings with ministerial colleagues and others\b"),
    ("procedural", r"\b(list|listed|asked about) (his|her|their|the prime minister's) engagements\b"),
    ("procedural", r"\bengagements for (the day|today|wednesday)\b"),
    ("procedural", r"\bcalled (on|upon) [a-z ]{0,40}to (ask|speak|put) (a|his|her|their|the|the next) "
                   r"(question|supplementary)\b"),
    ("procedural", r"\b(question number \w+|asked question \w+|asked the first question)\b"),
    ("procedural", r"\bpresent(ed|s|ing)? (a|the|his|her|their) [\w' -]{0,80}\bbill\b"),
    ("procedural", r"\bpresentation of (a |the )?bills?\b"),
    ("procedural", r"\bsecond reading\b.{0,40}\b(on|for|would be|will be|set for|named)\b"),
    ("procedural", r"\b(named|gave|set|asked for) (the )?(date|day) (for|of) (the )?second reading\b"),
    ("procedural", r"\b(moved|beg(ged)? to move) that leave be given to bring in a bill\b"),
    ("procedural", r"\bcalled (the house to )?order\b|^\s*(said|called) \"?order\"?\.?\s*$"),
    ("procedural", r"\b(concluded|ended|completed) prime minister'?s questions\b"),
    ("procedural", r"^\s*raised a point of order\.?\s*$"),
    ("procedural", r"\basked (members|the house|colleagues) (to be|for) (brief|short|shorter)\b"),
]
CEREMONY = [(reason, re.compile(rx, re.IGNORECASE)) for reason, rx in _CEREMONY_RAW]
# "Called Tim Farron." / "Called Sir Ed Davey, leader of the Liberal Democrats."
_CALLED_NAME = re.compile(_LEAD + r"(called|named|introduced) (?!for\b|on\b|upon\b|out\b)"
                          r"(Sir |Dame |Dr |Mr |Mrs |Ms |Miss |the (right )?hon(ourable)?\.? )?"
                          r"[A-Z][a-z]+( [A-Z][a-z']+){0,3}\s*(,[^?]*)?\.?\s*$")

# ----------------------------------------------------------------------- deterministic stage B

_QUESTION = re.compile(r"^\s*(also\s+|again\s+)?(asked|pressed|questioned|queried)\b|\?", re.IGNORECASE)
_PROPOSAL = re.compile(
    r"\b(called for|calls for|called on|urged|proposed|proposes|announced|announces|committed to|"
    r"commits to|pledged|promised|vowed|demanded|recommended|plans? to|planned to|intends? to|"
    r"will (introduce|bring|cut|raise|reduce|increase|end|scrap|ban|fund|build|set up|publish|"
    r"review|legislate|deliver|create|abolish|extend|freeze|restore|reform|continue|meet|write|"
    r"look|ask|consider)|would (introduce|bring|cut|raise|reduce|increase|end|scrap|ban|fund|"
    r"build|remove|set up|abolish|extend|freeze|restore|reform|meet|write|look|ask)|should|must|"
    r"agreed to)\b", re.IGNORECASE)
_FIGURE = re.compile(r"\d|£|\$|€|%|\bper ?cent\b|\b(million|billion|bn|thousands?|hundreds?|"
                     r"half|a third|a quarter|doubled|tripled|halved)\b", re.IGNORECASE)
_CASE = re.compile(r"\b(my constituents?|constituents|(in|from|across) my constituency|my (town|area|community)|local (fishers|"
                   r"farmers|families|residents|people|businesses|police|hospital|school|"
                   r"council|patients))\b", re.IGNORECASE)
# Generic rhetoric: insults, slogans and jibes that carry no specific content on their own.
_RHETORIC = re.compile(
    r"\b(waffle|vibes|zombies?|clueless|shambles|hopeless|chaos|chaotic|nonsense|pathetic|"
    r"desperate|out of touch|no idea|selective facts|self-serving|spineless|weak|smears?|"
    r"playing politics|political games|sound ?bites?|slogans?|all talk|laughing ?stock|joke|"
    r"quiet part out loud|cut through|time and (time )?again|only ever|dispatch box|"
    r"(doesn|don)'?t understand|does not understand|do(es)? not get it|has no plan|have no plan|"
    r"pretend(s|ing)? (that )?(he|she|they) (actually )?understands?|clear up (some )?confusion|"
    r"self-serving|heard from some of those|"
    r"no clue|in denial|running scared|gaslight\w*|U-turns? (after|on) U-turns?)\b",
    re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9£%]+")
_STOP = set("""a an the and or but of to in on for with at by from as is was were be been being
that this these those it its his her their he she they him them i we you our your my me
said stated asked described cited argued added noted also again would will has have had
not no do does did so than then there here who whom which what when why how about into
over under more most very just only any all some such prime minister government mr speaker
honourable hon right member friend lady gentleman house said says say saying well think
just can could going want wants know really certainly yes actually sure good look forward
also today people way lot get got make made thing things time very much many other others
him her them one two first last before after again still even back come comes came where
while because being doing done see seen let tell told talk talking""".split())


@dataclass
class Decision:
    state: str                    # visible | held | filtered | merged | pending
    importance: int | None        # 0..3 (None while pending)
    reason: str                   # a label from REASONS, or "pending"
    source: str                   # rules | heuristic | basis | model | promoted
    duplicate_of: str | None = None
    detail: str = ""
    history: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"state": self.state, "importance": self.importance, "reason": self.reason,
                "source": self.source, "duplicate_of": self.duplicate_of, "detail": self.detail,
                "history": list(self.history)}


def procedural_slug(value: str | None) -> bool:
    return bool(value) and bool(PROCEDURAL_SLUGS.search(slug(value)))


def specific(text: str, numbers: list[str] | None = None) -> bool:
    """A figure, a question, a proposal/commitment or a concrete case."""
    return bool(numbers or _FIGURE.search(text) or parse_numbers(text) or _QUESTION.search(text)
                or _PROPOSAL.search(text) or _CASE.search(text))


def substantive(text: str, numbers: list[str] | None = None) -> bool:
    """`specific`, or a substance cue (a policy noun, a second reporting clause)."""
    return specific(text, numbers) or has_substance(text)


def procedural_scope(claim: Claim) -> str | None:
    """The procedural label this claim is filed under (topic, or proposed topic/subtopic), if any."""
    for value in (claim.topic_id, claim.topic, getattr(claim, "proposed_topic", None),
                  getattr(claim, "proposed_subtopic", None)):
        if isinstance(value, str) and procedural_slug(value):
            return value
    return None


_SAID_QUOTE = re.compile(r'^\s*Said:\s*"(.*)"\s*$', re.DOTALL)
_FIRST_FILLER = re.compile(r"^\s*((well|now|so|yes|and|look),?\s+)*((can|may|could) i (just )?(say|also say)"
                           r"( to (the|my) [\w' ]{0,40}?)?,?\s+(that\s+)?|i (think|believe|certainly)\s+)?",
                           re.IGNORECASE)


def spoken(argument: str) -> str:
    """The text to match: Block 2's reported argument, or the inner words of a verbatim
    fallback excerpt ('Said: "…"') without spoken filler ("Well, can I say…")."""
    arg = " ".join((argument or "").split())
    m = _SAID_QUOTE.match(arg)
    if not m:
        return arg
    inner = re.sub(r",?\s*(mr|madam) (deputy )?speaker,?", "", m.group(1), flags=re.IGNORECASE)
    return _FIRST_FILLER.sub("", inner).strip() or inner


def stage_a(claim: Claim) -> Decision | None:
    """Deterministic: filter complete procedural/ceremonial units. None = go on."""
    arg = spoken(claim.argument)
    if is_chair(claim.speaker, claim.party):
        # The chair's speech is procedural. A chair-attributed point that looks substantive
        # is most likely a member's question merged into the chair's turn by diarization
        # (e.g. t_0068): held for review, never shown as the chair's, never filtered.
        if specific(without_dates(arg), real_numbers(claim.numbers)):
            return Decision(HELD, 1, "chair", "rules",
                            detail="attributed to the chair but substantive: possible diarization merge")
        return Decision(FILTERED, 0, "chair", "rules", detail="the chair's speech is procedural")
    if _CALLED_NAME.match(arg):
        return Decision(FILTERED, 0, "procedural", "rules", detail="calling a member")
    for reason, rx in CEREMONY:
        m = rx.search(arg)
        if m:
            lead, after = _around_ceremony(arg, m)
            if real_numbers(claim.numbers) or substantive(after) or has_substance(lead):
                return None       # ceremony plus a real point: never dropped by a keyword
            return Decision(FILTERED, 0, reason, "rules", detail=f"pattern: {m.group(0)!r}")
    scope = procedural_scope(claim)
    if scope and not substantive(without_dates(arg), real_numbers(claim.numbers)):
        return Decision(FILTERED, 0, "procedural", "rules", detail=f"procedural category {scope!r}, no substance")
    return None


_DATE = re.compile(r"\b((mon|tues|wednes|thurs|fri|satur|sun)day,? )?(the )?\d{1,2}(st|nd|rd|th)?"
                   r"( of)? (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?( \d{4})?\b|"
                   r"\b(19|20)\d{2}\b|\b(mon|tues|wednes|thurs|fri|satur|sun)day\b", re.IGNORECASE)
_REPORTING_LEAD = re.compile(r"^\s*(also |again |first |then )?(said|stated|asked|added|noted|told|"
                             r"urged|invited)( (the )?(prime minister|minister|government|house|"
                             r"members?|him|her|them|colleagues))?( (to|that|whether|if))?\s*",
                             re.IGNORECASE)


def without_dates(text: str) -> str:
    """Dates are scheduling, not figures ("second reading on Friday 27 November")."""
    return _DATE.sub(" ", text)


def real_numbers(numbers: list[str] | None) -> list[str]:
    out = []
    for n in numbers or []:
        cleaned = without_dates(n)
        if re.search(r"\d", cleaned) or parse_numbers(cleaned):
            out.append(n)
    return out


def _around_ceremony(arg: str, m: re.Match) -> tuple[str, str]:
    """(words before, clause after) the ceremony. Its object ("to Sir David Evennett, a
    kind and generous friend") is not substance; a later clause may be. Before it, only a
    policy noun counts ("we should pay our condolences" is still a condolence)."""
    before, rest = arg[:m.start()], arg[m.end():]
    parts = re.split(r"[;,.]|\b(?:and|but|while|before)\b", rest, maxsplit=1)
    after = rest[len(parts[0]):] if len(parts) > 1 else ""
    lead = _REPORTING_LEAD.sub("", before)   # "Asked the Prime Minister to" is not content
    lead = re.sub(r"^.*\b(asking|ask|invite|inviting) (the prime minister|the house|members|everyone)"
                  r"( and [\w ]{0,30}?)? to\s*$", "", lead, flags=re.IGNORECASE)
    # "Can I add my condolences…?" is a courtesy form: its "?" is not a question.
    clean = lambda t: without_dates(t).replace("?", " ").strip()
    return clean(lead), clean(after)


def heuristic(claim: Claim) -> tuple[int, str]:
    """Deterministic content-type estimate (used without a model, and as the provisional
    decision until the model's verdict arrives). Conservative: substance is the default."""
    arg = spoken(claim.argument)
    text = f"{arg} {claim.quote or ''}"
    arg_no_dates = without_dates(arg)
    if real_numbers(claim.numbers) or _FIGURE.search(arg_no_dates) or parse_numbers(arg_no_dates):
        return 2, "figure"
    if _QUESTION.search(arg):
        return 2, "question"
    if _PROPOSAL.search(text):
        return 2, "proposal"
    if _CASE.search(text):
        return 2, "constituency-case"
    rhet = _RHETORIC.search(arg)
    if rhet:
        rest = _RHETORIC.sub(" ", arg)
        if not specific(rest):
            return 1, "rhetoric"
    words = arg.split(" ", 1)[1] if " " in arg and not _SAID_QUOTE.match(claim.argument) else arg
    if not content_tokens(without_dates(words)):
        return 1, "no-information"
    return 2, "policy-claim"


def content_tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower())
            if (len(w) > 2 or any(ch.isdigit() for ch in w)) and w not in _STOP}


def _figures_in(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if any(ch.isdigit() for ch in w)}


def similarity(a: str, b: str) -> float:
    ta, tb = content_tokens(a), content_tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


DUPLICATE_SIMILARITY = 0.7    # same MP, same topic, this close: a repetition
SUBJECT_SHARED_TOKENS = 2     # a held point is "on the same subject" with this many shared words
SUBJECT_SIMILARITY = 0.15


def same_subject(held: Claim, later: Claim) -> bool:
    """A later substantive point by the same MP makes a held point's subject substantive."""
    ta = {w for w in content_tokens(f"{spoken(held.argument)} {held.quote or ''}") if len(w) >= 4}
    tb = {w for w in content_tokens(f"{spoken(later.argument)} {later.quote or ''}") if len(w) >= 4}
    shared = ta & tb
    return len(shared) >= SUBJECT_SHARED_TOKENS and len(shared) / max(1, len(ta | tb)) >= SUBJECT_SIMILARITY


# Meaning parity for repetitions. Word similarity (like embedding similarity) is blind to
# negation, scope, period, direction and status, so two points are only ever merged when
# these all match. Failing closed keeps both bullets, which is the safe error.
_NEGATION = re.compile(r"\b(not|no|never|none|nobody|nothing|neither|nor|without|cannot|"
                       r"\w+n't|refused?|rejected?|denied|denies|deny)\b", re.IGNORECASE)
_QUALIFIER_WORDS = {
    "scope": {"in", "outside", "inside", "within", "across", "beyond", "except", "excluding",
              "including", "only", "all", "some", "most", "every", "each", "overall", "total",
              "whole", "entire", "nationally", "locally", "regionally"},
    "up": {"rise", "rises", "rose", "risen", "rising", "increase", "increased", "increases",
           "increasing", "grow", "grew", "grown", "growing", "higher", "more", "up", "raise",
           "raised", "raising", "boost", "boosted"},
    "down": {"fall", "falls", "fell", "fallen", "falling", "decrease", "decreased", "decreases",
             "decreasing", "cut", "cuts", "cutting", "reduce", "reduced", "reduces", "reducing",
             "lower", "less", "fewer", "down", "drop", "dropped", "drops", "dropping", "scrap",
             "scrapped", "abolish", "abolished", "end", "ended", "ending"},
    "future": {"will", "would", "shall", "could", "may", "might", "should", "must", "plan",
               "plans", "planned", "propose", "proposes", "proposed", "promise", "promised",
               "pledge", "pledged", "forecast", "forecasts", "expected", "intends", "next"},
    "done": {"already", "completed", "delivered", "achieved", "last", "previously", "since"},
}
_RAW_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")


def _qualifiers(text: str) -> dict[str, frozenset[str]]:
    words = set(_RAW_WORD.findall(text.lower()))
    out = {k: frozenset(words & v) for k, v in _QUALIFIER_WORDS.items() if k == "scope"}
    out.update({k: frozenset({k}) if words & v else frozenset()
                for k, v in _QUALIFIER_WORDS.items() if k != "scope"})
    return out


def meaning_differs(a: Claim, b: Claim) -> str | None:
    """Why two same-MP points must NOT be merged as a repetition, or None if they may be.
    Checks figures, negation, scope/period and direction/status; never a similarity score."""
    from .fidelity import _ANNUAL, _figures, _scopes   # same heuristics as the fidelity checks
    ta, tb = spoken(a.argument), spoken(b.argument)
    if sorted(a.numbers) != sorted(b.numbers) or _figures_in(ta) != _figures_in(tb) \
            or sorted(_figures(ta)) != sorted(_figures(tb)):
        return "different figures"
    if len(_NEGATION.findall(ta)) != len(_NEGATION.findall(tb)):
        return "different negation"
    if bool(_ANNUAL.search(ta)) != bool(_ANNUAL.search(tb)):
        return "different period (per year vs total)"
    if _scopes(ta) != _scopes(tb):
        return "different place or population"
    qa, qb = _qualifiers(ta), _qualifiers(tb)
    for k in qa:
        if qa[k] != qb[k]:
            return f"different qualifier ({k}: {sorted(qa[k]) or '-'} vs {sorted(qb[k]) or '-'})"
    return None


def find_duplicate(claim: Claim, earlier: list[Claim]) -> str | None:
    """An earlier visible point by the same speaker (callers pass only those) that says the
    same thing: similar words AND the same figures, negation, scope, period and direction.
    Similarity only proposes the candidate; `meaning_differs` decides."""
    best, best_sim = None, DUPLICATE_SIMILARITY
    for c in earlier:
        sim = similarity(claim.argument, c.argument)
        if sim >= best_sim and meaning_differs(claim, c) is None:
            best, best_sim = c.id, sim
    return best


def decide(importance: int, reason: str | None, source: str, duplicate_of: str | None = None,
           detail: str = "") -> Decision:
    importance = max(0, min(3, int(importance)))
    reason = (reason or "").strip().lower()
    if reason not in REASONS:
        reason = {0: "procedural", 1: "no-information"}.get(importance, "policy-claim")
    importance = min(importance, _REASON_CAP.get(reason, 3))
    if duplicate_of and importance >= 1:
        return Decision(MERGED, importance, "repetition", source, duplicate_of, detail)
    state = VISIBLE if importance >= 2 else HELD if importance == 1 else FILTERED
    return Decision(state, importance, reason, source, None, detail)


BASIS_REASON = {"question": "question", "proposal": "proposal", "figure": "figure",
                "claim": "policy-claim", "position": "policy-claim"}
