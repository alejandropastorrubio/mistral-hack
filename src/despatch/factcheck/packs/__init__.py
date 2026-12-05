"""Per-country fact-check packs: domains, publishers, prompts, cutoffs and source taxonomy."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Callable, Literal
from urllib.parse import urlparse

SourceType = Literal["international", "independent", "official", "state"]

SOURCE_PRIORITY: dict[str, int] = {
    "international": 0,
    "independent": 1,
    "official": 2,
    "state": 3,
}

# Shared international and independent sources preferred for cross-checking RU/CN claims.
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
}

INDEPENDENT_PUBLISHERS: dict[str, str] = {
    "reuters.com": "Reuters",
    "bbc.com": "BBC",
    "bbc.co.uk": "BBC",
    "apnews.com": "Associated Press",
}

INTERNATIONAL_SOURCE_TYPES: dict[str, SourceType] = {
    domain: "international" for domain in INTERNATIONAL_PUBLISHERS
} | {
    domain: "independent" for domain in INDEPENDENT_PUBLISHERS
}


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

PACKS: dict[str, Pack] = {
    "uk": UK,
    "es": ES,
    "ru": RU,
    "cn": CN,
}

ALL_PUBLISHERS: dict[str, str] = {}
ALL_SOURCE_TYPES: dict[str, SourceType] = {}
for _pack in (UK, ES, RU, CN):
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
    "ES",
    "INDEPENDENT_PUBLISHERS",
    "INTERNATIONAL_PUBLISHERS",
    "INTERNATIONAL_SOURCE_TYPES",
    "PACKS",
    "Pack",
    "RU",
    "SOURCE_PRIORITY",
    "SourceType",
    "UK",
    "lookup_domain",
    "pack_for",
    "publication_date",
]
