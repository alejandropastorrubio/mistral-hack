"""Chinese political debate fact-check pack.

Prefers international, foreign official and independent sources (IMF, World Bank, UN, OECD, ADB, NATO,
foreign governments, Reuters, NHK...), tags Chinese state sources (including the Foreign Ministry) with
source_type="state", runs dual-language search (Chinese + English) adapted to the claim's topic, and caps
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
    "fmprc.gov.cn": "Ministry of Foreign Affairs of China",
    "mfa.gov.cn": "Ministry of Foreign Affairs of China",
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
    UK_EDITOR_RULES.replace("UK parliamentary", "Chinese political") +
    "Prefer international and independent primary data (IMF, World Bank, UN, OECD, BIS, WHO, ADB) "
    "over Chinese state sources. For foreign-affairs claims, prefer international bodies (UN, EU, NATO, OSCE, "
    "UNESCO, ICJ), the official portals of the foreign governments concerned and independent wires or public "
    "broadcasters (Reuters, AP, BBC, NHK, DW). Sources marked source_type='state' (.gov.cn, fmprc.gov.cn, Xinhua, "
    "People's Daily, CGTN, CCTV, etc.) are state-controlled; a Foreign Ministry statement proves only that it "
    "was made; a lone uncorroborated state figure must be rated at most "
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


_NATIVE_GUIDANCE = {
    "economic": (
        "权威国际机构及官方一手资料", "陈述",
        "保留准确日期、口径定义、预测与原始数据（注意万、亿、万亿单位）。"
        "优先检索国际货币基金组织（imf.org）、世界银行（worldbank.org）、联合国（news.un.org/zh、un.org）、"
        "经合组织（oecd.org）、国际清算银行（bis.org）、世卫组织（who.int），"
        "以及国家统计局（stats.gov.cn）、中国政府网（gov.cn）、财政部（mof.gov.cn）、中国人民银行（pbc.gov.cn）、"
        "全国人大（npc.gov.cn）和国家发改委（ndrc.gov.cn）。",
    ),
    "diplomatic": (
        "国际机构、相关国家官方及独立媒体资料", "外交或国际事务陈述",
        "保留准确日期、原话与事实细节。"
        "优先检索联合国（news.un.org/zh、un.org）、欧盟（europa.eu）、北约（nato.int）、欧安组织（osce.org）、"
        "联合国教科文组织（unesco.org）、国际法院（icj-cij.org）；相关国家政府、外交部及选举机构官网"
        "（admin.ch、mofa.go.jp、vm.ee、urm.lt、mfa.gov.lv、cec.md、gov.ua、gov.uk、state.gov）；"
        "独立通讯社与公共广播机构（reuters.com、apnews.com、bbc.com、swissinfo.ch、dw.com、france24.com、"
        "euronews.com、theguardian.com、nhk.or.jp）；中国外交部（fmprc.gov.cn）表态仅作署名引述。",
    ),
    "health": (
        "国际机构及官方卫生资料", "卫生健康陈述",
        "保留准确日期、口径定义与原始数据。"
        "优先检索世卫组织（who.int）、联合国（news.un.org/zh、un.org）、国家卫生健康委员会（nhc.gov.cn），"
        "以及独立媒体（reuters.com、bbc.com）。",
    ),
    "legal": (
        "官方法律及立法资料", "法律或立法陈述",
        "保留准确日期、条文与表决信息。"
        "优先检索全国人大（npc.gov.cn）、中国政府网（gov.cn）、欧盟（europa.eu）、欧洲委员会（coe.int）、"
        "欧安组织（osce.org），以及独立媒体（reuters.com、bbc.com）。",
    ),
    "general": (
        "国际机构、官方及独立媒体资料", "陈述",
        "保留准确日期、口径定义与原始数据。"
        "优先检索联合国（news.un.org/zh、un.org）、欧盟（europa.eu）、经合组织（oecd.org）、官方政府网站，"
        "以及独立通讯社与公共广播机构（reuters.com、apnews.com、bbc.com、dw.com、swissinfo.ch）。",
    ),
}

_ENGLISH_GUIDANCE = {
    "economic": (
        "international and independent primary data", "Chinese political or economic claim",
        "IMF (imf.org), World Bank (worldbank.org, api.worldbank.org), UN (un.org), OECD (oecd.org), BIS (bis.org), "
        "WHO (who.int), WTO (wto.org), ADB (adb.org), Reuters and BBC",
    ),
    "diplomatic": (
        "international, foreign official and independent sources", "Chinese political or foreign-affairs claim",
        DIPLOMATIC_SOURCES_EN + "; cite Chinese Foreign Ministry statements (fmprc.gov.cn) only with attribution",
    ),
    "health": ("international, official and independent sources", "Chinese political or health claim", HEALTH_SOURCES_EN),
    "legal": (
        "official legal and parliamentary sources", "Chinese political or legal claim",
        LEGAL_SOURCES_EN.format(portals="npc.gov.cn, gov.cn"),
    ),
    "general": ("international, official and independent sources", "Chinese political claim", GENERAL_SOURCES_EN),
}


def _claim_payload(claim: dict) -> str:
    return json.dumps(
        {k: claim.get(k) for k in ("argument", "quote", "numbers", "topic")},
        ensure_ascii=False,
    )


def search_prompt(claim: dict, cutoff: str | None = None) -> str:
    sources, subject, priority = _NATIVE_GUIDANCE[claim_category(claim)]
    date_clause = f"（截至{cutoff}）" if cutoff else ""
    return (
        "请用中文检索与以下" + subject + "相关的" + sources + date_clause +
        "。查找支持与反驳两方面证据，" + priority + "请使用网络搜索。陈述与原话：" + _claim_payload(claim)
    )


def english_search_prompt(claim: dict, cutoff: str | None = None) -> str:
    sources, subject, priority = _ENGLISH_GUIDANCE[claim_category(claim)]
    date_clause = f" published on or before {cutoff}" if cutoff else ""
    return (
        "Search in English for " + sources + date_clause + " relevant to this " + subject +
        ". Prioritise " + priority + ". Find evidence for and against; preserve dates, definitions, "
        "forecasts and exact figures. Use web search. Claim: " + _claim_payload(claim)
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
    no_evidence_summary=check_message("no_evidence_cn", "zh"),
)
