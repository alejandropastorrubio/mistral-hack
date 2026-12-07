"""The plain-English layer: what a staffer needs to follow the debate at a glance.

Three structured Mistral calls, all fed only with what was said so far:
- `read(turn)`   one per finished speech: headline, kind, whether a question was answered,
                 the speaker's position on the question before the House, and "right now";
- `points(turn, claims)`  block 2's arguments rewritten as short plain points (same ids, so
                 fact-checks still attach to them);
- `brief(topic, claims)`  a topic card: what the issue is, what is being argued, who says what.
"""

from __future__ import annotations

import os
from typing import Literal

from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

from despatch.analysis.prompt import language_name, normalize_lang
from despatch.text import is_cjk, sentences as split_sentences, truncate

from .turns import is_unknown_speaker_key

MODEL = os.getenv("DESPATCH_READER_MODEL", "mistral-medium-latest")
NATIVE_MODEL = "mistral-medium-2604"

STYLE = """Write for a busy political adviser following the debate live: plain English, short words,
active voice, no jargon unless it is the name of the thing. Be strictly neutral: say what people said,
never whether they are right. Never invent facts, names, numbers or motives. The transcript is live
speech recognition and may contain small errors. Output JSON only."""

_READER_STYLE_BY_LANG: dict[str, str] = {
    "es": """Write for a busy political adviser following the debate live: write ALL free-text fields in
plain, natural Spanish, using short words, active voice, and no jargon unless it is the name of the thing.
Be strictly neutral: report what people said (e.g. "Dijo…", "Señaló…", "Preguntó…"), never state claims as
fact and never judge whether they are right. Keep every number, unit, and name exactly. Never invent facts,
names, numbers or motives. Keep verbatim quotes (`position_quote`, `quotes[].quote`) in their original Spanish
wording without translating or rewriting them. Keep all enum/status fields (`kind`, `answer`, `position`,
`stance`, `verdict`) in their exact English schema codes. The transcript is live speech recognition and may
contain small errors. Output JSON only.""",
    "ru": """Write for a busy political adviser following the debate live: write ALL free-text fields in
plain, natural Russian, using concise wording, active voice, and no jargon unless it is the name of the thing.
Be strictly neutral: report what people said (e.g. «Заявил…», «Отметил…», «Спросил…»), never state claims as
fact and never judge whether they are right. Preserve every number, unit (тыс., млн, млрд, трлн, %, space-grouped
thousands, decimal commas), contrastive negation («не X, а Y», «не только X, но и Y»), and legal cap/prohibition
(«не более», «не может превышать», «не допускается») exactly. Never invent facts, names, numbers or motives.
Keep verbatim quotes (`position_quote`, `quotes[].quote`) in their original Russian wording without translating
or rewriting them. Keep all enum/status fields (`kind`, `answer`, `position`, `stance`, `verdict`) in their
exact English schema codes. The transcript is live speech recognition and may contain small errors. Output JSON only.""",
    "zh": """Write for a busy political adviser following the debate live: write ALL free-text fields in
plain, natural Simplified Chinese (简体中文), using concise wording, active voice, and no jargon unless it is
the name of the thing. Be strictly neutral: report what people said (e.g. “表示……”, “指出……”, “询问……” ), never
state claims as fact and never judge whether they are right. Preserve every number, unit (万, 亿, 万亿, %),
contrastive negation (“不是X，而是Y”, “并非X，而是Y”), and legal cap/prohibition (“不得超过”, “不得突破”,
“不得低于”, “绝不能”) exactly. Never invent facts, names, numbers or motives. Keep verbatim quotes
(`position_quote`, `quotes[].quote`) in their original wording and script without translating or rewriting them.
Keep all enum/status fields (`kind`, `answer`, `position`, `stance`, `verdict`) in their exact English schema
codes. The transcript is live speech recognition and may contain small errors. Output JSON only.""",
}


def model_for_reader(lang: str | None = "en") -> str:
    code = normalize_lang(lang)
    if code in ("ru", "zh"):
        return (
            os.getenv(f"DESPATCH_READER_MODEL_{code.upper()}")
            or os.getenv("DESPATCH_READER_MODEL")
            or os.getenv("DESPATCH_NATIVE_MODEL")
            or NATIVE_MODEL
        )
    return os.getenv("DESPATCH_READER_MODEL") or MODEL


