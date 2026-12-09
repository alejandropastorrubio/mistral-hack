"""UK Parliament Bills API (bills-api.parliament.uk): Bill identity, stage history, prints and amendments.

Probed on 2026-12-08/09:
- `Bills/{id}` has no stage history (only today's `currentStage`). The history is `Bills/{id}/Stages`, paged with
  `Skip`/`Take`; each item's own `id` (the per-Bill stage id) is what the amendment endpoints take, never `stageId`
  (the stage *type*). The house and stage shown for a sitting come from `originatingHouse` and the dated
  `stageSittings`; the live-state fields (`currentHouse`, `currentStage`, `isAct`, `sponsors`) are never used.
- A print is a publication with `publicationType.id == 5`; type 7 is an amendment paper, never a print. Lords
  prints carry `files[]` downloadable from this API host; Commons prints carry only `links[]` to
  `publications.parliament.uk` or `bills.parliament.uk`, which sit behind a bot challenge: they are never fetched
  (the operator uploads them).
- Amendment list items carry `id: 0`; the text comes from `.../Amendments/{amendmentId}` (`amendmentLines`, HTML).
  Amendments carry no date: they are stored raw and gated at read time.

Every request goes through `bounded_get` (own User-Agent per request, no auto-redirect, byte caps, breaker) and only
to this API host.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from collections.abc import Iterable

import httpx

from despatch.factcheck.asof import iso_date

from .http import BILLS_HOST, CAPS, FetchResult, bounded_get

logger = logging.getLogger("despatch.factcheck.statute")

API = f"https://{BILLS_HOST}/api/v1"
HOSTS = (BILLS_HOST,)
CHALLENGED_HOSTS = frozenset({"publications.parliament.uk", "bills.parliament.uk"})
PRINT_TYPE = 5
AMENDMENT_PAPER_TYPE = 7
PAGE = 50
MAX_PAGES = 20
HOUSES = frozenset({"Commons", "Lords"})
_DOWNLOAD = re.compile(r"^/api/v1/Publications/(\d+)/Documents/(\d+)/Download$")
ATTACHED_TYPES = frozenset({"EditBillBody", "DeleteClauseOrSchedule"})
_JSON_ACCEPT = "application/json"


async def _json(client: httpx.AsyncClient, path: str, *, params: dict | None = None, deadline: float | None = None,
                timeout: float = 6.0) -> tuple[object | None, str | None]:
    result = await bounded_get(client, f"{API}{path}", accept=_JSON_ACCEPT, max_bytes=CAPS["bills_json"], hosts=HOSTS,
                               timeout=timeout, params=params, deadline=deadline)
    if result.reason:
        return None, result.reason
    if result.status != 200:
        return None, f"http_{result.status}"
    if "json" not in (result.content_type or ""):
        return None, "content_type"
    try:
        return json.loads(result.body.decode("utf-8")), None
    except (UnicodeDecodeError, ValueError):
        return None, "json"


async def _paged(client, path: str, *, deadline, extra: dict | None = None) -> tuple[list[dict] | None, str | None]:
    """Every page (`Skip`/`Take`) or None: a partial history is never treated as the whole one."""
    items: list[dict] = []
    for page in range(MAX_PAGES):
        data, reason = await _json(client, path, params={**(extra or {}), "Skip": str(page * PAGE), "Take": str(PAGE)},
                                   deadline=deadline)
        if data is None or not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return None, reason or "shape"
        batch = [item for item in data["items"] if isinstance(item, dict)]
        items.extend(batch)
        total = data.get("totalResults")
        if not batch or (isinstance(total, int) and len(items) >= total):
            return items, None
    return None, "too_many_pages"


async def search(client, title: str, *, deadline: float | None = None) -> list[dict] | None:
    """Title search: 8-14 s on the live API, so pre-sitting only (never on the claim path)."""
    data, reason = await _json(client, "/Bills", params={"SearchTerm": title[:200], "Take": "20"}, deadline=deadline,
                               timeout=20.0)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        logger.info("Bills search unavailable (%s)", reason)
        return None
    return [item for item in data["items"] if isinstance(item, dict)]


async def bill(client, bill_id, *, deadline: float | None = None) -> dict | None:
    data, _ = await _json(client, f"/Bills/{int(bill_id)}", deadline=deadline)
    return data if isinstance(data, dict) else None


async def stages(client, bill_id, *, deadline: float | None = None) -> list[dict] | None:
    found, reason = await _paged(client, f"/Bills/{int(bill_id)}/Stages", deadline=deadline)
    if found is None:
        logger.info("Bill %s stage history unavailable (%s)", bill_id, reason)
    return found


async def publications(client, bill_id, *, deadline: float | None = None) -> list[dict] | None:
    data, reason = await _json(client, f"/Bills/{int(bill_id)}/Publications", deadline=deadline)
    if not isinstance(data, dict) or not isinstance(data.get("publications"), list):
        logger.info("Bill %s publications unavailable (%s)", bill_id, reason)
        return None
    return [normalize_publication(pub) for pub in data["publications"] if isinstance(pub, dict) and pub.get("id")]


async def amendments(client, bill_id, stage_id, *, deadline: float | None = None) -> list[dict] | None:
    found, reason = await _paged(client, f"/Bills/{int(bill_id)}/Stages/{int(stage_id)}/Amendments", deadline=deadline)
    if found is None:
        logger.info("Bill %s stage %s amendments unavailable (%s)", bill_id, stage_id, reason)
    return found


async def amendment_detail(client, bill_id, stage_id, amendment_id, *, deadline: float | None = None) -> dict | None:
    if not amendment_id:  # list items carry id=0: the amendment is addressed by amendmentId only
        return None
    data, _ = await _json(client, f"/Bills/{int(bill_id)}/Stages/{int(stage_id)}/Amendments/{int(amendment_id)}",
                          deadline=deadline)
    return data if isinstance(data, dict) else None


async def download(client, file: dict, *, max_bytes: int, deadline: float | None = None) -> FetchResult:
    """A print file, only through this API host's own download URL."""
    match = _DOWNLOAD.match(str(file.get("downloadUrl") or ""))
    if not match:
        return FetchResult(0, reason="untrusted_url")
    accept = {"xml": "application/xml, text/xml", "html": "text/html", "pdf": "application/pdf"}[file_format(file)]
    return await bounded_get(client, f"https://{BILLS_HOST}{match.group(0)}", accept=accept, max_bytes=max_bytes,
                             hosts=HOSTS, timeout=15.0, deadline=deadline)


