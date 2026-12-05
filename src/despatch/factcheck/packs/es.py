"""Spanish electoral fact-check pack. The sitting date limits the evidence."""

from __future__ import annotations

import json

from . import Pack, SourceType, publication_date
from .uk import EDITOR_RULES as UK_EDITOR_RULES

DEFAULT_CUTOFF = "2026-11-19"

PUBLISHERS: dict[str, str] = {
    "boe.es": "Boletín Oficial del Estado",
    "ine.es": "Instituto Nacional de Estadística",
    "cis.es": "Centro de Investigaciones Sociológicas",
    "congreso.es": "Congreso de los Diputados",
    "senado.es": "Senado",
    "airef.es": "AIReF",
    "bde.es": "Banco de España",
    "poderjudicial.es": "Consejo General del Poder Judicial",
    "gob.es": "Gobierno de España",
    "lamoncloa.gob.es": "La Moncloa",
    "gencat.cat": "Generalitat de Catalunya",
    "barcelona.cat": "Ajuntament de Barcelona",
    "europa.eu": "European Union",
}

TRUSTED_DOMAINS: tuple[str, ...] = tuple(PUBLISHERS.keys())

SOURCE_TYPES: dict[str, SourceType] = {
    "boe.es": "official",
    "ine.es": "official",
    "cis.es": "official",
    "congreso.es": "official",
    "senado.es": "official",
    "airef.es": "independent",
    "bde.es": "official",
    "poderjudicial.es": "official",
    "gob.es": "official",
    "lamoncloa.gob.es": "official",
    "gencat.cat": "official",
    "barcelona.cat": "official",
    "europa.eu": "international",
}

# Dated primary documents, never precomputed verdicts. Web search covers other claims.
DOCUMENTS = (
    (("presupuesto", "budget"), "2026-11-09", "Fiscalización de la Cuenta General del Estado",
     "https://www.boe.es/diario_boe/txt.php?id=BOE-A-2026-23477"),
    (("vivienda", "housing", "alquiler"), "2023-05-25", "Ley 12/2023 por el derecho a la vivienda",
     "https://www.boe.es/diario_boe/txt.php?id=BOE-A-2023-12203"),
    (("precio", "price", "compraventa"), "2026-09-07", "Índice de Precios de Vivienda, segundo trimestre de 2026",
     "https://www.ine.es/dyngs/Prensa/IPV2T26.htm"),
)

EDITOR_RULES = (
    UK_EDITOR_RULES.replace("UK parliamentary", "Spanish electoral") +
    "Prefer the original Spanish quote to its paraphrase. If speech recognition is ambiguous, "
    "return unverified. Distinguish statistics from perceptions and allegations from judicial findings. "
    "Check the named place, unit and comparison period. "
    "Cite original source quotes verbatim in their original language (never translate quotes). "
    "Write summary and conclusion in Spanish, using neutral journalistic style with explicit attribution "
    "(e.g. 'Según el INE…', 'El BOE establece…', 'El orador afirmó…'): never state claims as fact. "
    "Keep status as one of the exact English status codes (supported, contradicted, misleading, context, unverified). "
)


def documents(claim: dict, cutoff: str) -> list[dict]:
    text = f"{claim.get('quote', '')} {claim.get('argument', '')}".casefold()
    return [
        {"label": label, "url": url, "date": published}
        for terms, published, label, url in DOCUMENTS
        if published <= cutoff and any(term in text for term in terms)
    ]


def search_prompt(claim: dict, cutoff: str | None = None) -> str:
    effective_cutoff = cutoff or DEFAULT_CUTOFF
    return (
        "Busca en español registros o publicaciones oficiales fechados hasta " + effective_cutoff +
        " sobre esta afirmación electoral. Busca evidencia que la confirme o la contradiga, "
        "según la cita y el período indicado. Prioriza " + ", ".join(PUBLISHERS) +
        ". Usa la búsqueda web. Afirmación y cita: " + json.dumps(
            {k: claim.get(k) for k in ("argument", "quote", "numbers", "topic")}, ensure_ascii=False)
    )


ES = Pack(
    code="es",
    language="es",
    trusted_domains=TRUSTED_DOMAINS,
    publishers=PUBLISHERS,
    source_types=SOURCE_TYPES,
    editor_rules=EDITOR_RULES,
    search_prompt_builder=search_prompt,
    default_cutoff=DEFAULT_CUTOFF,
    require_dated_search_results=True,
    prefer_international=False,
    cap_uncorroborated_state=False,
    snippet_fallback=False,
    no_evidence_summary="No dated Spanish or EU primary source could be retrieved for this claim.",
    documents_fn=documents,
    date_extractor=publication_date,
)
