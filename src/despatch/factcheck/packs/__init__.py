"""Per-country fact-check packs: domains, publishers, prompts, cutoffs and source taxonomy."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Callable, Literal
from urllib.parse import urlparse

SourceType = Literal["reference", "international", "independent", "official", "state"]

SOURCE_PRIORITY: dict[str, int] = {
    "reference": -1,
    "international": 0,
    "independent": 1,
    "official": 2,
    "state": 3,
}

# Shared international, intergovernmental and independent sources preferred for cross-checking claims.
INTERNATIONAL_PUBLISHERS: dict[str, str] = {
    "imf.org": "International Monetary Fund",
    "worldbank.org": "World Bank",
    "un.org": "United Nations",
    "oecd.org": "OECD",
    "bis.org": "Bank for International Settlements",
    "who.int": "World Health Organization",
    "wto.org": "World Trade Organization",
    "ilo.org": "International Labour Organization",
    "iea.org": "International Energy Agency",
    "europa.eu": "European Union",
    "fao.org": "Food and Agriculture Organization",
    "nato.int": "NATO",
    "unesco.org": "UNESCO",
    "osce.org": "OSCE",
    "coe.int": "Council of Europe",
    "icj-cij.org": "International Court of Justice",
    "iaea.org": "International Atomic Energy Agency",
    "ohchr.org": "UN Human Rights Office (OHCHR)",
    "unhcr.org": "UNHCR",
    "icc-cpi.int": "International Criminal Court",
}

# Governments and parliaments outside the RU/CN state apparatus. Tagged "official", never "state",
# so their statements are not capped like uncorroborated Russian or Chinese state figures.
FOREIGN_OFFICIAL_PUBLISHERS: dict[str, str] = {
    "admin.ch": "Swiss Federal Administration",
    "parlament.ch": "Swiss Parliament",
    "gov.uk": "GOV.UK",
    "state.gov": "U.S. Department of State",
    "whitehouse.gov": "The White House",
    "congress.gov": "U.S. Congress",
    "mofa.go.jp": "Ministry of Foreign Affairs of Japan",
    "kantei.go.jp": "Prime Minister's Office of Japan",
    "diplomatie.gouv.fr": "French Ministry for Europe and Foreign Affairs",
    "auswaertiges-amt.de": "German Federal Foreign Office",
    "bundesregierung.de": "German Federal Government",
    "vm.ee": "Ministry of Foreign Affairs of Estonia",
    "valitsus.ee": "Government of Estonia",
    "urm.lt": "Ministry of Foreign Affairs of Lithuania",
    "lrv.lt": "Government of Lithuania",
    "mfa.gov.lv": "Ministry of Foreign Affairs of Latvia",
    "gov.pl": "Government of Poland",
    "gov.ua": "Government of Ukraine",
    "president.gov.ua": "President of Ukraine",
    "mfa.gov.md": "Ministry of Foreign Affairs of Moldova",
    "cec.md": "Central Electoral Commission of Moldova",
    "gov.md": "Government of Moldova",
    "gov.tr": "Government of Türkiye",
}

INDEPENDENT_PUBLISHERS: dict[str, str] = {
    "reuters.com": "Reuters",
    "bbc.com": "BBC",
    "bbc.co.uk": "BBC",
    "apnews.com": "Associated Press",
    "swissinfo.ch": "SWI swissinfo.ch",
    "dw.com": "Deutsche Welle",
    "france24.com": "France 24",
    "euronews.com": "Euronews",
    "theguardian.com": "The Guardian",
    "nhk.or.jp": "NHK",
    "kyodonews.net": "Kyodo News",
    "japantimes.co.jp": "The Japan Times",
    "ft.com": "Financial Times",
    "economist.com": "The Economist",
    "politico.eu": "POLITICO Europe",
    "afp.com": "AFP",
    "rfi.fr": "RFI",
    "err.ee": "ERR",
    "lrt.lt": "LRT",
    "lsm.lv": "LSM",
    "bloomberg.com": "Bloomberg",
    "aljazeera.com": "Al Jazeera",
    "npr.org": "NPR",
    "pbs.org": "PBS",
    "cbc.ca": "CBC News",
    "abc.net.au": "ABC News",
    "meduza.io": "Meduza",
    "novayagazeta.eu": "Novaya Gazeta Europe",
    "rferl.org": "Radio Free Europe/Radio Liberty",
    "scmp.com": "South China Morning Post",
    "nikkei.com": "Nikkei Asia",
    "sipri.org": "SIPRI",
    "chathamhouse.org": "Chatham House",
    "carnegieendowment.org": "Carnegie Endowment",
    "cfr.org": "Council on Foreign Relations",
}

INTERNATIONAL_SOURCE_TYPES: dict[str, SourceType] = {
    domain: "international" for domain in INTERNATIONAL_PUBLISHERS
} | {
    domain: "independent" for domain in INDEPENDENT_PUBLISHERS
}

FOREIGN_OFFICIAL_SOURCE_TYPES: dict[str, SourceType] = {
    domain: "official" for domain in FOREIGN_OFFICIAL_PUBLISHERS
}


def is_trusted_url(url: str, domains) -> bool:
    """HTTPS on the default port, no credentials, host equal to or under one of `domains`."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        return (parsed.scheme == "https" and not parsed.username and not parsed.password
                and parsed.port in (None, 443) and any(host == domain or host.endswith("." + domain) for domain in domains))
    except ValueError:
        return False