# ---------------------------------------------------------------------------------------------------------------
# Pure helpers


def normalize_publication(pub: dict) -> dict:
    kind = pub.get("publicationType") if isinstance(pub.get("publicationType"), dict) else {}
    links = [str(link.get("url")) for link in pub.get("links") or [] if isinstance(link, dict) and link.get("url")]
    files = [{key: item.get(key) for key in ("id", "filename", "contentType", "contentLength", "downloadUrl")}
             for item in pub.get("files") or [] if isinstance(item, dict)]
    return {"id": pub.get("id"), "house": pub.get("house"), "type_id": kind.get("id"), "title": pub.get("title"),
            "display_date": pub.get("displayDate"), "links": links, "files": files}


def is_print(pub: dict) -> bool:
    return pub.get("type_id") == PRINT_TYPE


def file_format(file: dict) -> str:
    name = str(file.get("filename") or "").lower()
    kind = str(file.get("contentType") or "").lower()
    if name.endswith(".xml") or "xml" in kind:
        return "xml"
    if name.endswith((".html", ".htm")) or "html" in kind:
        return "html"
    return "pdf"


def downloadable(pub: dict) -> list[dict]:
    """Files of this publication served by the API host itself (never a link to a challenged host)."""
    found = []
    for item in pub.get("files") or []:
        match = _DOWNLOAD.match(str(item.get("downloadUrl") or ""))
        if match and match.group(1) == str(pub.get("id")):
            found.append(item)
    return found


def pick_file(files: Iterable[dict]) -> dict | None:
    """AKN XML first, then HTML, then PDF."""
    order = {"xml": 0, "html": 1, "pdf": 2}
    ranked = sorted(files, key=lambda item: order[file_format(item)])
    return ranked[0] if ranked else None


_PRINT_TITLE = re.compile(
    r"^\s*(?P<number>(?:HL\s+)?Bill\s+\d{1,4})(?:\s*[\u2013\u2014-]\s*[A-Z]{1,3}\b)*\s*(?:\d{4}\s*[\u2013\u2014-]\s*\d{2,4})?"
    r"\s*\((?P<version>as\s[^)]{2,80})\)", re.IGNORECASE)


def print_identity(title: str | None) -> tuple[str, str] | None:
    """(official print number, version) from a print publication title, e.g. ('hl bill 40', 'as amended on report')
    for "HL Bill 40 (as amended on Report)" or ('bill 160', 'as introduced') for "Bill 160 2026-27 (as introduced) -
    xml download". The format suffix ("- pdf", "- xml download") is not part of the identity. None when the title
    carries no official number and version: such a publication is a print group of its own, never merged by date."""
    match = _PRINT_TITLE.match(str(title or ""))
    if not match:
        return None
    number = " ".join(match.group("number").casefold().split())
    version = " ".join(match.group("version").casefold().replace("\u2019", "'").split())
    return number, version


