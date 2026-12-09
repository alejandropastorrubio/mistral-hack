"""Canonical typed wire contracts for Arco/Despatch hub events.

Single executable source of truth for the shared event envelope (`turn`, `claim`,
`claim.retract`, `check`, `translation`, `graph.patch`).
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

from despatch.analysis.models import ContextKind, ContextNote, Stance

DECISIVE_CHECK_STATUSES = frozenset({"supported", "contradicted", "misleading"})
CheckStatus = Literal["checking", "supported", "contradicted", "misleading", "context", "unverified"]
LiveNodeKind = Literal["topic", "subtopic", "mp"]
LiveEdgeKind = Literal["subtopic_of", "spoke_on"]
SummaryStatus = Literal["pending", "partial", "ready"]
SummarySource = Literal["model", "fallback"]


def has_valid_source_url(source: Any) -> bool:
    """Return True if a check source has an http(s) URL with a non-empty hostname."""
    if isinstance(source, CheckSource):
        url = source.url
    elif isinstance(source, dict):
        url = source.get("url")
    else:
        return False
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


class TurnEvent(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    type: Literal["turn"] = "turn"
    id: str = Field(min_length=1)
    session: str = Field(min_length=1)
    speaker: str | None = None
    party: str | None = None
    member_id: int | None = None
    name_source: str | None = None
    t_start: float
    t_end: float
    text: str
    pass_: int = Field(default=1, alias="pass", ge=1)

    @model_validator(mode="after")
    def _check_times(self) -> "TurnEvent":
        if self.t_end < self.t_start:
            raise ValueError(f"t_end ({self.t_end}) must be >= t_start ({self.t_start})")
        return self


class ClaimEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["claim"] = "claim"
    id: str = Field(min_length=1)
    turn_id: str | None = None
    session: str = Field(min_length=1)
    speaker: str | None = None
    member_id: int | None = None
    party: str | None = None
    topic: str = Field(min_length=1)
    topic_id: str = Field(min_length=1)
    argument: str = Field(min_length=1)
    quote: str = ""
    stance: Stance | None = None
    numbers: list[str] = Field(default_factory=list)
    checkable: bool = False
    responds_to_turn: str | None = None
    t_audio: float
    context: list[ContextNote] = Field(default_factory=list)


class ClaimRetractEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["claim.retract"] = "claim.retract"
    id: str = Field(min_length=1)
    session: str = Field(min_length=1)
    turn_id: str | None = None


class CheckSource(BaseModel):
    model_config = ConfigDict(extra="allow")

    label: str = Field(min_length=1)
    url: str = Field(min_length=1)
    quote: str | None = None
    publisher: str | None = None
    date: str | None = None
    # Legal provenance, copied from the evidence item (never from model output); all optional and additive.
    provision: str | None = None       # "s. 86(1)(e)", "Clause 44(6)(b)", "Sch. 3 para. 2", "reg. 5", "art. 18.2.a)"
    as_of: str | None = None           # ISO date the provision text is valid for
    legal_kind: Literal["statute", "bill", "amendment", "statute_es"] | None = None  # "statute" covers Acts and SIs
    legal_status: Literal["in_force", "prospective", "repealed", "vacatio", "tabled", "printed"] | None = None


class CheckEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["check"] = "check"
    id: str | None = None
    claim_id: str = Field(min_length=1)
    session: str = Field(min_length=1)
    status: CheckStatus
    summary: str = ""
    conclusion: str = ""
    sources: list[CheckSource] = Field(default_factory=list)
    final: bool | None = None
    t_audio: float | None = None
    # fingerprint(claim)[:16] of the claim this check answers: lets restore/replay skip claims already checked.
    claim_fp: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    # Sceptical second reader (PR 4): set only on a verdict a legal re-read produced; never part of `source_hash`.
    review: Literal["second_read", "second_read_timeout"] | None = None
    review_checks: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def _decisive_verdict_requires_source_url(self) -> "CheckEvent":
        if self.status in DECISIVE_CHECK_STATUSES:
            if not any(has_valid_source_url(src) for src in self.sources):
                raise ValueError(
                    f"check with decisive status '{self.status}' requires at least one source with an http(s) URL"
                )
        return self


class TranslationEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["translation"] = "translation"
    session: str = Field(min_length=1)
    target_type: str = Field(min_length=1)
    id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    source_hash: str = Field(min_length=1)
    lang: str = Field(min_length=1)
    fields: dict[str, Any] = Field(default_factory=dict)
    model: str | None = None
    status: Literal["failed"] | None = None

    @model_validator(mode="after")
    def _successful_translation_requires_fields(self) -> "TranslationEvent":
        if self.status is None and "fields" not in self.model_fields_set:
            raise ValueError("a successful translation requires fields")
        return self


class GraphBullet(BaseModel):
    text: str = Field(min_length=1)
    source_claim_ids: list[str] = Field(min_length=1)


class GraphNode(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1)
    kind: LiveNodeKind
    label: str = Field(min_length=1)
    depth: Literal[0, 1, 2]
    topic_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def _live_neutrality_invariants(self) -> "GraphNode":
        extra = self.model_extra or {}
        if "check_status" in extra or "stance" in extra:
            raise ValueError("live graph nodes must not carry check_status or stance")
        if self.kind == "topic" and self.depth != 0:
            raise ValueError("topic nodes must have depth=0")
        if self.kind == "subtopic" and self.depth != 1:
            raise ValueError("subtopic nodes must have depth=1")
        if self.kind == "mp":
            if self.depth != 2:
                raise ValueError("mp nodes must have depth=2")
            bullets = extra.get("bullets")
            if bullets is not None:
                if not isinstance(bullets, list) or not (1 <= len(bullets) <= 4):
                    raise ValueError("mp nodes must carry 1 to 4 bullets")
                for bullet in bullets:
                    GraphBullet.model_validate(bullet)
        return self


class GraphEdge(BaseModel):
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    kind: LiveEdgeKind


class GraphPatchEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["graph.patch"] = "graph.patch"
    session: str = Field(min_length=1)
    mode: Literal["live"] = "live"
    t_audio: float
    add_nodes: list[GraphNode] = Field(default_factory=list)
    add_edges: list[GraphEdge] = Field(default_factory=list)
    update_nodes: list[GraphNode] = Field(default_factory=list)
    remove_nodes: list[str] = Field(default_factory=list)


EVENT_MODELS: dict[str, type[BaseModel]] = {
    "turn": TurnEvent,
    "claim": ClaimEvent,
    "claim.retract": ClaimRetractEvent,
    "check": CheckEvent,
    "translation": TranslationEvent,
    "graph.patch": GraphPatchEvent,
}


def validate_event(raw: dict[str, Any]) -> BaseModel | None:
    """Validate a core wire event dict against its Pydantic model (None for auxiliary event types)."""
    model = EVENT_MODELS.get(raw.get("type", ""))
    return model.model_validate(raw) if model is not None else None


__all__ = [
    "CheckEvent",
    "CheckSource",
    "CheckStatus",
    "ClaimEvent",
    "ClaimRetractEvent",
    "ContextKind",
    "ContextNote",
    "DECISIVE_CHECK_STATUSES",
    "EVENT_MODELS",
    "GraphBullet",
    "GraphEdge",
    "GraphNode",
    "GraphPatchEvent",
    "LiveEdgeKind",
    "LiveNodeKind",
    "Stance",
    "SummarySource",
    "SummaryStatus",
    "TranslationEvent",
    "TurnEvent",
    "has_valid_source_url",
    "validate_event",
]
