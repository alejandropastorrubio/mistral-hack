"""Modelos del bloque 2 (análisis).

- `TurnAnalysis` / `IdeaChunk` / `ContextNote`: lo que devuelve el LLM de Mistral
  (structured output). Sin valores por defecto: el esquema estricto los exige todos.
- `Claim`: el evento que publicamos y que consume Bernardo (bloque 3) y el bloque 4.
  Es el contrato `claim` del README más el campo `context`.
- `ClaimRetract`: retira un claim que un turno re-analizado ya no produce.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Stance = Literal["attack", "defence", "proposal", "statement"]

# D8 · qué merece contrastarse. number = cifra; causal = "X causó Y"; prediction = qué pasará;
# promise = compromiso propio; comparison = "más/menos que", rankings; record = hechos pasados
# verificables (votos, lo que alguien dijo o hizo, fechas); other = opinión, retórica, preguntas.
ClaimType = Literal["number", "causal", "prediction", "promise", "comparison", "record", "other"]

ContextKind = Literal[
    "law",          # ley o Act en vigor
    "bill",         # proyecto de ley en tramitación
    "decree",       # statutory instrument, orden, reglamento
    "report",       # informe, review, comisión
    "policy",       # política o medida
    "programme",    # programa o servicio público
    "institution",  # organismo (OBR, ONS, NATO...)
    "person",       # persona citada por su cargo o de forma ambigua
    "event",        # hecho pasado al que se alude
    "concept",      # concepto técnico o económico
    "acronym",      # siglas
    "jargon",       # jerga parlamentaria o expresión ambigua
]


class ContextNote(BaseModel):
    term: str = Field(description="Words exactly as they appear in the intervention")
    kind: ContextKind
    explanation: str = Field(description="1-2 neutral sentences: what it is and why it matters here")
    confidence: Literal["high", "medium", "low"]


class IdeaChunk(BaseModel):
    argument: str
    quote: str
    topic: str
    topic_id: str
    stance: Stance
    numbers: list[str]
    checkable: bool
    claim_type: ClaimType
    checkworthiness: float = Field(description="0-1: how much a fact-checker should prioritise this claim")
    context: list[ContextNote]


class TurnAnalysis(BaseModel):
    responds_to_previous: bool
    claims: list[IdeaChunk]


class Claim(BaseModel):
    """Evento `claim` (sección 3 del README) + `context`."""

    type: Literal["claim"] = "claim"
    id: str
    turn_id: str
    session: str
    speaker: str
    member_id: int | None
    party: str | None
    topic: str
    topic_id: str
    argument: str
    quote: str
    stance: Stance
    numbers: list[str]
    checkable: bool
    responds_to_turn: str | None
    t_audio: float
    context: list[ContextNote]
    claim_type: ClaimType = "other"      # D8 (default so older claims in the hub still validate)
    priority: float = 0.0                # D8: 0-1, for ranking the fact-check queue


class ClaimRetract(BaseModel):
    """Evento `claim.retract`: retira un claim publicado antes.

    Sale cuando un turno re-analizado (p. ej. un pass:2 corregido) ya no produce ese id,
    porque ahora tiene menos ideas o ya no tiene contenido. El bloque 3 quita el claim
    de su tarjeta y borra lo que quede vacío.
    """

    type: Literal["claim.retract"] = "claim.retract"
    id: str
    session: str
    turn_id: str


Event = Claim | ClaimRetract  # lo que publica el bloque 2


# ---------------------------------------------------------------------------------------------
# D1 · Did they answer? CLARITY taxonomy (Thomas et al., EMNLP Findings 2024; SemEval-2026 Task 6).
# The nine evasion labels are spelled exactly as in the QEvasion dataset card; each belongs to one
# of the three clarity levels (checked against the dataset's train split):
#   Clear Reply      <- Explicit
#   Ambivalent       <- Implicit, Dodging, General, Deflection, Partial/half-answer
#   Clear Non-Reply  <- Declining to answer, Claims ignorance, Clarification
EvasionType = Literal["Explicit", "Implicit", "Dodging", "General", "Deflection", "Partial/half-answer",
                      "Declining to answer", "Claims ignorance", "Clarification"]
AnswerQuality = Literal["clear_reply", "ambivalent", "clear_non_reply"]


class QAFinding(BaseModel):
    """What the LLM returns for one earlier question that THIS turn responds to."""

    question_turn_id: str = Field(description="id of the earlier turn that asked the question")
    asked: str = Field(description="The operative request in that question, max 20 words")
    question_quote: str = Field(description="Verbatim span of the question turn that asks it (5-40 words)")
    given: str = Field(description="What this turn actually provides on that request, max 20 words")
    answer_quote: str = Field(description="Verbatim span of THIS turn that best shows how it responds (5-40 words)")
    evasion_type: EvasionType
    evasion_explanation: str = Field(description="One neutral sentence explaining the label")


class QAAnalysis(BaseModel):
    pairs: list[QAFinding]


class QA(BaseModel):
    """Event `qa`: one question -> answer pair. id = qa_<question turn>_<answer turn> (re-analysis replaces)."""

    type: Literal["qa"] = "qa"
    id: str
    session: str
    question_turn_id: str
    answer_turn_id: str            # first turn of the answerer's run (an answer may span several turns)
    answer_turn_ids: list[str]     # every turn of that run that was read
    asker: str
    asker_member_id: int | None
    answerer: str
    answerer_member_id: int | None
    asked: str
    given: str
    question_quote: str            # literal span of the question turn ("" if it could not be verified)
    answer_quote: str              # literal span of the answer ("" if it could not be verified)
    answer_quality: AnswerQuality
    evasion_type: EvasionType
    evasion_explanation: str
    t: float                       # when the answer quote was said (s from second 0)
    t_question: float


class QARetract(BaseModel):
    type: Literal["qa.retract"] = "qa.retract"
    id: str
    session: str
    answer_turn_id: str


# ---------------------------------------------------------------------------------------------
# D5 · Commitments
CommitmentKind = Literal["write", "publish", "meet", "legislate", "fund", "review", "other"]
Firmness = Literal["firm", "soft"]


class CommitmentFinding(BaseModel):
    quote: str = Field(description="Verbatim span of the turn containing the commitment (5-40 words)")
    summary: str = Field(description="What was committed, by whom, max 20 words, neutral")
    kind: CommitmentKind
    due: str | None = Field(description="The deadline or timing exactly as stated ('next month', 'by 2030'), or null")
    firmness: Firmness


class CommitmentAnalysis(BaseModel):
    commitments: list[CommitmentFinding]


class Commitment(BaseModel):
    """Event `commitment`. id = cm_<turn>_<n> (re-analysing the turn replaces them)."""

    type: Literal["commitment"] = "commitment"
    id: str
    session: str
    turn_id: str
    speaker: str
    member_id: int | None
    party: str | None
    quote: str
    summary: str
    kind: CommitmentKind
    due: str | None
    firmness: Firmness
    t: float


class CommitmentRetract(BaseModel):
    type: Literal["commitment.retract"] = "commitment.retract"
    id: str
    session: str
    turn_id: str


# ---------------------------------------------------------------------------------------------
# D4 · Interruptions and procedure; D7 · chapters (both built without an LLM, except summaries)
InterjectionKind = Literal["chair_order", "heckle", "intervention", "point_of_order"]


class Interjection(BaseModel):
    type: Literal["interjection"] = "interjection"
    id: str                        # ij_<turn>
    session: str
    turn_id: str | None            # the turn that is the interjection (None if only in the floor log)
    by: str
    target: str | None             # who it was aimed at, if known
    holder: str | None             # who had the floor when it happened
    t: float
    kind: InterjectionKind
    quote: str
    source: Literal["transcript", "floor_log"]


class KeyMoment(BaseModel):
    t: float
    label: str


class ChapterSummary(BaseModel):
    title: str = Field(description="Short neutral title of this part of the sitting, max 8 words")
    summary: str = Field(description="What happened in this part, 1-2 neutral sentences, max 45 words")


class Chapter(BaseModel):
    type: Literal["chapter"] = "chapter"
    id: str                        # ch_<t_start in ms>: re-emitted with the same id as it grows
    session: str
    title: str
    source: Literal["agenda", "topic"]
    t_start: float
    t_end: float | None            # None while it is the current chapter
    lead_speakers: list[str]
    summary: str
    key_moments: list[KeyMoment]
    turn_ids: list[str]