def group_key(pub: dict) -> str:
    """One print can be several publications (pdf, html, xml, large print) of the same house, day, official print
    number and version: those share a group. Same-day publications with another number or version (or no parseable
    one) are distinct groups, so a same-day choice between them is never made by date."""
    house = pub.get("house") or ""
    day = iso_date(pub.get("display_date"), prefix=True) or ""
    identity = print_identity(pub.get("title"))
    if identity is None:
        return f"{house}|{day}|pub-{pub.get('id')}"
    return f"{house}|{day}|{identity[0]}|{identity[1]}"


def group_date(key: str | None) -> str:
    """The display date part of a `group_key` ('' when unknown)."""
    parts = str(key or "").split("|")
    return parts[1] if len(parts) > 1 else ""


def group_house(key: str | None) -> str:
    return str(key or "").split("|")[0]


def sittings(stage: dict) -> list[str]:
    """The stage's valid sitting dates; unknown or unparseable dates are excluded, never guessed."""
    found = []
    for sitting in stage.get("stageSittings") or []:
        when = iso_date((sitting or {}).get("date"), prefix=True) if isinstance(sitting, dict) else None
        if when:
            found.append(when)
    return sorted(found)


def known_stages(items: Iterable[dict]) -> list[dict]:
    """Per-Bill stages with a known house and at least one valid sitting."""
    return [stage for stage in items or [] if isinstance(stage, dict) and stage.get("id")
            and stage.get("house") in HOUSES and sittings(stage)]


def history(items: Iterable[dict], as_of: str) -> list[dict]:
    """Stages with a sitting on or before `as_of`, oldest first, each with only those sittings."""
    found = []
    for stage in known_stages(items):
        dates = [when for when in sittings(stage) if when <= as_of]
        if dates:
            found.append({"id": stage["id"], "house": stage["house"], "description": stage.get("description") or "",
                          "sittings": dates})
    found.sort(key=lambda stage: (stage["sittings"][-1], stage["sittings"][0]))
    return found


def stage_at(items: Iterable[dict], as_of: str) -> tuple[str | None, str | None]:
    """(house, stage) of the latest stage that had sat by `as_of`: history only, never today's `currentStage`."""
    past = history(items, as_of)
    if not past:
        return None, None
    last = past[-1]
    return last["house"], last["description"]


def houses_at(info: dict, items: Iterable[dict], as_of: str) -> set[str]:
    houses = {stage["house"] for stage in history(items, as_of)}
    if info.get("originatingHouse") in HOUSES:
        houses.add(info["originatingHouse"])
    return houses


def house_of(text: str | None) -> str | None:
    value = str(text or "").casefold()
    if "lords" in value:
        return "Lords"
    if "commons" in value:
        return "Commons"
    return None


# Procedural words a speaker log, a briefing or the Annunciator put before a Bill's short title ("Debate on the X
# Bill", "Third reading of the X Bill"): the only leading words ever removed before an exact comparison.
_TITLE_PREFIX = re.compile(
    r"^(?:(?:debate|second\s+reading|third\s+reading|report(?:\s+stage)?|committee(?:\s+stage)?|consideration"
    r"(?:\s+of\s+(?:lords|commons)\s+amendments)?|remaining\s+stages|motion|ping[- ]pong)\s+(?:on|of|to|for)\s+)?"
    r"(?:the\s+)?", re.IGNORECASE)


def strip_title_prefix(title: str | None) -> str:
    return _TITLE_PREFIX.sub("", " ".join(str(title or "").split()), count=1)
_TITLE_SUFFIX = re.compile(r"\s*(?:[:\u2013\u2014-]\s*(?:second reading|committee(?: stage)?|report(?: stage)?|third reading|"
                           r"consideration of (?:lords|commons) amendments|remaining stages|ping[- ]pong)\b.*)$",
                           re.IGNORECASE)


def has_hl_marker(title: str | None) -> bool:
    return bool(re.search(r"\[\s*hl\s*\]", str(title or ""), flags=re.IGNORECASE))


def normalize_title(title: str | None) -> str:
    """Exact-match form: case, whitespace, quotes, a leading "the", the "[HL]" marker and a trailing stage name
    ("...Bill: Second Reading") only. Nothing else is dropped: never the first words of a longer label."""
    value = " ".join(str(title or "").replace("\u2019", "'").split())
    value = _TITLE_SUFFIX.sub("", value)
    value = re.sub(r"\[\s*hl\s*\]", "", value, flags=re.IGNORECASE)
    value = _TITLE_PREFIX.sub("", value.strip())
    return " ".join(value.casefold().split())


