"""International and foreign-affairs fact-check pack.

For sittings that are not tied to one national parliament: foreign-ministry briefings, summits, UN or EU
debates. Searches in English across intergovernmental bodies, foreign governments' official portals and
independent wires or public broadcasters, steering the search by the claim's topic.
"""

from __future__ import annotations

import json

from ..messages import check_message
from . import (
    DIPLOMATIC_SOURCES_EN,
    FOREIGN_OFFICIAL_PUBLISHERS,
    FOREIGN_OFFICIAL_SOURCE_TYPES,
    GENERAL_SOURCES_EN,
    HEALTH_SOURCES_EN,
    INDEPENDENT_PUBLISHERS,
    INTERNATIONAL_PUBLISHERS,
    INTERNATIONAL_SOURCE_TYPES,
    LEGAL_SOURCES_EN,
    Pack,
    SourceType,
    claim_category,
)
from .uk import EDITOR_RULES as UK_EDITOR_RULES

PUBLISHERS: dict[str, str] = INTERNATIONAL_PUBLISHERS | FOREIGN_OFFICIAL_PUBLISHERS | INDEPENDENT_PUBLISHERS

TRUSTED_DOMAINS: tuple[str, ...] = tuple(PUBLISHERS.keys())

SOURCE_TYPES: dict[str, SourceType] = INTERNATIONAL_SOURCE_TYPES | FOREIGN_OFFICIAL_SOURCE_TYPES

EDITOR_RULES = (
    UK_EDITOR_RULES.replace("UK parliamentary", "international affairs") +
    "Prefer international bodies (UN, EU, NATO, OSCE, UNESCO, ICJ, IMF, World Bank) and independent wires or "
    "public broadcasters for corroboration. A government's or foreign ministry's own statement proves only that "
    "it was made, not that it is true; distinguish official positions, allegations and findings by courts or "
    "international bodies. Check named countries, dates, vote counts and figures exactly. "
    "Never translate verbatim quotes: copy each quote verbatim in the source's original language. "
    "Write summary and conclusion in the language requested by the output format, using neutral journalistic "
    "style with explicit attribution (e.g. 'According to the UN…', 'The Swiss Federal Council states…'): "
    "never state claims as fact. "
    "Keep status as one of the exact English status codes (supported, contradicted, misleading, context, unverified). "
)

_GUIDANCE = {
    "economic": (
        "international and independent primary data",
        "IMF (imf.org), World Bank (worldbank.org, api.worldbank.org), OECD (oecd.org), BIS (bis.org), "
        "WTO (wto.org), official finance and statistics portals of the countries involved, and Reuters, "
        "Bloomberg, Financial Times and BBC",
    ),
    "diplomatic": ("international, official and independent sources", DIPLOMATIC_SOURCES_EN),
    "health": ("international, official and independent sources", HEALTH_SOURCES_EN),
    "legal": (
        "official legal and parliamentary sources",
        LEGAL_SOURCES_EN.format(portals="icj-cij.org, icc-cpi.int, parlament.ch, congress.gov"),
    ),
    "general": ("international, official and independent sources", GENERAL_SOURCES_EN),
}


def search_prompt(claim: dict, cutoff: str | None = None) -> str:
    sources, priority = _GUIDANCE[claim_category(claim)]
    date_clause = f" published on or before {cutoff}" if cutoff else ""
    payload = {k: claim.get(k) for k in ("argument", "argument_en", "quote", "numbers", "topic") if claim.get(k)}
    return (
        "Search in English for primary " + sources + date_clause + " relevant to this international affairs "
        "claim. Prioritise " + priority + ". Find evidence for and against; preserve dates, definitions, "
        "official positions and exact figures. Use web search. Claim: " + json.dumps(payload, ensure_ascii=False)
    )


INTL = Pack(
    code="intl",
    language="en",
    trusted_domains=TRUSTED_DOMAINS,
    publishers=PUBLISHERS,
    source_types=SOURCE_TYPES,
    editor_rules=EDITOR_RULES,
    search_prompt_builder=search_prompt,
    default_cutoff=None,
    require_dated_search_results=False,
    prefer_international=True,
    cap_uncorroborated_state=False,
    snippet_fallback=True,
    no_evidence_summary=check_message("no_evidence_intl", "en"),
)
