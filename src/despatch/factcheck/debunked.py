"""E3 · Already debunked? Earlier fact-checks of the same claim, from ClaimReview and Full Fact.

- Google Fact Check Tools (`claims:search`, ClaimReview from fact-checkers worldwide) when GOOGLE_FACTCHECK_API_KEY
  is set; there is no key in this environment yet, so it is tested on a response shaped like the documented API.
- Full Fact: its site search is a client-side Google widget with no API, so we search fullfact.org through Exa
  (EXA_API_KEY), restricted to articles published on or before the sitting.

Only the claim, rating, publisher, date and URL are kept, never article bodies. A match needs real overlap with our
claim (shared content words, a shared figure counts double); `corrected` is true when the earlier verdict says
false, misleading, wrong or similar, which the dashboard shows as "Already corrected on <date>".
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import date

import httpx

from .retrieval import STOPWORDS, session_date

logger = logging.getLogger("despatch.factcheck")
GOOGLE = "https://factchecktools.googleapis.com/v1alpha1/claims:search"
CORRECTED = re.compile(r"\b(false|incorrect|not correct|isn'?t correct|wrong|misleading|not true|isn'?t true|untrue|exaggerat\w*|"
                       r"overstat\w*|no evidence|inaccurate|distort\w*|pants on fire|mostly false|half true|missing context|out of context|"
                       r"falso|enga[ñn]oso|bulo)\b", re.IGNORECASE)
MIN_SIMILARITY = float(os.getenv("DESPATCH_DEBUNKED_MIN_SIMILARITY", "0.34"))


def enabled() -> bool:
    return os.getenv("DESPATCH_DEBUNKED", "1") == "1" and bool(os.getenv("GOOGLE_FACTCHECK_API_KEY") or os.getenv("EXA_API_KEY"))


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}|\d[\d,.]*", str(text or "").lower().replace(",", "")) if w not in STOPWORDS}


def similarity(ours: str, theirs: str) -> float:
    """Share of their claim's content words we also use; a shared figure counts double."""
    a, b = _terms(ours), _terms(theirs)
    if not a or not b:
        return 0.0
    shared = a & b
    weight = sum(2 if w[0].isdigit() else 1 for w in shared)
    total = sum(2 if w[0].isdigit() else 1 for w in b)
    return round(weight / total, 3)


def strong(ours: str, theirs: str) -> bool:
    """Enough overlap to say the earlier check was of *this* claim, not just the same topic: at least three shared
    content words, or a shared figure and two words. Only then may a negative rating become "Already corrected"
    (on 50 labelled claims, 2-word overlaps put a check of the opposite claim on a true statement)."""
    shared = _terms(ours) & _terms(theirs)
    figures = sum(w[0].isdigit() for w in shared)
    return len(shared) >= 3 or (figures >= 1 and len(shared) >= 2)


def claim_text(claim: dict) -> str:
    return str(claim.get("argument") or claim.get("quote") or "")


def parse_google(data: dict, ours: str, as_of: date | None) -> list[dict]:
    out = []
    for item in data.get("claims") or []:
        for review in item.get("claimReview") or []:
            day = str(review.get("reviewDate") or item.get("claimDate") or "")[:10] or None
            if as_of and day and day > as_of.isoformat():
                continue
            rating = str(review.get("textualRating") or "")
            sim = similarity(ours, item.get("text") or review.get("title") or "")
            if sim < MIN_SIMILARITY or not review.get("url"):
                continue
            publisher = (review.get("publisher") or {}).get("name") or (review.get("publisher") or {}).get("site") or "Fact-checker"
            out.append({"source": "claimreview", "publisher": publisher, "url": review["url"], "date": day, "rating": rating[:80],
                        "claim": str(item.get("text") or "")[:300], "similarity": sim,
                        "corrected": bool(CORRECTED.search(rating)) and strong(ours, item.get("text") or review.get("title") or "")})
    return out