def style_for_language(lang: str | None = "en") -> str:
    code = normalize_lang(lang)
    if code == "en":
        return STYLE
    if code in _READER_STYLE_BY_LANG:
        return _READER_STYLE_BY_LANG[code]
    name = language_name(lang)
    return (
        f"Write for a busy political adviser following the debate live: write ALL free-text fields in "
        f"plain, natural {name}, short words, active voice, no jargon unless it is the name of the thing. "
        f"Be strictly neutral: say what people said, never whether they are right. Never invent facts, "
        f"names, numbers or motives. Keep verbatim quotes in their original script and keep enum/status "
        f"fields in their exact English schema codes. The transcript is live speech recognition and may "
        f"contain small errors. Output JSON only."
    )


def _localize_schema(node, lang_name: str):
    if isinstance(node, dict):
        return {k: _localize_schema(v, lang_name) for k, v in node.items()}
    if isinstance(node, list):
        return [_localize_schema(v, lang_name) for v in node]
    if isinstance(node, str) and "plain English" in node:
        return node.replace("plain English", f"plain {lang_name}")
    return node


def _response_format(schema: type[BaseModel], lang: str) -> dict:
    rf = response_format_from_pydantic_model(schema)
    if normalize_lang(lang) == "en":
        return rf
    return _localize_schema(rf, language_name(lang))


class TurnReading(BaseModel):
    headline: str = Field(description="What this speaker just did, max 14 words, present tense, starts with "
                                      "their surname. E.g. 'Cash asks Cameron to admit the deal returns no "
                                      "sovereignty'. No judging adjectives.")
    kind: Literal["question", "answer", "speech", "intervention", "point_of_order", "chair", "procedure"]
    responds_to: str | None = Field(None, description="id of the earlier turn this one replies to, if any")
    answer: Literal["direct", "partial", "not_addressed", "not_applicable"] = Field(
        description="Only when this turn answers a question asked in an earlier turn: did it address it?")
    answer_note: str = Field("", description="If partial or not_addressed: what was asked and not answered, "
                                             "max 14 words. Empty otherwise.")
    position: Literal["for", "against", "lean_for", "lean_against", "undecided", "unclear"] = Field(
        description="This speaker's position on the question before the House, judged from EVERYTHING they "
                    "have said so far (this turn and their earlier turns): for/against when they say it or it "
                    "is unambiguous; lean_for/lean_against when their arguments clearly point one way without "
                    "saying it (e.g. warning of the risks of leaving = lean towards remaining). Questions count too: a "
                    "pointed question that challenges the case for one side (e.g. 'what powers does this deal really "
                    "return?') leans to the other side; a neutral request for information does not. undecided if they "
                    "say they have not decided; unclear only if nothing they said points either way. Use the "
                    "party only as a last resort, never alone. For the chair always unclear.")
    position_reason: str = Field("", description="Why, in max 12 words, based on what they said. Empty if unclear.")
    position_quote: str = Field("", description="Short verbatim words they said that show the position.")
    now: str = Field(description="Where the debate stands now, for someone who just walked in. Rewrite from "
                                 "scratch (do not append): at most 2 sentences and 35 words, most recent first.")


class Point(BaseModel):
    id: str
    point: str = Field(description="The argument as a short plain sentence, max 16 words, as the speaker "
                                   "puts it (no 'Stated that', 'Said', 'Asked whether'). Keep every number "
                                   "and name exactly. Questions end with '?'.")
    kind: Literal["fact", "promise", "question", "criticism", "position", "procedure"] = Field(
        description="fact = a checkable claim about the world; promise = a commitment; question = asks "
                    "something; criticism = attacks someone; position = an opinion or stance; procedure = "
                    "parliamentary business")


class Points(BaseModel):
    points: list[Point]


class Side(BaseModel):
    speaker: str
    stance: Literal["for", "against", "neutral", "asking"]
    says: str = Field(description="What this person argues on this topic, max 18 words, plain English")


