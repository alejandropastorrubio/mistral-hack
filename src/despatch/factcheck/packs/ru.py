"""Russian political debate fact-check pack.

Prefers international and independent primary data (IMF, World Bank, UN, OECD, BIS, WHO),
tags Russian state sources with source_type="state", runs dual-language search (Russian + English),
and caps lone uncorroborated state figures at "context" ("Needs context").
"""

from __future__ import annotations

import json

from . import (
    INDEPENDENT_PUBLISHERS,
    INTERNATIONAL_PUBLISHERS,
    INTERNATIONAL_SOURCE_TYPES,
    Pack,
    SourceType,
)
from .uk import EDITOR_RULES as UK_EDITOR_RULES

REGIONAL_INTL_PUBLISHERS: dict[str, str] = {
    "ebrd.com": "European Bank for Reconstruction and Development",
}

STATE_PUBLISHERS: dict[str, str] = {
    "rosstat.gov.ru": "Rosstat",
    "minfin.gov.ru": "Ministry of Finance of Russia",
    "duma.gov.ru": "State Duma",
    "council.gov.ru": "Federation Council",
    "nalog.gov.ru": "Federal Tax Service of Russia",
    "rostrud.gov.ru": "Rostrud",
    "pravo.gov.ru": "Official Legal Portal of Russia",
    "economy.gov.ru": "Ministry of Economic Development of Russia",
    "gov.ru": "Russian Government",
    "government.ru": "Government of Russia",
    "kremlin.ru": "Kremlin",
    "cbr.ru": "Bank of Russia",
    "gosuslugi.ru": "Gosuslugi",
    "tass.ru": "TASS",
    "tass.com": "TASS",
    "ria.ru": "RIA Novosti",
    "rg.ru": "Rossiyskaya Gazeta",
    "rt.com": "RT",
}

PUBLISHERS: dict[str, str] = (
    INTERNATIONAL_PUBLISHERS
    | REGIONAL_INTL_PUBLISHERS
    | INDEPENDENT_PUBLISHERS
    | STATE_PUBLISHERS
)

TRUSTED_DOMAINS: tuple[str, ...] = tuple(PUBLISHERS.keys())

SOURCE_TYPES: dict[str, SourceType] = (
    INTERNATIONAL_SOURCE_TYPES
    | {domain: "international" for domain in REGIONAL_INTL_PUBLISHERS}
    | {domain: "state" for domain in STATE_PUBLISHERS}
)

EDITOR_RULES = (
    UK_EDITOR_RULES.replace("UK parliamentary", "Russian political") +
    "Prefer international and independent primary data (IMF, World Bank, UN, OECD, BIS, WHO, EBRD) "
    "over Russian state sources. Sources marked source_type='state' (.gov.ru, kremlin.ru, cbr.ru, TASS, "
    "RIA Novosti, etc.) are state-controlled; a lone uncorroborated state figure must be rated at most "
    "context ('Needs context'), never supported, contradicted or misleading without independent or "
    "international corroboration. Never translate verbatim quotes: copy each quote verbatim in the source's "
    "original language. Check exact units, dates, Russian number groupings (млн, млрд, decimal commas), "
    "and distinguish official forecasts or targets from realised figures. "
    "Write summary and conclusion in Russian, using neutral journalistic style with explicit attribution "
    "(e.g. 'По данным МВФ…', 'Согласно документу…', 'Росстат сообщает…'): never state claims or "
    "uncorroborated state figures as fact, and preserve contrastive negations (не… а) and legal caps. "
    "Keep status as one of the exact English status codes (supported, contradicted, misleading, context, unverified). "
)


def _claim_payload(claim: dict) -> str:
    return json.dumps(
        {k: claim.get(k) for k in ("argument", "quote", "numbers", "topic")},
        ensure_ascii=False,
    )


def search_prompt(claim: dict, cutoff: str | None = None) -> str:
    date_clause = f" опубликованные до {cutoff}" if cutoff else ""
    return (
        "Найди на русском языке первичные международные и официальные источники" + date_clause +
        " для проверки этого политического утверждения. Ищи данные за и против; сохраняй точные даты, "
        "определения, прогнозы и цифры. Приоритет: МВФ (imf.org), Всемирный банк (worldbank.org), "
        "ООН (news.un.org/ru, un.org), ОЭСР (oecd.org), БМР (bis.org), ВОЗ (who.int), "
        "а также первичные данные Банка России (cbr.ru), Минфина (minfin.gov.ru) и Росстата (rosstat.gov.ru). "
        "Используй веб-поиск. Утверждение и цитата: " + _claim_payload(claim)
    )


def english_search_prompt(claim: dict, cutoff: str | None = None) -> str:
    date_clause = f" published on or before {cutoff}" if cutoff else ""
    return (
        "Search in English for international and independent primary data" + date_clause +
        " relevant to this Russian political claim. Prioritise IMF (imf.org), World Bank "
        "(worldbank.org, api.worldbank.org), UN (un.org), OECD (oecd.org), BIS (bis.org), "
        "WHO (who.int), WTO (wto.org), EBRD (ebrd.com), Reuters and BBC. Find evidence for and "
        "against; preserve dates, definitions, forecasts and exact figures. Use web search. "
        "Claim: " + _claim_payload(claim)
    )


RU = Pack(
    code="ru",
    language="ru",
    trusted_domains=TRUSTED_DOMAINS,
    publishers=PUBLISHERS,
    source_types=SOURCE_TYPES,
    editor_rules=EDITOR_RULES,
    search_prompt_builder=search_prompt,
    english_search_prompt_builder=english_search_prompt,
    default_cutoff=None,
    require_dated_search_results=False,
    prefer_international=True,
    cap_uncorroborated_state=True,
    snippet_fallback=True,
    no_evidence_summary="No accessible international or Russian primary source could be retrieved for this claim.",
)