def lookup_domain(url: str, mapping: dict[str, str]) -> str | None:
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    for domain in sorted(mapping, key=len, reverse=True):
        if host == domain or host.endswith("." + domain):
            return mapping[domain]
    return None


def publication_date(url: str, indexed_date: str | None) -> str | None:
    # Prefer a dated publication URL to search-engine metadata.
    match = re.search(r"/(20\d{2})/(\d{2})/(\d{2})/", url)
    value = "-".join(match.groups()) if match else str(indexed_date or "")[:10]
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _session_iso_date(claim: dict) -> str | None:
    raw = str(claim.get("session") or "")[:10]
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


ClaimCategory = Literal["economic", "diplomatic", "health", "legal", "general"]

# Lower-case keywords matched at a word start ("=" prefix: whole word only); CJK terms match anywhere.
# Acronyms are matched case-sensitively so "UN", "EU" or "WHO" never fire on ordinary words.
_CATEGORY_TERMS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    # (concepts, places weighted half, acronyms)
    "diplomatic": (
        (
            "foreign polic", "foreign affair", "foreign minist", "diplomat", "treaty", "treaties", "european union",
            "european commission", "brussels", "nato", "osce", "unesco", "united nations", "security council",
            "sanction", "reparation", "referendum", "neutrality", "border", "summit", "=forum", "journalist",
            "detain", "military", "troops", "missile", "nuclear weapon", "security", "=war", "invasion",
            "ceasefire", "peace talks", "embassy", "ambassador", "election", "international court", "geopolit",
            "south china sea", "alliance", "annex",
            "внешн", "дипломат", "договор", "евросоюз", "европейск", "еврокомисс", "нато", "обсе", "юнеско",
            "организаци объединенных наций", "организации объединённых наций", "совбез", "совет безопасности",
            "санкц", "репарац", "референдум", "нейтралитет", "границ", "саммит", "форум", "журналист",
            "задержан", "военн", "войск", "ракет", "ядерн", "безопасност", "=война", "=войны", "=войне",
            "вторжени", "перемири", "переговор", "посольств", "посол", "выбор", "международный суд",
            "южно-китайск", "аннекс",
            "外交", "条约", "欧盟", "欧洲委员会", "欧委会", "北约", "欧安组织", "联合国", "教科文", "安理会",
            "制裁", "赔偿", "公投", "中立", "边境", "边界", "峰会", "论坛", "记者", "拘留", "军事", "军队",
            "导弹", "核武", "安全", "战争", "入侵", "停火", "和谈", "大使", "使馆", "选举", "国际法院", "南海",
            "exterior", "diplomá", "tratado", "unión europea", "comisión europea", "otan", "sancion",
            "reparacion", "neutralidad", "frontera", "cumbre", "periodista", "detenid", "militar", "seguridad",
            "guerra", "embajad", "eleccion", "elección",
        ),
        (
            "ukrain", "kyiv", "kiev", "switzerland", "swiss", "japan", "tokyo", "baltic", "estonia", "lithuania",
            "latvia", "moldova", "gagauz", "chisinau", "taiwan",
            "украин", "киев", "швейцар", "япон", "токио", "прибалт", "балти", "эстон", "литв", "латв",
            "молдав", "молдов", "гагауз", "кишин", "тайван",
            "乌克兰", "瑞士", "日本", "波罗的海", "爱沙尼亚", "立陶宛", "拉脱维亚", "摩尔多瓦", "加告兹", "台湾",
            "ucrania", "suiza", "japón", "bálti", "lituania", "letonia", "moldavia", "taiwán",
        ),
        ("UN", "EU", "UE", "ONU", "ООН", "ЕС", "МИД", "ОБСЕ", "ICJ", "ICC", "G7", "G20"),
    ),
    "economic": (
        (
            "gdp", "gross domestic", "inflation", "consumer price", "budget", "deficit", "=debt", "central bank",
            "interest rate", "key rate", "=tax", "taxes", "taxation", "tariff", "=trade", "export", "import",
            "unemployment", "jobless", "=wage", "wages", "salar", "pension", "social security", "energy", "=oil",
            "=gas", "econom", "fiscal", "monetary", "growth", "currency", "ruble", "rouble", "yuan", "renminbi",
            "=price", "prices", "world bank",
            "ввп", "инфляц", "бюджет", "дефицит", "=долг", "долга", "госдолг", "ключевая ставка", "ключевую ставку",
            "ставк", "центробанк", "центральный банк", "банк росси", "налог", "тариф", "пошлин", "торгов",
            "экспорт", "импорт", "безработ", "зарплат", "заработн", "пенси", "нефт", "=газ", "=газа", "газов",
            "энерг", "экономи", "фискал", "денежно-кредитн", "рост экономики", "валют", "рубл", "=цен", "=цены",
            "=ценам", "доход",
            "国内生产总值", "通胀", "通货膨胀", "居民消费价格", "预算", "赤字", "债务", "央行", "人民银行", "利率",
            "税", "关税", "贸易", "出口", "进口", "失业", "工资", "养老金", "能源", "石油", "天然气", "经济",
            "财政", "货币", "增长", "增速", "人民币", "亿元", "万亿", "价格", "收入",
            "=pib", "inflación", "presupuesto", "déficit", "deuda", "banco central", "tipos de interés", "impuesto",
            "arancel", "comercio", "exporta", "importa", "desempleo", "=paro", "salario", "pensión", "pensiones",
            "energía", "petróleo", "económ", "economía", "monetari", "crecimiento", "precio",
        ),
        (),
        ("CPI", "IMF", "МВФ", "IPC"),
    ),
    "health": (
        (
            "world health", "vaccin", "pandemic", "covid", "epidemic", "healthcare", "health care", "=health",
            "hospital", "mortality", "life expectancy", "disease",
            "вакцин", "пандеми", "ковид", "коронавирус", "эпидеми", "здравоохран", "больниц", "смертност",
            "продолжительност", "медицин", "заболеван",
            "世卫", "世界卫生组织", "疫苗", "疫情", "大流行", "医疗", "卫生", "医院", "死亡率", "预期寿命", "新冠",
            "vacun", "pandemia", "sanidad", "=salud", "mortalidad", "esperanza de vida", "enfermedad",
        ),
        (),
        ("WHO", "ВОЗ", "OMS"),
    ),
    "legal": (
        (
            "=law", "=laws", "legislat", "=bill", "=bills", "parliament", "constitution", "amendment",
            "self-government", "local government", "court", "statute", "decree", "=duma",
            "закон", "законопроект", "госдум", "=дума", "=думы", "=думе", "парламент", "конституц", "поправк",
            "самоуправлен", "=суд", "=суда", "=суде", "судебн", "кодекс", "=указ", "постановлен",
            "法律", "立法", "法案", "人大", "宪法", "修正案", "地方自治", "法院", "条例", "常委会",
            "=ley", "=leyes", "legislac", "parlamento", "congreso", "constituci", "enmienda", "tribunal", "decreto",
        ),
        (),
        (),
    ),
}

