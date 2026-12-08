"""Fast source discovery against GOV.UK's public search API."""

import asyncio
import logging
import json
import re
from datetime import date
from urllib.parse import quote

import httpx

from despatch.text import is_cjk, tokens as text_tokens

from .asof import AsOf, coerce_as_of

logger = logging.getLogger("despatch.factcheck")
STOPWORDS = {"a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is", "of", "on", "or", "that", "the", "their", "to", "was", "will", "with"}
GENERIC_NAMES = {"opposition", "government", "working", "welfare", "prime", "minister"}
# Context kinds whose model-written `term` (never its `explanation`) may seed a search query.
SEARCH_CONTEXT_KINDS = frozenset({"law", "bill", "decree", "report", "policy", "programme", "institution"})
_ASCII_TERM = re.compile(r"[a-z]{4,}|\d[\d,\.]*")
_CJK_INTER_SPACE = re.compile(
    r"(?<=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef])\s+"
    r"(?=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef])"
)


def scoring_tokens(text: str) -> set[str]:
    """Script-aware tokens for excerpt and document scoring.

    Preserves exact English/ASCII scoring ([a-z]{4,} and decimal/comma numbers) while
    adding CJK bigrams (via despatch.text.tokens, collapsing inter-character PDF spaces
    between CJK characters) and non-ASCII Unicode words (>= 4 letters) for ru/es/zh.
    """
    found = set(_ASCII_TERM.findall(text.lower()))
    if text.isascii():
        return found
    prepared = _CJK_INTER_SPACE.sub("", text) if is_cjk(text) else text
    for tok in text_tokens(prepared):
        if is_cjk(tok):
            found.add(tok)
        elif len(tok) >= 4 and tok.isalpha() and not tok.isascii():
            found.add(tok)
    return found


def query_terms(claim: dict) -> list[str]:
    queries = []
    for note in claim.get("context") or []:
        if isinstance(note, dict) and note.get("kind") in SEARCH_CONTEXT_KINDS:
            term = str(note.get("term") or "").strip()
            if 2 <= len(term) <= 100:
                queries.append(term)
    argument = str(claim.get("argument") or "")
    for match in re.findall(r"\b(?:[A-Z][a-z]+\s+){0,3}[A-Z][a-z]+\b", argument):
        if match.lower() not in STOPWORDS | GENERIC_NAMES and len(match) > 3:
            queries.append(match)
    for phrase in ("working age welfare", "disabled children", "welfare spending"):
        if phrase in argument.lower().replace("-", " "):
            queries.append(phrase)
    topic = str(claim.get("topic") or "").strip()
    words = [word for word in re.findall(r"[A-Za-z]+", argument.lower()) if len(word) > 3 and word not in STOPWORDS]
    if topic and words:
        queries.append(topic + " " + " ".join(word for word in words[:3] if word != topic.lower()))
    if topic:
        queries.append(topic)
    return list(dict.fromkeys(query.strip() for query in queries if query.strip()))[:4]


def session_date(session: str) -> date | None:
    """Deprecated: the session-id prefix only. Use `asof.effective_as_of`, which prefers the sitting's own date."""
    try:
        return date.fromisoformat(session[:10])
    except (ValueError, TypeError):
        return None


def _cutoff(claim: dict, as_of: AsOf | str | None) -> date | None:
    found = coerce_as_of(as_of, claim).date
    return date.fromisoformat(found) if found else None


