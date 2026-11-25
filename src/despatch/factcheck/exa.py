"""Exa web search: results arrive with their text, so no separate page download is needed."""

import asyncio
import logging
import os
from datetime import date

import httpx

from .retrieval import session_date

logger = logging.getLogger("despatch.factcheck")
DOMAINS = ["gov.uk", "parliament.uk", "ons.gov.uk", "obr.uk", "ifs.org.uk", "europa.eu", "gov.ie", "instituteforgovernment.org.uk"]


def enabled() -> bool:
    return bool(os.getenv("EXA_API_KEY"))


async def search(client: httpx.AsyncClient, query: str, as_of: date | None, limit: int = 5) -> list[dict]:
    body = {"query": query[:500], "numResults": limit, "includeDomains": DOMAINS, "type": "auto",
            "contents": {"text": {"maxCharacters": 8000}, "highlights": {"numSentences": 4, "highlightsPerUrl": 3}}}
    if as_of:
        body["endPublishedDate"] = f"{as_of.isoformat()}T23:59:59.000Z"
    headers = {"x-api-key": os.environ["EXA_API_KEY"]}
    results = []
    for attempt in range(3):     # a burst of claims hits Exa's rate limit: back off and retry
        try:
            response = await client.post("https://api.exa.ai/search", json=body, headers=headers, timeout=20)
            if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                await asyncio.sleep(1.5 * 2 ** attempt)
                continue
            response.raise_for_status()
            results = response.json().get("results", [])
            break
        except httpx.HTTPStatusError as error:
            logger.info("Exa search failed: HTTP %s %s", error.response.status_code, error.response.text[:160])
            return []
        except (httpx.HTTPError, ValueError, KeyError) as error:
            logger.info("Exa search failed: %s", type(error).__name__)
            return []
    found = []
    for item in results:
        published = str(item.get("publishedDate") or "")[:10]
        # Undated pages may postdate the sitting; a historical check never uses them.
        if as_of and (not published or published > as_of.isoformat()):
            continue
        text = " ".join(" ".join(item.get("highlights") or []).split() + " ".join(str(item.get("text") or "").split()).split())
        if len(text) >= 200:
            found.append({"url": item["url"], "label": str(item.get("title") or item["url"])[:300], "date": published or None, "text": text})
    return found


async def deep_search(client: httpx.AsyncClient, claim: dict) -> list[dict]:
    as_of = session_date(str(claim.get("session") or ""))
    statement = str(claim.get("argument") or claim.get("quote") or "")
    queries = [statement, f"official document or statistics: {statement}", f"evidence against or qualifying: {statement}"]
    groups = await asyncio.gather(*(search(client, query, as_of) for query in queries))
    unique = {}
    for rank in range(max((len(group) for group in groups), default=0)):
        for group in groups:
            if rank < len(group):
                unique.setdefault(group[rank]["url"], group[rank])
    return list(unique.values())