_CATEGORY_ORDER: tuple[ClaimCategory, ...] = ("diplomatic", "economic", "health", "legal")
_CJK_RE = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")
_CYRILLIC_RE = re.compile(r"[а-яё]")


def _term_pattern(term: str) -> str:
    whole = term.startswith("=")
    word = term.lstrip("=")
    if _CJK_RE.search(word):
        return re.escape(word)
    letters = "а-яё" if _CYRILLIC_RE.search(word) else "a-zà-öø-ÿ"
    return f"(?<![{letters}]){re.escape(word)}" + (f"(?![{letters}])" if whole else "")


_CATEGORY_PATTERNS: dict[str, list[tuple[float, re.Pattern, bool]]] = {
    # (weight, pattern, case_sensitive)
    category: (
        [(1.0, re.compile(_term_pattern(term)), False) for term in concepts]
        + [(0.5, re.compile(_term_pattern(term)), False) for term in places]
        + [(1.0, re.compile(rf"(?<![A-Za-zА-Яа-яЁё]){re.escape(acronym)}(?![A-Za-zА-Яа-яЁё])"), True) for acronym in acronyms]
    )
    for category, (concepts, places, acronyms) in _CATEGORY_TERMS.items()
}


def _claim_text(value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value if item is not None)
    return str(value or "")


