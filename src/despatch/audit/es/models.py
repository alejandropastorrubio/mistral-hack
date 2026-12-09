"""Pydantic schemas for Stages 3–7 of the Spain law review (§3.4–§3.8).

``Quote`` and ``Finding`` follow §3.4 field for field and are the public card data. Everything a stage adds
around a finding (the package it was read from, the sceptic's trap answers, the Stage 5 receipts, the
Stage 6 argument) lives in ``FindingRecord``, which is what ``finding.finding_json`` stores.

The model-facing schemas (``ReaderOutput``, ``SkepticOutput``, ``AdversaryOutput``, ``RepairOutput``) are
deliberately narrower than ``Finding``: a model never writes a URL's metadata, a deep link, a block ID or a
finding ID. Those are filled in deterministically from the context package (§3.2, R6: never synthesise).
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

LANES = ("statute", "detector", "bill")
Lane = Literal["statute", "detector", "bill"]
Severity = Literal["S1", "S2", "S3"]
Confidence = Literal["alta", "media", "baja"]
Lang = Literal["es", "ca", "eu", "gl", "va"]
CATEGORIES = (
    "remision_erronea", "remite_a_derogada", "remite_a_nada", "errata_redaccion",
    "guia_contradice_ley", "versiones_discrepan", "mandato_incumplido",
    "tc_sin_reflejo_consolidado", "estado_inconsistente", "pesetas_u_organo_extinto",
    "instruccion_enmienda_erronea",
)
Category = Literal[
    "remision_erronea", "remite_a_derogada", "remite_a_nada", "errata_redaccion",
    "guia_contradice_ley", "versiones_discrepan", "mandato_incumplido",
    "tc_sin_reflejo_consolidado", "estado_inconsistente", "pesetas_u_organo_extinto",
    "instruccion_enmienda_erronea"]
TRAP_IDS = tuple(f"T{n:02d}" for n in range(1, 21))
TrapId = Literal[
    "T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10",
    "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20"]
SEVERITY_RANK = {"S1": 1, "S2": 2, "S3": 3}
TITLE_MAX = 110
EXPLANATION_MAX = 600

# Stage 3 may refine a GUIA flag into one of these sub-codes (§3.3, "Semantic guidance checks are Stage 3").
DETECTOR_SUBCODES = {
    "GUIA-NUM": ("GUIA-STALE", "GUIA-CONTRADICTS"),
    "GUIA-REF": ("GUIA-STALE", "GUIA-CONTRADICTS"),
    "GUIA-PAIR": ("GUIA-STALE", "GUIA-CONTRADICTS"),
}


class Quote(BaseModel):
    """§3.4. Length and ``[...]`` are enforced by the Stage 5 guard, not here: a bad quote is dropped, not fatal."""
    url: str
    deep_link: str
    identificador: str | None = None
    id_bloque: str | None = None
    seq: int | None = None
    fecha_vigencia: str | None = None
    fecha_publicacion: str | None = None
    lang: Lang = "es"
    text: str


class Finding(BaseModel):
    """§3.4, the public card."""
    finding_id: str
    lane: Lane
    detector: str
    category: Category
    severity: Severity
    title_es: str = Field(max_length=TITLE_MAX)
    explanation_es: str = Field(max_length=EXPLANATION_MAX)
    quotes: list[Quote] = Field(min_length=1, max_length=3)
    traps_checked: list[str] = Field(default_factory=list)
    is_defect: bool
    confidence: Confidence


class TrapAnswer(BaseModel):
    """§3.5. ``source`` says who answered: the sceptic model or a deterministic rule over the package."""
    trap_id: TrapId
    applies: bool
    evidence_quote: str = ""
    effect: Literal["discard", "cap_S2", "cap_S3"] | None = None
    source: Literal["model", "rule"] = "model"
    backed: bool | None = None   # set by Stage 4: the evidence quote was found verbatim in the package


# ---------------------------------------------------------------- model-facing schemas


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ReaderQuote(_Strict):
    url: str
    text: str


class ReaderOutput(_Strict):
    """Stage 3 reader reply. The caller fills finding_id, lane, deep links and version metadata."""
    detector: str
    category: Category
    severity: Severity
    title_es: str = Field(max_length=TITLE_MAX)
    explanation_es: str = Field(max_length=EXPLANATION_MAX)
    quotes: list[ReaderQuote] = Field(default_factory=list, max_length=3)
    is_defect: bool
    confidence: Confidence


class SkepticTrap(_Strict):
    trap_id: TrapId
    applies: bool
    evidence_quote: str = ""
    effect: Literal["discard", "cap_S2", "cap_S3"] | None = None


class SkepticOutput(_Strict):
    """Stage 4 sceptic reply: one answer per relevant trap, plus an overall verdict on the finding."""
    answers: list[SkepticTrap]
    verdict: Literal["stands", "refuted"]
    no_defect_quote: str = ""
    note: str = ""


class AdversaryOutput(_Strict):
    """Stage 6: the best case that the text is correct, then whether that case fails, backed by a quote."""
    best_argument: str
    argument_fails: bool
    rebuttal_url: str = ""
    rebuttal_quote: str = ""


class RepairOutput(_Strict):
    url: str
    text: str


# ---------------------------------------------------------------- Stage 5 receipts


SourceKind = Literal["boe_block", "external_doc", "boe_registry"]
DeepLinkRule = Literal["fecha_publicacion", "fecha_vigencia", "external", "registry", "none"]

# Registry evidence (GRAPH-DEROG / GRAPH-STATE / GRAPH-RDL a-b, see packages.py). The quote's ``url`` is an internal
# locator: the official open-data record plus, for /analisis, a fragment naming one reference entry
# (``anterior|posterior:BOE-…:codigo:n``) or the whole list (``anteriores|posteriores``); /metadatos has none. The
# public ``deep_link`` is the fragment-free record URL (``record_url``), never an act.php page or an HTML anchor.
REGISTRY_URL_RE = re.compile(
    r"^https://www\.boe\.es/datosabiertos/api/legislacion-consolidada/id/(?P<id>BOE-[A-Z]-\d{4}-\d{1,6})/"
    r"(?P<endpoint>metadatos|analisis)"
    r"(?:#(?P<fragment>(?:anterior|posterior):[A-Za-z0-9-]+:\d{3}:\d+|anteriores|posteriores))?$")


def registry_url_parts(url: str) -> dict | None:
    """``{identificador, endpoint, fragment, record_url}`` for a registry evidence URL, else None. ``record_url`` is
    the URL without the fragment: what Stage 5 fetched (``QuoteReceipt.fetched_url``)."""
    m = REGISTRY_URL_RE.match(url or "")
    if not m or (m.group("endpoint") == "metadatos" and m.group("fragment")):
        return None
    return {"identificador": m.group("id"), "endpoint": m.group("endpoint"), "fragment": m.group("fragment"),
            "record_url": url.split("#", 1)[0]}


def is_registry_url(url: str) -> bool:
    return registry_url_parts(url) is not None


class QuoteReceipt(BaseModel):
    """Proof that one published quote was checked live (§3.6). Binds the exact quote text to the fetched bytes.

    ``source_kind="boe_registry"``: the quote is ``campo: valor`` lines of an official BOE registry record
    (/metadatos or one /analisis reference entry), NOT the wording of a norm. ``fetched_url`` is the record
    (``registry_url_parts(url)["record_url"]``), ``source_sha256`` the sha256 of its live bytes, ``deep_link`` is that
    same fragment-free record URL, ``deep_link_rule="registry"`` and ``deep_link_ok=True`` mean it was re-fetched and
    every claim the detector relied on still held; ``deep_link_sha256`` is the sha256 of the live rendered text the
    quote was matched in, and ``registry`` records the provenance (endpoint, norm, entry and direction, claims)."""
    url: str
    quote_sha256: str                       # sha256 of the quote text exactly as published
    identificador: str | None = None
    id_bloque: str | None = None
    seq: int | None = None
    fecha_vigencia: str | None = None
    fecha_publicacion: str | None = None
    as_of: str | None = None                # YYYYMMDD the quote was required to be in force on
    source_kind: SourceKind = "boe_block"
    source_sha256: str = ""                 # sha256 of the fetched block XML / external page / registry record
    fetched_url: str = ""
    fetched_at: str = ""                    # ISO-8601 UTC
    defective: bool = False                 # quote comes from the text the finding says is defective
    deep_link: str = ""
    deep_link_rule: DeepLinkRule = "none"
    deep_link_ok: bool | None = None
    deep_link_sha256: str = ""              # sha256 of the anchor div text (registry: rendered record) quoted from
    registry: dict | None = None            # boe_registry only: {endpoint, identificador, record_url, entry, section,
                                            #   claims, stored_sha256}


class Verification(BaseModel):
    verified_at: str                        # ISO-8601, Europe/Madrid
    verified_date: str                      # YYYYMMDD (Europe/Madrid) Stage 5 ran. In-force identity is checked on
                                            # the audit date D (each receipt's ``as_of``); a version in force since D
                                            # is a ``corrections`` entry of kind ``superseded_since_audit``
    verified_version: dict | None = None    # {"fecha_vigencia", "seq"} of the defective BOE quote (the D version)
    receipts: list[QuoteReceipt]
    receipt_digest: str
    corrections: list[dict] = Field(default_factory=list)
    repaired: bool = False
    live_texts: dict[str, str] = Field(default_factory=dict)   # url -> live plain text (Stage 6 argues against it)
    # Every registry record the package relied on, re-fetched live (quoted or not): {url, endpoint, identificador,
    # fetched_url, fetched_at, source_sha256, claims}. Not part of receipt_digest (it is not a published quote).
    registry_checks: list[dict] = Field(default_factory=list)


def quote_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _receipt_material(r: QuoteReceipt) -> dict:
    # ``registry`` joined the receipt later: leaving it out when unset keeps every earlier digest valid.
    return r.model_dump(exclude={"registry"} if r.registry is None else None)


def receipt_digest(finding_id: str, quotes: list[Quote], receipts: list[QuoteReceipt]) -> str:
    """One digest over the published quotes and their receipts. The review CSV carries it (§3.8), so a lawyer's
    decision applies only to the exact quotes that Stage 5 verified."""
    material = {
        "finding_id": finding_id,
        "quotes": [{"url": q.url, "text": q.text, "id_bloque": q.id_bloque, "seq": q.seq} for q in quotes],
        "receipts": sorted((_receipt_material(r) for r in receipts), key=lambda r: (r["url"], r["quote_sha256"])),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


class FindingRecord(BaseModel):
    """Everything ``finding.finding_json`` stores. ``finding`` is the public card; the rest is provenance."""
    run_id: str
    item_id: str                            # the flag_id: the item identity in stage_event from stage 2 to 7
    item_key: str                           # sha256 of detector + spans: what keeps finding_id stable
    attempt: int
    audit_date: str                         # YYYYMMDD, D for in-force lookups (R7)
    package_sha256: str
    source_meta: dict[str, dict] = Field(default_factory=dict)   # url -> quote metadata + as_of + defective
    finding: Finding
    sceptic: list[TrapAnswer] = Field(default_factory=list)
    verification: Verification | None = None
    adversary: dict | None = None
    other_occurrences: list[str] = Field(default_factory=list)   # item_ids collapsed into this one (Stage 6)
    duplicate_of: str | None = None
    pending_bill: dict | None = None
    possibly_fixed: list[dict] = Field(default_factory=list)


# ---------------------------------------------------------------- finding IDs

_FAMILY_RE = re.compile(r"^([A-Z]+)-")


def detector_family(detector: str) -> str:
    match = _FAMILY_RE.match(detector or "")
    if not match:
        raise ValueError(f"detector code without a family prefix: {detector!r}")
    return match.group(1)


def item_key(detector: str, spans: list | None, fallback: str) -> str:
    """Stable identity of a flag across runs: detector plus its canonical source spans (§3.4)."""
    canon = json.dumps({"detector": detector, "spans": spans if spans else fallback}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


__all__ = [
    "CATEGORIES", "DETECTOR_SUBCODES", "EXPLANATION_MAX", "LANES", "REGISTRY_URL_RE", "SEVERITY_RANK", "TITLE_MAX",
    "TRAP_IDS",
    "AdversaryOutput", "DeepLinkRule", "Finding", "FindingRecord", "Quote", "QuoteReceipt", "ReaderOutput",
    "ReaderQuote", "RepairOutput", "SkepticOutput", "SkepticTrap", "SourceKind", "TrapAnswer", "Verification",
    "detector_family", "is_registry_url", "item_key", "quote_sha256", "receipt_digest", "registry_url_parts",
]
