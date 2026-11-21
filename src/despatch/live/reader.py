"""Per-turn reading of the debate, for someone who walks in halfway through.

One Mistral call per closed turn (in parallel with block 2), with structured output:
- headline: what this speaker just did, in one neutral line;
- kind and, for answers, whether the question was addressed;
- the speaker's position on the question before the House, read only from what they said;
- `now`: a rolling two-sentence summary of where the debate stands.
"""

from __future__ import annotations

import os
import re
from typing import Literal

from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

MODEL = os.getenv("DESPATCH_INSIGHT_MODEL", "mistral-medium-latest")


class TurnReading(BaseModel):
    headline: str = Field(description="One neutral line, max 18 words, present tense, starting with the "
                                      "speaker's surname: what they did in this turn. No adjectives that judge.")
    kind: Literal["question", "answer", "speech", "intervention", "point_of_order", "chair", "procedure"]
    responds_to: str | None = Field(None, description="id of the earlier turn this one replies to, if any")
    answer: Literal["direct", "partial", "not_addressed", "not_applicable"] = Field(
        description="Only for answers to a question in an earlier turn: did it address the question asked?")
    answer_note: str = Field("", description="If answer is partial or not_addressed: what was asked and not "
                                             "answered, max 15 words. Empty otherwise.")
    position: Literal["for", "against", "undecided", "not_stated"] = Field(
        description="The speaker's position on the question before the House, ONLY if this turn or their "
                    "earlier turns state it or make it unambiguous. Otherwise not_stated.")
    position_quote: str = Field("", description="Short verbatim words from this turn that show the position. "
                                                "Empty if not_stated.")
    now: str = Field(description="Where the debate stands now, for someone who just walked in. Rewrite it from "
                                 "scratch every time (do not append to the previous one): at most 2 sentences and "
                                 "35 words, plain English, neutral, names people, most recent development first.")


SYSTEM = """You help political staff follow a live parliamentary debate. You read one turn at a time,
transcribed live (expect small transcription errors). Be strictly neutral: report what people said,
never whether they are right. Never invent facts, names, numbers or intentions. Use the briefing only
for background (who holds which post); do not assume anyone's position from their party.
Write in English. Output JSON only."""


def build_prompt(briefing: str, question: str | None, previous: list[dict], turn: dict,
                 summary: str, positions: dict[str, str]) -> str:
    lines = [f"BRIEFING\n{briefing}"]
    if question:
        lines.append(f"QUESTION BEFORE THE HOUSE\n{question}")
    if positions:
        lines.append("POSITIONS READ SO FAR\n" + "\n".join(f"- {k}: {v}" for k, v in positions.items()))
    lines.append(f"SUMMARY SO FAR\n{summary or '(the debate has just started)'}")
    if previous:
        lines.append("EARLIER TURNS (oldest first)\n" + "\n".join(
            f"[{p['id']}] {p['speaker']}{' (' + p['role'] + ')' if p.get('role') else ''}: {p['text'][-700:]}"
            for p in previous))
    who = turn["speaker"] + (f" ({turn['role']})" if turn.get("role") else "") + (f", {turn['party']}" if turn.get("party") else "")
    lines.append(f"THIS TURN [{turn['id']}] {who}\n{turn['text']}")
    return "\n\n".join(lines)


def tidy(text: str, sentences: int = 2, chars: int = 260) -> str:
    """Keep the summary short even if the model runs on: first sentences, no repeats."""
    parts, seen = [], set()
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        norm = sentence.lower().strip()
        if norm and norm not in seen:
            seen.add(norm)
            parts.append(sentence.strip())
        if len(parts) == sentences:
            break
    out = " ".join(parts)
    return out if len(out) <= chars else out[:chars].rsplit(" ", 1)[0] + "…"


class Reader:
    def __init__(self, briefing: str, question: str | None):
        self.briefing = briefing
        self.question = question
        self.summary = ""
        self.positions: dict[str, str] = {}
        self.events: list[str] = []      # official facts (division results) the summary must reflect
        self._client = None

    def client(self):
        if self._client is None:
            from mistralai.client import Mistral
            self._client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=60_000)
        return self._client

    async def read(self, turn: dict, previous: list[dict]) -> TurnReading:
        prompt = build_prompt(self.briefing, self.question, previous[-4:], turn, self.summary, self.positions)
        if self.events:
            prompt = "OFFICIAL RESULTS SO FAR (Commons Votes)\n" + "\n".join(self.events) + "\n\n" + prompt
        res = await self.client().chat.complete_async(
            model=MODEL, temperature=0.2, max_tokens=800,
            messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            response_format=response_format_from_pydantic_model(TurnReading))
        reading = TurnReading.model_validate_json(res.choices[0].message.content)
        reading.now = tidy(reading.now)
        if reading.now:
            self.summary = reading.now
        if reading.position in ("for", "against", "undecided"):
            self.positions[turn["speaker"]] = reading.position
        return reading
