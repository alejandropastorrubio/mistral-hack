"""Exa web search: results arrive with their text, so no separate page download is needed."""

import asyncio
import logging
import os
from datetime import date
from typing import Callable

import httpx

from despatch.text import cjk_char_count

from .asof import AsOf, coerce_as_of
from .packs import Pack, claim_category, is_trusted_url

logger = logging.getLogger("despatch.factcheck")
DOMAINS = ["gov.uk", "parliament.uk", "ons.gov.uk", "obr.uk", "ifs.org.uk", "europa.eu", "gov.ie", "instituteforgovernment.org.uk",
           "un.org"]
ENDPOINT = "https://api.exa.ai/search"
TIMEOUT_S = 15
NON_STATE_TYPES = {"international", "independent", "official"}


def enabled() -> bool:
    return bool(os.getenv("EXA_API_KEY"))


def _iso(value: date | str | None) -> str | None:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            return None
    return None


def _page_text_long_enough(text: str) -> bool:
    return cjk_char_count(text) >= 80 or len(text) >= 200


def _quote_text_long_enough(text: str) -> bool:
    return cjk_char_count(text) >= 8 or len(text) >= 20


async def search(
    client: httpx.AsyncClient,
    query: str,
    as_of: date | str | None,
    limit: int = 5,
    *,
    domains=None,
    require_date: bool = True,
    date_extractor: Callable[[str, str | None], str | None] | None = None,
    excluded_url_substrings: tuple[str, ...] = (),
    snippet_fallback: bool = False,
) -> list[dict]:
    """One Exa query restricted to `domains`; every returned URL is re-validated against them.

    Results long enough to read become {"text": ...}. Shorter excerpts that can still carry a verbatim quote
    become {"snippet": ...} when `snippet_fallback` is set, so the caller fetches the page and falls back to it.
    """
    allowed = tuple(domains if domains is not None else DOMAINS)
    cutoff = _iso(as_of)
    body = {"query": " ".join(query.split())[:500], "numResults": limit, "includeDomains": list(allowed), "type": "auto",
            "contents": {"text": {"maxCharacters": 8000}, "highlights": {"numSentences": 4, "highlightsPerUrl": 3}}}
    if cutoff:
        body["endPublishedDate"] = f"{cutoff}T23:59:59.000Z"
    try:
        response = await client.post(ENDPOINT, json=body, headers={"x-api-key": os.environ["EXA_API_KEY"]}, timeout=TIMEOUT_S)
        response.raise_for_status()
        results = response.json().get("results", [])
        if not isinstance(results, list):
            raise ValueError("Exa results are not a list")
    except (httpx.HTTPError, ValueError, KeyError, AttributeError) as error:
        logger.info("Exa search failed: %s", type(error).__name__)
        return []
    found = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        if not is_trusted_url(url, allowed) or any(excluded in url for excluded in excluded_url_substrings):
            continue
        indexed = str(item.get("publishedDate") or "")[:10] or None
        published = date_extractor(url, indexed) if date_extractor else _iso(indexed)
        if cutoff and published and published > cutoff:
            continue
        # Undated pages may postdate the sitting; strict packs never use them.
        if cutoff and not published and require_date:
            continue
        highlights = item.get("highlights") if isinstance(item.get("highlights"), list) else []
        text = " ".join(" ".join(str(part) for part in highlights).split() + str(item.get("text") or "").split())
        entry = {"url": url, "label": str(item.get("title") or url)[:300], "date": published or None}
        if _page_text_long_enough(text):
            entry["text"] = text
        elif snippet_fallback and _quote_text_long_enough(text):
            entry["snippet"] = text[:4000]
        else:
            continue
        found.append(entry)
    return found


def _interleave(groups: list[list[dict]]) -> list[dict]:
    unique = {}
    for rank in range(max((len(group) for group in groups), default=0)):
        for group in groups:
            if rank < len(group):
                unique.setdefault(group[rank]["url"], group[rank])
    return list(unique.values())


async def deep_search(client: httpx.AsyncClient, claim: dict, *, as_of: AsOf | str | None = None) -> list[dict]:
    # Replays drop undated pages (they may postdate the sitting); a live sitting may use them.
    cutoff = coerce_as_of(as_of, claim)
    statement = str(claim.get("argument") or claim.get("quote") or "")
    queries = [statement, f"official document or statistics: {statement}", f"evidence against or qualifying: {statement}"]
    groups = await asyncio.gather(*(search(client, query, cutoff.date, require_date=not cutoff.live) for query in queries))
    return _interleave(list(groups))


def _flat(value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value if item is not None)
    return str(value or "")


def claim_query(claim: dict, *, english: bool = False, broad: bool = False) -> str:
    """A short keyword-rich search query: the claim itself, its topic and its figures."""
    statement = _flat(claim.get("argument_en")) if english and claim.get("argument_en") else ""
    statement = statement or _flat(claim.get("argument")) or _flat(claim.get("quote"))
    parts = [statement]
    topic = _flat(claim.get("topic"))
    if topic and topic.casefold() not in statement.casefold():
        parts.insert(0, topic)
    if not broad:
        numbers = claim.get("numbers") if isinstance(claim.get("numbers"), (list, tuple)) else [claim.get("numbers")]
        figures = " ".join(str(number) for number in numbers[:3] if number and str(number) not in statement)
        if figures:
            parts.append(figures)
    return " ".join(" ".join(parts).split())[:300]


async def pack_search(client: httpx.AsyncClient, claim: dict, pack: Pack, cutoff: str | None = None, *,
                      live: bool = True) -> list[dict]:
    """Exa retrieval for a country pack; returns [] on any failure so the caller can fall back.

    A replay (`live` False) with a cutoff drops undated pages, which may postdate the sitting; strict packs always do.
    """
    options = {
        "date_extractor": pack.publication_date,
        "excluded_url_substrings": pack.excluded_url_substrings,
        "snippet_fallback": pack.snippet_fallback,
        "require_date": pack.require_dated_search_results or (bool(cutoff) and not live),
    }
    try:
        if not pack.prefer_international:
            return await search(client, claim_query(claim), cutoff, 6, domains=pack.trusted_domains, **options)
        preferred_domains = tuple(domain for domain in pack.trusted_domains if pack.source_types.get(domain) in NON_STATE_TYPES)
        english = pack.language == "en"
        focused_query = claim_query(claim, english=True)
        broad_query = claim_query(claim, english=english, broad=english)
        if set(preferred_domains) == set(pack.trusted_domains) and focused_query == broad_query:
            # e.g. INTL: no state domains and no figures to drop, so both queries would be the same POST.
            groups = [await search(client, focused_query, cutoff, 8, domains=preferred_domains, **options)]
        else:
            groups = await asyncio.gather(
                search(client, focused_query, cutoff, 6, domains=preferred_domains, **options),
                search(client, broad_query, cutoff, 5, domains=pack.trusted_domains, **options),
            )
    except Exception as error:  # Exa is an accelerator; any failure means the Mistral path runs instead.
        logger.info("%s Exa search failed: %s", pack.code.upper(), type(error).__name__)
        return []
    found = _interleave(list(groups))
    logger.info("%s Exa search category=%s results=%d", pack.code.upper(), claim_category(claim), len(found))
    return found
