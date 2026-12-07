"""Russian political debate fact-check pack.

Prefers international, foreign official and independent sources (IMF, World Bank, UN, OECD, NATO, OSCE,
foreign governments, Reuters, DW...), tags Russian state sources (including the Foreign Ministry) with
source_type="state", runs dual-language search (Russian + English) adapted to the claim's topic, and caps
lone uncorroborated state figures at "context" ("Needs context").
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
    "mid.ru": "Ministry of Foreign Affairs of Russia",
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
    | FOREIGN_OFFICIAL_PUBLISHERS
    | STATE_PUBLISHERS
)

TRUSTED_DOMAINS: tuple[str, ...] = tuple(PUBLISHERS.keys())

SOURCE_TYPES: dict[str, SourceType] = (
    INTERNATIONAL_SOURCE_TYPES
    | {domain: "international" for domain in REGIONAL_INTL_PUBLISHERS}
    | FOREIGN_OFFICIAL_SOURCE_TYPES
    | {domain: "state" for domain in STATE_PUBLISHERS}
)

EDITOR_RULES = (
    UK_EDITOR_RULES.replace("UK parliamentary", "Russian political") +
    "Prefer international and independent primary data (IMF, World Bank, UN, OECD, BIS, WHO, EBRD) "
    "over Russian state sources. For foreign-affairs claims, prefer international bodies (UN, EU, NATO, OSCE, "
    "UNESCO, ICJ), the official portals of the foreign governments concerned and independent wires or public "
    "broadcasters (Reuters, AP, BBC, DW, swissinfo.ch). Sources marked source_type='state' (.gov.ru, kremlin.ru, "
    "mid.ru, cbr.ru, TASS, RIA Novosti, etc.) are state-controlled; a Foreign Ministry statement proves only "
    "that it was made; a lone uncorroborated state figure must be rated at most "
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


_NATIVE_GUIDANCE = {
    "economic": (
        "первичные международные и официальные источники", "политического утверждения",
        "МВФ (imf.org), Всемирный банк (worldbank.org), ООН (news.un.org/ru, un.org), ОЭСР (oecd.org), "
        "БМР (bis.org), ВОЗ (who.int), а также первичные данные Банка России (cbr.ru), Минфина (minfin.gov.ru) "
        "и Росстата (rosstat.gov.ru)",
    ),
    "diplomatic": (
        "международные, официальные и независимые источники", "внешнеполитического утверждения",
        "ООН (news.un.org/ru, un.org), ЕС (europa.eu), НАТО (nato.int), ОБСЕ (osce.org), ЮНЕСКО (unesco.org), "
        "Международный суд ООН (icj-cij.org); официальные порталы правительств, МИД и избирательных комиссий "
        "затронутых стран (admin.ch, mofa.go.jp, vm.ee, urm.lt, mfa.gov.lv, cec.md, gov.ua, gov.uk, state.gov); "
        "независимые агентства и общественные вещатели (reuters.com, apnews.com, bbc.com, swissinfo.ch, dw.com, "
        "france24.com, euronews.com, theguardian.com, nhk.or.jp); заявления МИД России (mid.ru) — только с атрибуцией",
    ),
    "health": (
        "международные и официальные источники", "утверждения о здравоохранении",
        "ВОЗ (who.int), ООН (news.un.org/ru, un.org), официальные данные Минздрава (minzdrav.gov.ru) и Росстата, "
        "а также независимые СМИ (reuters.com, bbc.com)",
    ),
    "legal": (
        "официальные правовые и парламентские источники", "утверждения о законодательстве",
        "Официальный интернет-портал правовой информации (pravo.gov.ru), Госдума (duma.gov.ru), "
        "Совет Федерации (council.gov.ru), Совет Европы (coe.int), ОБСЕ (osce.org), ЕС (europa.eu), "
        "а также независимые СМИ (reuters.com, bbc.com)",
    ),
    "general": (
        "международные, официальные и независимые источники", "политического утверждения",
        "ООН (news.un.org/ru, un.org), ЕС (europa.eu), ОЭСР (oecd.org), официальные государственные порталы "
        "и независимые СМИ и общественные вещатели (reuters.com, apnews.com, bbc.com, dw.com, swissinfo.ch)",
    ),
}

_ENGLISH_GUIDANCE = {
    "economic": (
        "international and independent primary data",
        "IMF (imf.org), World Bank (worldbank.org, api.worldbank.org), UN (un.org), OECD (oecd.org), BIS (bis.org), "
        "WHO (who.int), WTO (wto.org), EBRD (ebrd.com), Reuters and BBC",
    ),
    "diplomatic": (
        "international, foreign official and independent sources",
        DIPLOMATIC_SOURCES_EN + "; cite Russian Foreign Ministry statements (mid.ru) only with attribution",
    ),
    "health": ("international, official and independent sources", HEALTH_SOURCES_EN),
    "legal": (
        "official legal and parliamentary sources",
        LEGAL_SOURCES_EN.format(portals="pravo.gov.ru, duma.gov.ru, council.gov.ru"),
    ),
    "general": ("international, official and independent sources", GENERAL_SOURCES_EN),
}


def _claim_payload(claim: dict) -> str:
    return json.dumps(
        {k: claim.get(k) for k in ("argument", "quote", "numbers", "topic")},
        ensure_ascii=False,
    )


def search_prompt(claim: dict, cutoff: str | None = None) -> str:
    sources, subject, priority = _NATIVE_GUIDANCE[claim_category(claim)]
    date_clause = f" опубликованные до {cutoff}" if cutoff else ""
    return (
        "Найди на русском языке " + sources + date_clause + " для проверки этого " + subject +
        ". Ищи данные за и против; сохраняй точные даты, определения, прогнозы и цифры. Приоритет: " +
        priority + ". Используй веб-поиск. Утверждение и цитата: " + _claim_payload(claim)
    )


def english_search_prompt(claim: dict, cutoff: str | None = None) -> str:
    sources, priority = _ENGLISH_GUIDANCE[claim_category(claim)]
    date_clause = f" published on or before {cutoff}" if cutoff else ""
    return (
        "Search in English for " + sources + date_clause +
        " relevant to this Russian political claim. Prioritise " + priority + ". Find evidence for and "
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
    no_evidence_summary=check_message("no_evidence_ru", "ru"),
)