def claim_category(claim: dict) -> ClaimCategory:
    """Classify a claim deterministically so search prompts point at the right kind of source.

    Keywords in English, Russian, Chinese and Spanish are scored across topic, argument, quote and numbers;
    a topic match counts twice. Ties resolve diplomatic > economic > health > legal; no match is "general".
    """
    claim = claim or {}
    body = " ".join(_claim_text(claim.get(key)) for key in ("topic", "argument", "argument_en", "quote", "numbers"))
    texts = [body, _claim_text(claim.get("topic"))]
    folded = [text.casefold() for text in texts]
    scores = {
        category: sum(
            weight
            for weight, pattern, case_sensitive in patterns
            for text in (texts if case_sensitive else folded)
            if text and pattern.search(text)
        )
        for category, patterns in _CATEGORY_PATTERNS.items()
    }
    best = max(_CATEGORY_ORDER, key=lambda category: (scores[category], -_CATEGORY_ORDER.index(category)))
    return best if scores[best] > 0 else "general"


# English source guidance shared by the RU, CN and INTL search prompts.
DIPLOMATIC_SOURCES_EN = (
    "international bodies (UN un.org and news.un.org, EU europa.eu, NATO nato.int, OSCE osce.org, "
    "UNESCO unesco.org, International Court of Justice icj-cij.org, Council of Europe coe.int); "
    "national government, foreign-ministry and electoral portals of the countries involved (admin.ch, "
    "mofa.go.jp, vm.ee, urm.lt, mfa.gov.lv, cec.md, gov.ua, gov.uk, state.gov); and independent wires and "
    "public broadcasters (reuters.com, apnews.com, bbc.com, swissinfo.ch, dw.com, france24.com, "
    "euronews.com, theguardian.com, nhk.or.jp)"
)
HEALTH_SOURCES_EN = (
    "WHO (who.int), UN (un.org), official health ministries and statistics agencies, and independent "
    "newsrooms (reuters.com, apnews.com, bbc.com)"
)
GENERAL_SOURCES_EN = (
    "international organisations (UN un.org, EU europa.eu, OECD oecd.org), official government portals, "
    "and independent newsrooms and public broadcasters (reuters.com, apnews.com, bbc.com, dw.com, "
    "france24.com, swissinfo.ch)"
)
LEGAL_SOURCES_EN = (
    "official legal and parliamentary portals ({portals}, europa.eu, coe.int, osce.org) and independent "
    "newsrooms (reuters.com, apnews.com, bbc.com)"
)