class TopicBrief(BaseModel):
    title: str = Field(description="Short plain name of the issue, max 5 words")
    what_it_is: str = Field(description="What the issue is, for someone new to it, max 25 words. Neutral, "
                                        "background only; if unsure, describe it generally.")
    the_argument: str = Field(description="The disagreement as a plain question or sentence, max 18 words")
    sides: list[Side] = Field(description="Exactly one entry per person who spoke on it (never repeat a "
                                          "name), summarising all their points, most important first")
    where_it_stands: str = Field(description="Where this issue stands in the debate now, max 20 words")


class Moment(BaseModel):
    time: str = Field(description="HH:MM as given in the input")
    speaker: str
    what: str = Field(description="What happened, max 16 words")


class SideCase(BaseModel):
    side: str = Field(description="The side or speaker group, e.g. 'Remain' or 'Government'")
    case: str = Field(description="Their case in plain English, max 30 words")
    strongest: str = Field(description="Their strongest point today, max 18 words")
    weakest: str = Field(description="Where they were weakest or challenged, max 18 words")


class Unanswered(BaseModel):
    asked_by: str
    asked_to: str
    question: str = Field(description="The question that was not (fully) answered, max 18 words")


class Flagged(BaseModel):
    speaker: str
    claim: str
    verdict: Literal["contradicted", "misleading", "context"]
    why: str = Field(description="Max 18 words, from the fact-check conclusion")


class Commitment(BaseModel):
    speaker: str
    commitment: str = Field(description="A promise or commitment made, max 18 words")


class Quote(BaseModel):
    speaker: str
    quote: str = Field(description="Verbatim from the transcript, max 25 words")


class Briefing(BaseModel):
    headline: str = Field(description="The sitting in one line, max 16 words")
    summary: str = Field(description="What happened and why it matters, 3 short sentences, plain English")
    key_moments: list[Moment] = Field(description="The 4-6 moments that mattered, in order")
    sides: list[SideCase] = Field(description="Each side's case (2-3 entries)")
    unanswered: list[Unanswered] = Field(description="Questions that were dodged or only partly answered")
    flagged: list[Flagged] = Field(description="Claims the fact-check found false, misleading or lacking context")
    commitments: list[Commitment] = Field(description="Promises or commitments made")
    quotes: list[Quote] = Field(description="2-3 lines a press office would use, verbatim")
    watch_next: list[str] = Field(description="2-4 things the team should follow up, each max 14 words")


def tidy(text: str, sentences: int = 2, chars: int = 260) -> str:
    """Keep the summary short even if the model runs on: first sentences, no repeats."""
    parts, seen = [], set()
    for sentence in split_sentences(text):
        norm = sentence.lower().strip()
        if norm and norm not in seen:
            seen.add(norm)
            parts.append(sentence.strip())
        if len(parts) == sentences:
            break
    sep = "" if parts and all(is_cjk(p) for p in parts) else " "
    out = sep.join(parts)
    return truncate(out, max_chars=chars)


