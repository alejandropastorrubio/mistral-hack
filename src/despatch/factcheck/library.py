"""Primary documents known before each sitting, and Commons divisions, as fast evidence.

The library is keyed by the sitting date (`asof.effective_as_of`, not the session id's prefix). Every
document was public on or before that date, so a check never relies on hindsight.
"""

import asyncio
import inspect
import logging
import re
from datetime import date

import httpx

from .asof import AsOf, coerce_as_of
from .cache import ByteLRU
from .retrieval import STOPWORDS, relevant_excerpt, scoring_tokens

logger = logging.getLogger("despatch.factcheck")
GOV_ASSETS = "https://assets.publishing.service.gov.uk"

LIBRARY = {
    "2019-01-15": [
        {"label": "Draft Withdrawal Agreement (November 2018)", "publisher": "UK Government and European Commission", "date": "2018-11-25",
         "url": GOV_ASSETS + "/government/uploads/system/uploads/attachment_data/file/759019/25_November_Agreement_on_the_withdrawal_of_the_United_Kingdom_of_Great_Britain_and_Northern_Ireland_from_the_European_Union_and_the_European_Atomic_Energy_Community.pdf"},
        {"label": "Political Declaration on the future relationship (November 2018)", "publisher": "UK Government and European Commission", "date": "2018-11-25",
         "url": GOV_ASSETS + "/government/uploads/system/uploads/attachment_data/file/759021/25_November_Political_Declaration_setting_out_the_framework_for_the_future_relationship_between_the_European_Union_and_the_United_Kingdom__.pdf"},
        {"label": "Explainer for the Withdrawal Agreement", "publisher": "UK Government", "date": "2018-11-14",
         "url": GOV_ASSETS + "/media/5bfa866840f0b637d4ff1c24/14_November_Explainer_for_the_agreement_on_the_withdrawal_of_the_United_Kingdom_of_Great_Britain_and_Northern_Ireland_from_the_European_Union.pdf"},
        {"label": "The Belfast (Good Friday) Agreement", "publisher": "UK and Irish Governments", "date": "1998-04-10",
         "url": GOV_ASSETS + "/media/619500728fa8f5037d67b678/The_Belfast_Agreement_An_Agreement_Reached_at_the_Multi-Party_Talks_on_Northern_Ireland.pdf"},
        {"label": "PM statement to the House of Commons, 14 January 2019", "publisher": "Prime Minister's Office", "date": "2019-01-14",
         "url": "https://www.gov.uk/government/speeches/pm-statement-in-the-house-of-commons-14-january-2018"},
        {"label": "European Union (Withdrawal) Act 2018, section 13", "publisher": "legislation.gov.uk", "date": "2018-06-26",
         "url": "https://www.legislation.gov.uk/ukpga/2018/16/section/13/enacted"},
    ],
    "2016-02-22": [
        {"label": "The best of both worlds: the UK's special status in a reformed EU (includes the European Council decision of 18-19 February 2016)",
         "publisher": "HM Government", "date": "2016-02-22",
         "url": GOV_ASSETS + "/media/5a75c1dd40f0b6488c78eb82/54284_EU_Series_No1_Web_Accessible.pdf"},
        {"label": "European Union Referendum Act 2015", "publisher": "legislation.gov.uk", "date": "2015-12-17",
         "url": "https://www.legislation.gov.uk/ukpga/2015/36/enacted"},
    ],
}

# Bounded: a document evicted here is simply fetched again through `document()` on its next use.
_documents: ByteLRU = ByteLRU(max_bytes=16 * 2**20)
_loading: dict[str, asyncio.Task] = {}
# Treaties and white papers run past the 400k-character cap on ordinary web pages; a sitting's primary text is kept whole.
MAX_DOCUMENT_CHARS = 2_000_000


def _accepts_max_chars(fetch) -> bool:
    try:
        parameters = inspect.signature(fetch).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "max_chars" or p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)


def library_for(session: str | dict | None, as_of: AsOf | str | None = None) -> list[dict]:
    """The sitting's documents, by cutoff date. `session` may be a session id (legacy) or the claim itself."""
    claim = session if isinstance(session, dict) else {"session": session}
    return LIBRARY.get(coerce_as_of(as_of, claim).date or "", [])


async def preload(client: httpx.AsyncClient, fetch) -> None:
    """Download every library document once, in the background."""
    entries = [entry for entries in LIBRARY.values() for entry in entries]
    await asyncio.gather(*(document(client, fetch, entry) for entry in entries), return_exceptions=True)
    logger.info("Source library ready: %d/%d documents", len(_documents), len(entries))


