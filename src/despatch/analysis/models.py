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
    context: list[ContextNote]


class TurnAnalysis(BaseModel):
    responds_to_previous: bool
    claims: list[IdeaChunk]


class ProjectedIdeaChunk(IdeaChunk):
    argument_en: str = Field(description="Concise neutral English reporting sentence matching argument")
    topic_en: str = Field(description="Short plain English topic label matching topic_id")


class ProjectedTurnAnalysis(BaseModel):
    responds_to_previous: bool
    claims: list[ProjectedIdeaChunk]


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
    argument_en: str | None = None
    topic_en: str | None = None

    def model_dump(self, **kwargs):
        data = super().model_dump(**kwargs)
        if data.get("argument_en") is None:
            data.pop("argument_en", None)
        if data.get("topic_en") is None:
            data.pop("topic_en", None)
        return data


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