@dataclass(frozen=True)
class Pack:
    code: str
    language: str
    trusted_domains: tuple[str, ...]
    publishers: dict[str, str]
    source_types: dict[str, SourceType]
    editor_rules: str
    search_prompt_builder: Callable[[dict, str | None], str]
    english_search_prompt_builder: Callable[[dict, str | None], str] | None = None
    default_cutoff: str | None = None
    require_dated_search_results: bool = False
    excluded_url_substrings: tuple[str, ...] = ()
    prefer_international: bool = False
    cap_uncorroborated_state: bool = False
    snippet_fallback: bool = False
    no_evidence_summary: str = "No accessible primary source was retrieved for this claim."
    documents_fn: Callable[[dict, str], list[dict]] | None = None
    date_extractor: Callable[[str, str | None], str | None] = publication_date

    def cutoff_for(self, claim: dict, session=None) -> str | None:
        session_date = getattr(session, "date", None)
        if isinstance(session_date, str) and session_date:
            try:
                return date.fromisoformat(session_date[:10]).isoformat()
            except ValueError:
                pass
        return _session_iso_date(claim) or self.default_cutoff

    def search_prompt(self, claim: dict, cutoff: str | None = None) -> str:
        effective_cutoff = cutoff if cutoff is not None else self.default_cutoff
        return self.search_prompt_builder(claim, effective_cutoff)

    def english_search_prompt(self, claim: dict, cutoff: str | None = None) -> str | None:
        if self.english_search_prompt_builder is None:
            return None
        effective_cutoff = cutoff if cutoff is not None else self.default_cutoff
        return self.english_search_prompt_builder(claim, effective_cutoff)

    def search_prompts(self, claim: dict, cutoff: str | None = None) -> list[str]:
        prompts = [self.search_prompt(claim, cutoff)]
        english = self.english_search_prompt(claim, cutoff)
        if english:
            prompts.append(english)
        return prompts

    def publisher_for(self, url: str) -> str | None:
        return lookup_domain(url, self.publishers)

    def source_type_for(self, url: str) -> SourceType | None:
        return lookup_domain(url, self.source_types)

    def documents(self, claim: dict, cutoff: str | None = None) -> list[dict]:
        if self.documents_fn is None:
            return []
        effective_cutoff = cutoff if cutoff is not None else (self.default_cutoff or "")
        return self.documents_fn(claim, effective_cutoff)

    def publication_date(self, url: str, indexed_date: str | None) -> str | None:
        return self.date_extractor(url, indexed_date)


from .uk import UK  # noqa: E402
from .es import ES  # noqa: E402
from .ru import RU  # noqa: E402
from .cn import CN  # noqa: E402
from .intl import INTL  # noqa: E402

PACKS: dict[str, Pack] = {
    "uk": UK,
    "es": ES,
    "ru": RU,
    "cn": CN,
    "intl": INTL,
}

# Later packs win, so the canonical UK and ES publisher labels are never overwritten.
ALL_PUBLISHERS: dict[str, str] = {}
ALL_SOURCE_TYPES: dict[str, SourceType] = {}
for _pack in (INTL, RU, CN, ES, UK):
    ALL_PUBLISHERS.update(_pack.publishers)
    ALL_SOURCE_TYPES.update(_pack.source_types)


def pack_for(country: str | None) -> Pack:
    """Return the fact-check pack for a country code; unknown countries fall back to UK."""
    key = (country or "").strip().lower()
    return PACKS.get(key, UK)


__all__ = [
    "ALL_PUBLISHERS",
    "ALL_SOURCE_TYPES",
    "CN",
    "ClaimCategory",
    "ES",
    "FOREIGN_OFFICIAL_PUBLISHERS",
    "FOREIGN_OFFICIAL_SOURCE_TYPES",
    "INDEPENDENT_PUBLISHERS",
    "INTERNATIONAL_PUBLISHERS",
    "INTERNATIONAL_SOURCE_TYPES",
    "INTL",
    "PACKS",
    "Pack",
    "RU",
    "SOURCE_PRIORITY",
    "SourceType",
    "UK",
    "claim_category",
    "is_trusted_url",
    "lookup_domain",
    "pack_for",
    "publication_date",
]