async def google(client: httpx.AsyncClient, claim: dict) -> list[dict]:
    key = os.getenv("GOOGLE_FACTCHECK_API_KEY")
    if not key:
        return []
    ours = claim_text(claim)
    res = await client.get(GOOGLE, params={"query": ours[:300], "languageCode": "en", "pageSize": 10, "key": key}, timeout=8)
    res.raise_for_status()
    return parse_google(res.json(), ours, session_date(str(claim.get("session") or "")))


BYLINE = re.compile(r"^(#|>|By [^•]+•|\d{1,2} \w+ \d{4}\b|Full Fact\b|.*[–-] Full Fact$)")
PAIR = re.compile(r"##\s*What was claimed\s*(.+?)\s*##\s*Our verdict\s*(.+?)(?=\s*(?:##|>|$))", re.S)


def claim_pairs(text: str) -> list[tuple[str, str]]:
    """Full Fact's "What was claimed" / "Our verdict" boxes (an article can check several claims)."""
    return [(" ".join(a.split()), " ".join(b.split())) for a, b in PAIR.findall(str(text or ""))]


def verdict_line(text: str) -> str:
    """The sentence of a Full Fact article that gives its finding (it comes in the first paragraphs)."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip() and not BYLINE.match(line.strip())]
    head = " ".join(" ".join(lines).split())[:1600]
    sentences = re.split(r"(?<=[.!?])\s+", head)
    for s in sentences:
        if CORRECTED.search(s) or re.search(r"\b(is true|is correct|is right|depends on|according to one measure|broadly right)\b", s, re.I):
            return s[:240]
    return (sentences[2] if len(sentences) > 2 else head)[:240]


def parse_exa_fullfact(data: dict, ours: str, as_of: date | None) -> list[dict]:
    out = []
    for item in data.get("results") or []:
        url = str(item.get("url") or "")
        if not re.match(r"https://(www\.)?fullfact\.org/", url):
            continue
        day = str(item.get("publishedDate") or "")[:10] or None
        if as_of and (not day or day > as_of.isoformat()):
            continue
        title = re.sub(r"\s*[–-]\s*Full Fact\s*$", "", str(item.get("title") or ""))
        # the boxed claim that best matches ours, else the headline and the article's opening finding
        options = [(claimed, verdict) for claimed, verdict in claim_pairs(item.get("text"))] or [(title, verdict_line(item.get("text")))]
        claimed, rating = max(options, key=lambda o: similarity(ours, o[0]))
        sim = max(similarity(ours, claimed), similarity(ours, title))
        if sim < MIN_SIMILARITY:
            continue
        out.append({"source": "fullfact", "publisher": "Full Fact", "url": url, "date": day, "rating": rating[:240], "claim": claimed[:300],
                    "similarity": sim, "corrected": bool(CORRECTED.search(rating)) and strong(ours, claimed)})
    return out


async def fullfact(client: httpx.AsyncClient, claim: dict) -> list[dict]:
    key = os.getenv("EXA_API_KEY")
    if not key:
        return []
    ours = claim_text(claim)
    as_of = session_date(str(claim.get("session") or ""))
    body = {"query": ours[:400], "numResults": 3, "includeDomains": ["fullfact.org"], "type": "auto", "contents": {"text": {"maxCharacters": 2000}}}
    if as_of:
        body["endPublishedDate"] = f"{as_of.isoformat()}T23:59:59.000Z"
    res = await client.post("https://api.exa.ai/search", json=body, headers={"x-api-key": key}, timeout=12)
    res.raise_for_status()
    return parse_exa_fullfact(res.json(), ours, as_of)


async def already_checked(client: httpx.AsyncClient, claim: dict, limit: int = 3) -> list[dict]:
    """Earlier fact-checks of this claim, best match first."""
    if not enabled() or not claim_text(claim):
        return []

    async def safe(name, coro):
        try:
            return await coro
        except Exception as error:      # noqa: BLE001
            logger.info("%s lookup failed: %s", name, type(error).__name__)
            return []
    groups = await asyncio.gather(safe("ClaimReview", google(client, claim)), safe("Full Fact", fullfact(client, claim)))
    found = {m["url"]: m for group in groups for m in group}
    return sorted(found.values(), key=lambda m: (-m["similarity"], m["date"] or ""))[:limit]