def exact_matches(items: Iterable[dict], title: str, *, originating: str | None = None) -> list[dict]:
    """Bills whose `shortTitle` is exactly `title` once both are normalised; with `originating`, only Bills that
    began in that house (plan 2.1: `originatingHouse` must agree when it is known)."""
    wanted = normalize_title(title)
    if not wanted:
        return []
    return [item for item in items or [] if normalize_title(item.get("shortTitle")) == wanted
            and item.get("originatingHouse") in HOUSES and item.get("billId")
            and (originating is None or item.get("originatingHouse") == originating)]


def stage_print_group(stage: dict, prints: Iterable[dict]) -> str | None:
    """The print a stage's amendments were tabled against: the latest print of the stage's house published strictly
    before its first sitting. None when there is no such print, or when two distinct prints (another number or
    version) share that latest day: the amendments are then never attached rather than attached to a guess."""
    dates = sittings(stage)
    if not dates:
        return None
    first = dates[0]
    groups = {group_key(pub) for pub in prints if is_print(pub) and pub.get("house") == stage.get("house")
              and (iso_date(pub.get("display_date"), prefix=True) or "9999") < first}
    if not groups:
        return None
    latest = max(group_date(key) for key in groups)
    same_day = [key for key in groups if group_date(key) == latest]
    return same_day[0] if len(same_day) == 1 else None


def decision_sitting(stage: dict) -> str:
    """The sitting a stage's decisions were taken at: known only when the stage sat once."""
    dates = sittings(stage)
    return dates[0] if len(dates) == 1 else ""


# The Bills API amendment `decision` enum. Only these outcomes are decisive (shown once their sitting precedes the
# claim's day); `NoDecision`, `QuestionProposed` and any value we do not know are stored raw and shown as undecided.
DECISIONS = {
    "Agreed": "agreed to", "Disagreed": "disagreed to", "Negatived": "negatived", "Withdrawn": "withdrawn",
    "WithdrawnBeforeDebate": "withdrawn before debate", "NotMoved": "not moved", "NotCalled": "not called",
    "NotSelected": "not selected", "Preempted": "pre-empted",
}
UNDECIDED = frozenset({"", "NoDecision", "QuestionProposed"})


def decision_label(raw: str | None) -> str | None:
    """A readable label for a decisive outcome, None for an undecided or unknown one."""
    return DECISIONS.get(str(raw or "").strip())


def amendment_target(item: dict) -> str | None:
    """'clause/N' for an amendment that edits or leaves out an existing clause (numeric `clause`, no schedule)."""
    clause = item.get("clause")
    if item.get("amendmentType") not in ATTACHED_TYPES or item.get("schedule") is not None:
        return None
    if isinstance(clause, int) and not isinstance(clause, bool) and clause > 0:
        return f"clause/{clause}"
    return None


_TAG = re.compile(r"<[^>]+>")


def html_text(value: str | None) -> str:
    return " ".join(html.unescape(_TAG.sub("", str(value or ""))).split())


def amendment_text(detail: dict) -> str:
    lines = [html_text(line.get("text")) for line in detail.get("amendmentLines") or []
             if isinstance(line, dict) and not line.get("isImage")]
    return "\n".join(line for line in lines if line)


def printed_text(detail: dict) -> str:
    """The amendment as a paper prints it: each line led by its printed number (`hangingIndentation`, e.g. "“(2A)"),
    which `amendment_text` leaves out. Used only to compare against an amendment paper, never shown."""
    lines = []
    for line in detail.get("amendmentLines") or []:
        if not isinstance(line, dict) or line.get("isImage"):
            continue
        text = " ".join(part for part in (html_text(line.get("hangingIndentation")), html_text(line.get("text")))
                        if part)
        if text:
            lines.append(text)
    return "\n".join(lines)


def amendment_url(bill_id, stage_id, amendment_id, number: str | None) -> str:
    fragment = re.sub(r"[^A-Za-z0-9]+", "-", str(number or amendment_id)).strip("-") or str(amendment_id)
    return f"{API}/Bills/{int(bill_id)}/Stages/{int(stage_id)}/Amendments/{int(amendment_id)}#amendment-{fragment}"


def print_url(file: dict) -> str:
    match = _DOWNLOAD.match(str(file.get("downloadUrl") or ""))
    return f"https://{BILLS_HOST}{match.group(0)}" if match else ""


async def gather_limited(coros, limit: int) -> list:
    semaphore = asyncio.Semaphore(limit)

    async def one(coro):
        async with semaphore:
            return await coro

    return await asyncio.gather(*(one(coro) for coro in coros), return_exceptions=True)
