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


class ProposedChoice(BaseModel):
    question: str
    first: str = Field(description="Short label for answering yes to the question")
    second: str = Field(description="Short label for answering no")


class DebateChoice(ProposedChoice):
    quote: str


class DecisionEvidence(BaseModel):
    status: Literal["pending_decision", "settled_or_hypothetical", "insufficient"]
    sentence: int = Field(description="Number of the sentence establishing the pending choice. Use zero if absent.")


def opening_passage(turn: dict, previous: list[dict]) -> tuple[str, float]:
    # A live transcription boundary can land halfway through the sentence announcing the decision.
    if previous:
        prior = previous[-1]
        if (prior["speaker"] == turn["speaker"] and
                0 <= turn["t_start"] - prior["t_end"] <= 5):
            return prior["text"] + " " + turn["text"], prior["t_start"]
    return turn["text"], turn["t_start"]


def contains_quote(text: str, quote: str) -> bool:
    def words(value):
        return " ".join(re.findall(r"[^\W_]+", value.casefold()))
    phrase = words(quote)
    return bool(phrase) and f" {phrase} " in f" {words(text)} "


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
        self.discovering = False
        self.choice: DebateChoice | None = None
        self.summary = ""
        self.positions: dict[str, str] = {}
        self.events: list[str] = []      # official facts (division results) the summary must reflect
        self._client = None

    def client(self):
        if self._client is None:
            from mistralai.client import Mistral
            self._client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=60_000)
        return self._client

    async def discover(self, agenda: str, passage: str) -> DebateChoice | None:
        response = await self.client().chat.complete_async(
            model=MODEL, temperature=0, max_tokens=400,
            messages=[{"role": "system", "content": (
                "Identify the central public policy choice explicitly put before decision-makers or voters. "
                "Use only the supplied agenda item and the words already spoken. A general subject, "
                "report of an agreement or discussion of a detail is insufficient. When the choice is "
                "clear, write a neutral yes/no question about the underlying policy, with concise "
                "substantive outcome labels that name the two alternatives, avoiding Yes/No. For a choice about keeping or ending an arrangement, ask about keeping it. "
                "When a vote has been announced, identify the decision voters will make. The announcement "
                "alone does not put holding the vote up for decision. Wait if its subject or alternatives "
                "are still missing. If insufficient, "
                "return empty strings for all fields.")},
                {"role": "user", "content": f"Agenda item: {agenda}\nThis passage: {passage}"}],
            response_format=response_format_from_pydantic_model(ProposedChoice))
        choice = ProposedChoice.model_validate_json(response.choices[0].message.content)
        if (choice.question.strip() and choice.first.strip() and choice.second.strip()
                and choice.first.casefold() != choice.second.casefold()):
            sentences = re.split(r"(?<=[.!?])\s+", passage.strip())
            numbered = "\n".join(f"{i}. {line}" for i, line in enumerate(sentences, 1))
            # The topic and a matching quote can both be real even when the proposed decision is invented.
            review = await self.client().chat.complete_async(
                model=MODEL, temperature=0, max_tokens=240,
                messages=[{"role": "system", "content": (
                    "Read this as of the time of the speech. What policy outcome do the voters or legislators "
                    "still have to decide? A scheduled referendum is direct evidence that its outcome is "
                    "pending. The procedure can be settled while the policy choice remains open. "
                    "Return pending_decision if the proposed question captures that substantive choice, "
                    "settled_or_hypothetical if it concerns an agreement already reached or hypothetical "
                    "events, and insufficient if the actual choice cannot yet be identified. Select the "
                    "number of the sentence announcing the choice. Use the rest of the passage for context.")},
                    {"role": "user", "content": f"Proposed question: {choice.question}\nPassage: {numbered}"}],
                response_format=response_format_from_pydantic_model(DecisionEvidence))
            evidence = DecisionEvidence.model_validate_json(review.choices[0].message.content)
            if evidence.status == "pending_decision" and 1 <= evidence.sentence <= len(sentences):
                return DebateChoice(**choice.model_dump(), quote=sentences[evidence.sentence - 1])
        return None

    async def read(self, turn: dict, previous: list[dict]) -> TurnReading:
        prompt = build_prompt(self.briefing, self.question, previous[-4:], turn, self.summary, self.positions)
        if self.discovering:
            prompt += ("\nClassify only the position endorsed in THIS turn on the central question. "
                       "Classify stance independently of whether the turn is a question. A rhetorical question "
                       "can advocate an outcome. A request for information, criticism of a detail, or reporting "
                       "another person's view does not by itself endorse either outcome. Require a continuous "
                       "verbatim quote for a position. Use not_stated when the question is pending.")
            if self.choice:
                prompt += f"\nfor = {self.choice.first}; against = {self.choice.second}"
        if self.events:
            prompt = "OFFICIAL RESULTS SO FAR (Commons Votes)\n" + "\n".join(self.events) + "\n\n" + prompt
        res = await self.client().chat.complete_async(
            model=MODEL, temperature=0.2, max_tokens=800,
            messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            response_format=response_format_from_pydantic_model(TurnReading))
        reading = TurnReading.model_validate_json(res.choices[0].message.content)
        if self.discovering and (not self.choice or not contains_quote(turn["text"], reading.position_quote)):
            reading.position = "not_stated"
            reading.position_quote = ""
        reading.now = tidy(reading.now)
        if reading.now:
            self.summary = reading.now
        if reading.position in ("for", "against", "undecided"):
            self.positions[turn["speaker"]] = reading.position
        return reading