async def document(client: httpx.AsyncClient, fetch, entry: dict) -> dict | None:
    url = entry["url"]
    cached = _documents.get(url)
    if cached is not None:
        return cached
    task = _loading.get(url)
    if task is None:
        candidate = {"url": url, "label": entry["label"]}
        # A plain `fetch(client, candidate)` (as test doubles are) keeps its own cap.
        pending = fetch(client, candidate, max_chars=MAX_DOCUMENT_CHARS) if _accepts_max_chars(fetch) else fetch(client, candidate)
        task = _loading[url] = asyncio.create_task(pending)
    try:
        source = await asyncio.shield(task)
    except Exception:
        source = None
    if source:
        loaded = {**entry, "text": source["text"], "primary": True}
        _documents[url] = loaded
        _loading.pop(url, None)  # the document now lives (bounded) in _documents; a later miss refetches
        return loaded
    _loading.pop(url, None)  # allow a retry on the next claim
    return None


def _score(text: str, claim: dict) -> int:
    question = " ".join(str(claim.get(key) or "") for key in ("argument", "quote"))
    terms = scoring_tokens(question) - STOPWORDS
    chunk_tokens = scoring_tokens(text)
    return sum(3 if token[0].isdigit() else 1 for token in terms & chunk_tokens)


async def library_evidence(client: httpx.AsyncClient, fetch, claim: dict, limit: int = 3,
                           as_of: AsOf | str | None = None) -> list[dict]:
    """The most relevant passages of this sitting's primary documents."""
    loaded = await asyncio.gather(*(document(client, fetch, entry) for entry in library_for(claim, as_of)))
    ranked = []
    for doc in filter(None, loaded):
        excerpt = relevant_excerpt(doc["text"], claim, width=1400, maximum=3)
        ranked.append((_score(excerpt, claim), {**doc, "text": excerpt}))
    ranked.sort(key=lambda item: -item[0])
    return [doc for score, doc in ranked[:limit] if score > 0]


VOTE_WORDS = re.compile(r"\b(vot(?:e|ed|es|ing)|division|majority|MPs|Members|Ayes|Noes|second reading|third reading)\b", re.IGNORECASE)
NAMED = re.compile(r"\b((?:[A-Z][A-Za-z()]*\s+){0,6}(?:Bill|Act|Agreement|Declaration|Motion|Article\s+50))\b")


def division_terms(claim: dict) -> list[str]:
    text = " ".join(str(claim.get(key) or "") for key in ("argument", "quote"))
    terms = [match.strip() for match in NAMED.findall(text)]
    if re.search(r"article\s*50", text, re.IGNORECASE):
        terms.append("European Union (Notification of Withdrawal)")
    if re.search(r"withdrawal agreement|meaningful vote|the deal", text, re.IGNORECASE):
        terms.append("European Union (Withdrawal)")
    if re.search(r"referendum", text, re.IGNORECASE):
        terms.append("Referendum")
    return list(dict.fromkeys(term for term in terms if len(term) > 4))[:3]


async def divisions(client: httpx.AsyncClient, claim: dict, as_of: AsOf | str | None = None) -> list[dict]:
    """Commons divisions named by a claim about a vote, held on or before the sitting."""
    text = " ".join(str(claim.get(key) or "") for key in ("argument", "quote"))
    if not VOTE_WORDS.search(text):
        return []
    found_date = coerce_as_of(as_of, claim).date
    as_of = date.fromisoformat(found_date) if found_date else None
    terms = division_terms(claim)
    if not terms:
        return []

    async def query(term: str) -> list[dict]:
        params = {"queryParameters.searchTerm": term, "queryParameters.take": 8}
        if as_of:
            params["queryParameters.endDate"] = as_of.isoformat()
        try:
            response = await client.get("https://commonsvotes-api.parliament.uk/data/divisions.json/search", params=params, timeout=8)
            response.raise_for_status()
            return response.json() if isinstance(response.json(), list) else []
        except (httpx.HTTPError, ValueError) as error:
            logger.info("Commons divisions search failed: %s", type(error).__name__)
            return []

    found = {}
    for group in await asyncio.gather(*(query(term) for term in terms)):
        for item in group:
            try:
                when = date.fromisoformat(str(item.get("Date", ""))[:10])
            except ValueError:
                continue
            if as_of and when > as_of:
                continue
            division_id = item.get("DivisionId")
            found.setdefault(division_id, {
                "url": f"https://votes.parliament.uk/Votes/Commons/Division/{division_id}",
                "label": f"Commons division: {item.get('Title')}", "publisher": "UK Parliament", "date": when.isoformat(), "primary": True,
                "text": f"Division {item.get('Number')} on {when.strftime('%d %B %Y')}: {item.get('Title')}. Ayes {item.get('AyeCount')}, Noes {item.get('NoCount')}.",
            })
    return list(found.values())[:6]