class Reader:
    def __init__(self, briefing: str, question: str | None,
                 stance_labels: tuple[str, str] = ("For", "Against"),
                 lang: str = "en", model: str | None = None):
        self.briefing = briefing
        self.question = question
        self.labels = stance_labels
        self.lang = normalize_lang(lang)
        self._raw_lang = lang
        self.model = model or model_for_reader(self.lang)
        self.style = style_for_language(lang)
        self.summary = ""
        self.positions: dict[str, str] = {}
        self.events: list[str] = []      # official results the summary must reflect
        self._client = None

    def client(self):
        if self._client is None:
            from mistralai.client import Mistral
            self._client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=60_000)
        return self._client

    def _lang_note(self) -> str:
        if self.lang == "en":
            return ""
        return (f"Write all free-text fields in {language_name(self._raw_lang)}. "
                f"Keep verbatim quotes in their original script and keep enum fields in their exact schema values.")

    async def _ask(self, prompt: str, schema: type[BaseModel], max_tokens: int = 900):
        res = await self.client().chat.complete_async(
            model=self.model, temperature=0.2, max_tokens=max_tokens,
            messages=[{"role": "system", "content": self.style}, {"role": "user", "content": prompt}],
            response_format=_response_format(schema, self._raw_lang))
        return schema.model_validate_json(res.choices[0].message.content)

    def _context(self) -> list[str]:
        lines = [f"BRIEFING\n{self.briefing}"]
        if self.question:
            lines.append(f"QUESTION BEFORE THE HOUSE\n{self.question}  (for = {self.labels[0]}, against = {self.labels[1]})")
        if self.events:
            lines.append("OFFICIAL RESULTS SO FAR\n" + "\n".join(self.events))
        return lines

    async def read(self, turn: dict, previous: list[dict], own_turns: list[dict] | None = None) -> TurnReading:
        lines = self._context()
        if self.positions:
            lines.append("POSITIONS READ SO FAR\n" + "\n".join(f"- {k}: {v}" for k, v in self.positions.items()))
        lines.append(f"SUMMARY SO FAR\n{self.summary or '(the debate has just started)'}")
        if previous:
            lines.append("EARLIER TURNS (oldest first)\n" + "\n".join(
                f"[{p['id']}] {who(p)}: {p['text'][-700:]}" for p in previous[-4:]))
        own = [p for p in (own_turns or []) if p["id"] not in {q["id"] for q in previous[-4:]}][-3:]
        if own:
            lines.append(f"WHAT {turn['speaker'].upper()} SAID EARLIER\n" + "\n".join(p["text"][-600:] for p in own))
        lines.append(f"THIS TURN [{turn['id']}] {who(turn)}\n{turn['text']}")
        if note := self._lang_note():
            lines.append(note)
        reading = await self._ask("\n\n".join(lines), TurnReading)
        reading.now = tidy(reading.now)
        if reading.now:
            self.summary = reading.now
        if reading.position != "unclear" and not is_unknown_speaker_key(turn.get("speaker_key")):
            self.positions[turn["speaker"]] = reading.position
        return reading

    async def points(self, turn: dict, claims: list[dict]) -> dict[str, dict]:
        if not claims:
            return {}
        listing = "\n".join(f"[{c['id']}] {c['argument']}  (their words: \"{c.get('quote', '')[:240]}\")" for c in claims)
        prompt = (f"Speaker: {who(turn)}\n\nRewrite each argument below as a short plain point. Keep the same "
                  f"ids, one point per id, same order.\n\n{listing}")
        if note := self._lang_note():
            prompt = f"{prompt}\n\n{note}"
        out = await self._ask(prompt, Points, max_tokens=1200)
        known = {c["id"] for c in claims}
        return {p.id: {"point": p.point.strip(), "kind": p.kind} for p in out.points if p.id in known}

    async def brief(self, topic_label: str, claims: list[dict]) -> TopicBrief:
        listing = "\n".join(f"- {c['speaker']}{' (' + c['party'] + ')' if c.get('party') else ''}: "
                            f"{c.get('point') or c['argument']}" for c in claims[-30:])
        parts = self._context() + [f"TOPIC: {topic_label}\n\nWHAT WAS SAID ON IT SO FAR (oldest first)\n{listing}",
                                   "Write the topic card. 'for'/'against' refer to the question before "
                                   "the House when it applies; otherwise use neutral or asking."]
        if note := self._lang_note():
            parts.append(note)
        prompt = "\n\n".join(parts)
        brief = await self._ask(prompt, TopicBrief, max_tokens=1200)
        merged: dict[str, Side] = {}      # one line per person, keeping the clearest stance
        for side in brief.sides:
            k = side.speaker.strip().lower()
            if k not in merged or (merged[k].stance in ("neutral", "asking") and side.stance in ("for", "against")):
                merged[k] = side
        brief.sides = list(merged.values())
        return brief


async def write_briefing(reader: "Reader", material: str) -> Briefing:
    parts = reader._context() + [
        "Write the end-of-sitting briefing for a political team that could not watch it. Use only the "
        "material below. Never invent quotes: quotes must be copied from the speeches.",
        material]
    if note := reader._lang_note():
        parts.append(note)
    prompt = "\n\n".join(parts)
    return await reader._ask(prompt, Briefing, max_tokens=3000)


def who(turn: dict) -> str:
    out = turn["speaker"]
    if turn.get("role"):
        out += f" ({turn['role']})"
    if turn.get("party") and turn.get("party") != "Speaker":
        out += f", {turn['party']}"
    return out
