"""Chinese political debate fact-check pack.

Prefers international and independent primary data (IMF, World Bank, UN, OECD, BIS, WHO, ADB),
tags Chinese state sources with source_type="state", runs dual-language search (Chinese + English),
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
    "adb.org": "Asian Development Bank",
}

STATE_PUBLISHERS: dict[str, str] = {
    "stats.gov.cn": "National Bureau of Statistics of China",
    "mof.gov.cn": "Ministry of Finance of China",
    "pbc.gov.cn": "People's Bank of China",
    "npc.gov.cn": "National People's Congress",
    "ndrc.gov.cn": "National Development and Reform Commission",
    "customs.gov.cn": "General Administration of Customs of China",
    "miit.gov.cn": "Ministry of Industry and Information Technology",
    "mohrss.gov.cn": "Ministry of Human Resources and Social Security",
    "gov.cn": "State Council of China",
    "xinhuanet.com": "Xinhua",
    "news.cn": "Xinhua",
    "people.com.cn": "People's Daily",
    "peopledaily.com.cn": "People's Daily",
    "chinadaily.com.cn": "China Daily",
    "cgtn.com": "CGTN",
    "globaltimes.cn": "Global Times",
    "cctv.com": "CCTV",
    "cnr.cn": "China National Radio",
    "china.com.cn": "China.org.cn",
    "gmw.cn": "Guangming Daily",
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
    UK_EDITOR_RULES.replace("UK parliamentary", "Chinese political") +
    "Prefer international and independent primary data (IMF, World Bank, UN, OECD, BIS, WHO, ADB) "
    "over Chinese state sources. Sources marked source_type='state' (.gov.cn, Xinhua, People's Daily, "
    "CGTN, CCTV, etc.) are state-controlled; a lone uncorroborated state figure must be rated at most "
    "context ('Needs context'), never supported, contradicted or misleading without independent or "
    "international corroboration. Never translate verbatim quotes: copy each quote verbatim in the source's "
    "original language. Check exact units (万, 亿, 万亿), comparison periods, definitions, and distinguish "
    "policy targets or forecasts from realised figures. "
    "Write summary and conclusion in Simplified Chinese, using neutral journalistic style with explicit attribution "
    "(e.g. '据世界银行数据……', '文件显示……', '国家统计局公布……'): never state claims or "
    "uncorroborated state figures as fact, and preserve exact units (万, 亿, 万亿), contrastive negations "
    "(不是……而是) and legal caps (不得超过). "
    "Keep status as one of the exact English status codes (supported, contradicted, misleading, context, unverified). "
)


def _claim_payload(claim: dict) -> str:
    return json.dumps(
        {k: claim.get(k) for k in ("argument", "quote", "numbers", "topic")},
        ensure_ascii=False,
    )


def search_prompt(claim: dict, cutoff: str | None = None) -> str:
    date_clause = f"（截至{cutoff}）" if cutoff else ""
    return (
        "请用中文检索与以下陈述相关的权威国际机构及官方一手资料" + date_clause +
        "。查找支持与反驳两方面证据，保留准确日期、口径定义、预测与原始数据（注意万、亿、万亿单位）。"
        "优先检索国际货币基金组织（imf.org）、世界银行（worldbank.org）、联合国（news.un.org/zh、un.org）、"
        "经合组织（oecd.org）、国际清算银行（bis.org）、世卫组织（who.int），"
        "以及国家统计局（stats.gov.cn）、中国政府网（gov.cn）、财政部（mof.gov.cn）、中国人民银行（pbc.gov.cn）、"
        "全国人大（npc.gov.cn）和国家发改委（ndrc.gov.cn）。请使用网络搜索。陈述与原话：" + _claim_payload(claim)
    )


def english_search_prompt(claim: dict, cutoff: str | None = None) -> str:
    date_clause = f" published on or before {cutoff}" if cutoff else ""
    return (
        "Search in English for international and independent primary data" + date_clause +
        " relevant to this Chinese political or economic claim. Prioritise IMF (imf.org), World Bank "
        "(worldbank.org, api.worldbank.org), UN (un.org), OECD (oecd.org), BIS (bis.org), "
        "WHO (who.int), WTO (wto.org), ADB (adb.org), Reuters and BBC. Find evidence for and "
        "against; preserve dates, definitions, forecasts and exact figures. Use web search. "
        "Claim: " + _claim_payload(claim)
    )


CN = Pack(
    code="cn",
    language="zh",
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
    no_evidence_summary="No accessible international or Chinese primary source could be retrieved for this claim.",
)