def relevant_excerpt(text: str, claim: dict, width: int = 1600, maximum: int = 3) -> str:
    """Select overlapping literal passages; omitted text is never treated as evidence of absence."""
    if len(text) <= width * maximum:
        return text
    question = " ".join(str(claim.get(key) or "") for key in ("argument", "quote", "topic"))
    terms = scoring_tokens(question) - STOPWORDS
    windows = []
    step = width - 200 if width > 200 else max(1, width - width // 4)
    for start in range(0, len(text), step):
        chunk = text[start:start + width]
        chunk_tokens = scoring_tokens(chunk)
        score = sum(3 if token[0].isdigit() else 1 for token in terms & chunk_tokens)
        windows.append((score, start, chunk))
    best = sorted(sorted(windows, key=lambda item: (-item[0], item[1]))[:maximum], key=lambda item: item[1])
    # Selected windows that overlap or touch become one span, so contiguous source text never gains a "[...]" seam
    # (a verbatim quote crossing a window boundary must still match).
    spans: list[list[int]] = []
    for _, start, chunk in best:
        end = start + len(chunk)
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    return " [...] ".join(text[start:end] for start, end in spans)


async def gov_search(client: httpx.AsyncClient, claim: dict, as_of: AsOf | str | None = None) -> list[dict]:
    as_of = _cutoff(claim, as_of)
    words = {word.lower() for word in re.findall(r"[A-Za-z]{4,}", str(claim.get("argument") or "")) if word.lower() not in STOPWORDS | GENERIC_NAMES}

    async def query(text: str) -> list[dict]:
        try:
            response = await client.get("https://www.gov.uk/api/search.json", params={"q": text, "count": 8}, timeout=5)
            response.raise_for_status()
            results = []
            for item in response.json().get("results", []):
                path = item.get("link") or ""
                timestamp = item.get("public_timestamp") or ""
                if not isinstance(path, str) or not path.startswith("/government/") or path.startswith("//"):
                    continue
                try:
                    updated = date.fromisoformat(timestamp[:10])
                except (ValueError, TypeError):
                    continue
                if as_of and updated > as_of:
                    continue
                title = str(item.get("title") or path)
                description = str(item.get("description") or "")
                matched = words & set(re.findall(r"[a-z]{4,}", (title + " " + description).lower()))
                results.append({"url": "https://www.gov.uk" + quote(path, safe="/%-._~"), "label": title[:300], "score": len(matched), "date": updated.isoformat()})
            return results
        except (httpx.HTTPError, ValueError, TypeError) as error:
            logger.info("GOV.UK search failed: %s", type(error).__name__)
            return []

    results = await asyncio.gather(*(query(term) for term in query_terms(claim)))
    unique = {}
    for rank in range(8):
        for group in results:
            if rank >= len(group):
                continue
            candidate = group[rank]
            unique.setdefault(candidate["url"], candidate)
    ranked = sorted(unique.values(), key=lambda candidate: -candidate["score"])
    return [{"url": candidate["url"], "label": candidate["label"], "publisher": "GOV.UK", "date": candidate["date"]} for candidate in ranked]


async def parliament_votes(client: httpx.AsyncClient, claim: dict, as_of: AsOf | str | None = None) -> dict | None:
    argument = str(claim.get("argument") or "")
    member_id = claim.get("target_member_id")
    if member_id is None and re.search(r"\bI\s+voted\b", str(claim.get("quote") or ""), re.IGNORECASE):
        member_id = claim.get("member_id")
    if not re.search(r"\b(vot(?:e|ed|es|ing)|division|ballot)\b", argument, re.IGNORECASE) or not isinstance(member_id, int) or member_id <= 0:
        return None
    params = {"memberId": member_id, "take": 3, "searchTerm": str(claim.get("topic") or "")[:100]}
    as_of = _cutoff(claim, as_of)
    if as_of:
        params["endDate"] = as_of.isoformat()
    try:
        response = await client.get("https://commonsvotes-api.parliament.uk/data/divisions.json/membervoting", params=params, timeout=8)
        response.raise_for_status()
        records = response.json()
        if not isinstance(records, list):
            return None
        selected = []
        for item in records[:3]:
            division = item.get("PublishedDivision") or {}
            if item.get("MemberId") != member_id:
                continue
            try:
                division_date = date.fromisoformat(division.get("Date", "")[:10])
            except (ValueError, TypeError):
                continue
            if as_of and division_date > as_of:
                continue
            selected.append({"MemberId": member_id, "MemberVotedAye": item.get("MemberVotedAye"), "MemberVotedNo": item.get("MemberVotedNo"), "MemberWasTeller": item.get("MemberWasTeller"), "DivisionId": division.get("DivisionId"), "Date": division.get("Date"), "Title": division.get("Title"), "FriendlyDescription": division.get("FriendlyDescription")})
        if not selected:
            return None
        return {"url": str(response.url), "label": "UK Parliament Commons Votes API: member voting", "text": json.dumps(selected, ensure_ascii=False)}
    except (httpx.HTTPError, ValueError, TypeError) as error:
        logger.info("Commons Votes lookup failed: %s", type(error).__name__)
        return None
