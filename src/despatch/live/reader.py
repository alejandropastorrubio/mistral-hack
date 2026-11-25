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
import re
from typing import Literal

from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

MODEL = os.getenv("DESPATCH_READER_MODEL", "mistral-medium-latest")

STYLE = """Write for a busy political adviser following the debate live: plain English, short words,
active voice, no jargon unless it is the name of the thing. Be strictly neutral: say what people said,
never whether they are right. Never invent facts, names, numbers or motives. The transcript is live
speech recognition and may contain small errors. Output JSON only."""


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
    verdict: str
    why: str = Field(description="Max 18 words, from the fact-check conclusion")


class Commitment(BaseModel):
    speaker: str
    commitment: str = Field(description="A promise or commitment made, max 18 words")


class Quote(BaseModel):
    speaker: str
    quote: str = Field(description="Verbatim from the transcript, max 25 words")


class ClipPick(BaseModel):
    turn_id: str = Field(description="The id of the speech, copied from the material ('#id' after the time)")
    speaker: str
    why: str = Field(description="What the clip shows, max 14 words")


class Briefing(BaseModel):
    """The shareable briefing (H1). Older briefings, stored before what_it_means, do_first and clips
    existed, are plain dicts without them: every reader of a briefing treats those three as optional."""
    headline: str = Field(description="The sitting in one line, max 16 words")
    summary: str = Field(description="What happened and why it matters, 3 short sentences, plain English")
    what_it_means: str = Field(description="What it means for a political team following this issue: the "
                                           "consequences and what changed, 2 short sentences, neutral")
    do_first: list[str] = Field(description="2-4 concrete first actions for the team, most urgent first, "
                                            "each starting with a verb, max 16 words")
    key_moments: list[Moment] = Field(description="The 4-6 moments that mattered, in order")
    sides: list[SideCase] = Field(description="Each side's case (2-3 entries)")
    unanswered: list[Unanswered] = Field(description="Questions that were dodged or only partly answered")
    flagged: list[Flagged] = Field(description="Claims the fact-check found false, misleading or lacking context")
    commitments: list[Commitment] = Field(description="Promises or commitments made")
    quotes: list[Quote] = Field(description="2-3 lines a press office would use, verbatim")
    watch_next: list[str] = Field(description="2-4 things the team should follow up, each max 14 words")
    clips: list[ClipPick] = Field(description="The 3-5 speeches most worth sharing as video clips, in order")


def tidy(text: str, sentences: int = 2, chars: int = 260) -> str:
    """Keep the summary short even if the model runs on: first sentences, no repeats."""
    parts, seen = [], set()
    for sentence in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        norm = sentence.lower().strip()
        if norm and norm not in seen:
            seen.add(norm)
            parts.append(sentence.strip())
        if len(parts) == sentences:
            break
    out = " ".join(parts)
    return out if len(out) <= chars else out[:chars].rsplit(" ", 1)[0] + "…"


def style_for(lang: str = "English", house: str = "") -> str:
    """STYLE in the sitting's language, with the forum's procedure (analysis.house.HouseContext.prompt_block())."""
    out = STYLE if lang == "English" else STYLE.replace("plain English", f"plain {lang}") + (
        f"\nWrite every field in {lang}; quotes stay verbatim.")
    return out + (f"\nFORUM AND PROCEDURE: {house}" if house else "")


class Reader:
    def __init__(self, briefing: str, question: str | None, stance_labels: tuple[str, str] = ("For", "Against"),
                 lang: str = "English", house: str = ""):
        """lang / house: the sitting's language and forum (analysis.house.house_context_for(cfg).language /
        .prompt_block()). The defaults keep the original English, Commons-agnostic behaviour."""
        self.style = style_for(lang, house)
        self.briefing = briefing
        self.question = question
        self.labels = stance_labels
        self.summary = ""
        self.positions: dict[str, str] = {}
        self.events: list[str] = []      # official results the summary must reflect
        self._client = None

    def client(self):
        if self._client is None:
            from mistralai.client import Mistral
            self._client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=60_000)
        return self._client

    async def _ask(self, prompt: str, schema: type[BaseModel], max_tokens: int = 900):
        res = await self.client().chat.complete_async(
            model=MODEL, temperature=0.2, max_tokens=max_tokens,
            messages=[{"role": "system", "content": self.style}, {"role": "user", "content": prompt}],
            response_format=response_format_from_pydantic_model(schema))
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
        reading = await self._ask("\n\n".join(lines), TurnReading)
        reading.now = tidy(reading.now)
        if reading.now:
            self.summary = reading.now
        if reading.position != "unclear":
            self.positions[turn["speaker"]] = reading.position
        return reading

    async def points(self, turn: dict, claims: list[dict]) -> dict[str, dict]:
        if not claims:
            return {}
        listing = "\n".join(f"[{c['id']}] {c['argument']}  (their words: \"{c.get('quote', '')[:240]}\")" for c in claims)
        prompt = (f"Speaker: {who(turn)}\n\nRewrite each argument below as a short plain point. Keep the same "
                  f"ids, one point per id, same order.\n\n{listing}")
        out = await self._ask(prompt, Points, max_tokens=1200)
        known = {c["id"] for c in claims}
        return {p.id: {"point": p.point.strip(), "kind": p.kind} for p in out.points if p.id in known}

    async def brief(self, topic_label: str, claims: list[dict]) -> TopicBrief:
        listing = "\n".join(f"- {c['speaker']}{' (' + c['party'] + ')' if c.get('party') else ''}: "
                            f"{c.get('point') or c['argument']}" for c in claims[-30:])
        prompt = "\n\n".join(self._context() + [f"TOPIC: {topic_label}\n\nWHAT WAS SAID ON IT SO FAR (oldest first)\n{listing}",
                                                "Write the topic card. 'for'/'against' refer to the question before "
                                                "the House when it applies; otherwise use neutral or asking."])
        brief = await self._ask(prompt, TopicBrief, max_tokens=1200)
        merged: dict[str, Side] = {}      # one line per person, keeping the clearest stance
        for side in brief.sides:
            k = side.speaker.strip().lower()
            if k not in merged or (merged[k].stance in ("neutral", "asking") and side.stance in ("for", "against")):
                merged[k] = side
        brief.sides = list(merged.values())
        return brief


async def write_briefing(reader: "Reader", material: str) -> Briefing:
    prompt = "\n\n".join(reader._context() + [
        "Write the end-of-sitting briefing for a political team that could not watch it. Use only the "
        "material below. Never invent quotes: quotes must be copied from the speeches. Clips must use "
        "the '#id' of a speech in the material.",
        material])
    return await reader._ask(prompt, Briefing, max_tokens=3600)


def who(turn: dict) -> str:
    out = turn["speaker"]
    if turn.get("role"):
        out += f" ({turn['role']})"
    if turn.get("party") and turn.get("party") != "Speaker":
        out += f", {turn['party']}"
    return out
