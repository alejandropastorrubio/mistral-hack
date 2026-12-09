"""Pre-sitting Bill warm-up (plan 2.1-2.3): resolve the sitting's Bills, index the latest admissible print clause by
clause, and store raw amendment observations, all into the SQLite index the worker reads.

Never on the claim path: `Runtime.start` spawns `preload_session` (90 s budget) and the worker may only *schedule*
`ensure` in the background. One preload per session across processes (the SQLite lease). Auto bindings are written
to `session_bill` only, never to the session's config. Every request goes through `bounded_get` (our own UA, the
Bills API host only); Commons prints reachable only on challenged hosts are never fetched: `needs_upload`.

Nothing here blocks the event loop: every SQLite read or write and every operator-file read runs in a thread.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import threading
import weakref
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from despatch.factcheck.asof import AsOf, effective_as_of, iso_date

from . import akn, bills, index, intake, papers
from .http import CAPS
from .slots import run_parse

logger = logging.getLogger("despatch.factcheck.statute")

ENABLED = os.getenv("DESPATCH_BILL_PRELOAD", "1") == "1"
BUDGET_S = 90.0
MAX_DETAILS = 250
DETAIL_CONCURRENCY = 4
MAX_PRINT_TRIES = 3        # per house: newest admissible print group first, older ones only if its AKN postdates
PAPERS_PER_STAGE = 2       # amendment papers downloaded per mid-stage replay stage (newest numbered papers first)
PAPERS_PER_BILL = 4        # ... and per Bill per preload (bytes too), all within the preload's 90 s budget
PAPER_BYTES_PER_BILL = 3 * 1024 * 1024
ENSURE_EVERY_S = 60.0      # in-process throttle: the claim path never schedules more often than this per session
BUSINESS_WAIT_S = 120.0    # a business line waits at most this long for a running preload's lease
PUBLISHER = "UK Parliament Bills"
_FEED_TITLE = re.compile(r"(.+? Bill(?: \[HL\])?)(?::| -|$)", re.IGNORECASE)
_STAGE_WORDS = re.compile(r"\b(Second Reading|Committee|Report|Third Reading|Consideration of Lords Amendments)\b",
                          re.IGNORECASE)
_tasks: set[asyncio.Task] = set()
_ensured: dict[str, float] = {}
_print_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()   # loop -> {print_id: Lock}


def enabled() -> bool:
    return ENABLED


# ---------------------------------------------------------------------------------------------------------------
# Candidate sources (pure, or SQLite / file reads: call from a thread)


def _house(cfg) -> str | None:
    return bills.house_of(getattr(cfg, "house", None))


def _tz(cfg) -> str:
    country = str(getattr(cfg, "country", "uk") or "uk").lower()
    return getattr(cfg, "timezone", None) or index.DEFAULT_TZ.get(country, "Europe/London")


def manual_entries(cfg) -> list[dict]:
    country = str(getattr(cfg, "country", "uk") or "uk").lower()
    found = []
    for entry in getattr(cfg, "bills", ()) or ():
        if not isinstance(entry, dict):
            continue
        jurisdiction = str(entry.get("jurisdiction") or country).lower()
        if jurisdiction != country or not (entry.get("bill_id") or entry.get("title")):
            continue
        found.append({**entry, "jurisdiction": jurisdiction})
    return found


def entry_via(entry: dict) -> str:
    """The binding origin of a config entry: an explicit Desk binding is `manual`, one created by an upload `upload`."""
    origins = {part.strip() for part in str(entry.get("via") or "").split(",") if part.strip()}
    return "upload" if origins == {"upload"} else "manual"


def _titles_in(text: str) -> list[str]:
    from .cite import uk_titles

    found = []
    for title in uk_titles(str(text or "")):
        if title.instrument == "bill":
            found.append(bills.strip_title_prefix(title.title))
    return found


def text_titles(cfg) -> list[str]:
    """Source 5: Bill titles named in the briefing, question or title (cheap regex)."""
    found: list[str] = []
    for field in ("title", "question", "briefing"):
        for title in _titles_in(getattr(cfg, field, None) or ""):
            if bills.normalize_title(title) not in {bills.normalize_title(item) for item in found}:
                found.append(title)
    return found


def feed_titles(feed=None, business: str | None = None) -> list[tuple[str, str | None]]:
    """Sources 3-4: agenda items of the speaker log and the Annunciator business line, with their stage words."""
    labels = []
    for entry in getattr(feed, "entries", None) or []:
        if getattr(entry, "kind", None) == "item":
            labels.append(re.sub(r"^Debate - ", "", str(entry.label or "")))
    if business:
        labels.append(str(business))
    found: list[tuple[str, str | None]] = []
    for label in labels:
        match = _FEED_TITLE.match(" ".join(label.split()))
        if not match:
            continue
        title = match.group(1).strip()
        if title.isupper():   # the Annunciator shouts: "CIVIL AVIATION ... BILL [HL]"
            title = re.sub(r"\[Hl\]", "[HL]", title.title())
        stage = _STAGE_WORDS.search(label)
        if bills.normalize_title(title) not in {bills.normalize_title(item) for item, _ in found}:
            found.append((title, stage.group(1) if stage else None))
    return found


_operator_lock = threading.Lock()
_operator_cache: dict[str, tuple[tuple, list[dict]]] = {}


def operator_file_entries(path: Path | None = None) -> list[dict]:
    """The validated ES operator file, re-read only when its size or modification time changes (it may be 10 MB)."""
    source = Path(path or intake.ES_OPERATOR_FILE)
    try:
        info = source.stat()
    except OSError:
        return []
    stamp = (info.st_mtime_ns, info.st_size)
    with _operator_lock:
        cached = _operator_cache.get(str(source))
        if cached and cached[0] == stamp:
            return cached[1]
    entries = intake.load_operator_file(source)
    with _operator_lock:
        _operator_cache[str(source)] = (stamp, entries)
    return entries


def operator_entries(cfg, entries: list[dict] | None = None) -> list[dict]:
    """ES operator-file Bills that apply to this sitting: named by session id, bound manually, or named verbatim in
    the sitting's title, question or briefing. An entry listing `sessions` applies to those sittings only."""
    if str(getattr(cfg, "country", "") or "").lower() != "es":
        return []
    entries = operator_file_entries() if entries is None else entries
    manual = {index.bill_key("es", item.get("bill_id"), item.get("title")) for item in manual_entries(cfg)}
    manual_titles = {bills.normalize_title(item.get("title")) for item in manual_entries(cfg) if item.get("title")}
    texts = " ".join(" ".join(str(getattr(cfg, field, None) or "").split())
                     for field in ("title", "question", "briefing")).casefold()
    chosen = []
    for entry in entries:
        key = index.bill_key("es", entry.get("bill_id"), entry.get("title"))
        sessions = entry.get("sessions")
        if sessions is not None:
            if cfg.id in sessions:
                chosen.append(entry)
            continue
        if key in manual or bills.normalize_title(entry.get("title")) in manual_titles \
                or " ".join(entry["title"].split()).casefold() in texts:
            chosen.append(entry)
    return chosen


def plan(cfg, feed=None, business: str | None = None, *, allow_feed: bool = True) -> dict:
    """Every candidate source for one sitting (SQLite and operator-file reads: run it in a thread)."""
    return {"manual": manual_entries(cfg), "known": index.session_bills(cfg.id), "text": text_titles(cfg),
            "feed": feed_titles(feed, business) if allow_feed else [], "operator": operator_entries(cfg)}


def has_sources(cfg, feed=None, business=None, *, allow_feed: bool = True) -> bool:
    return any(plan(cfg, feed, business, allow_feed=allow_feed).values())


def live_today(cfg) -> bool:
    """A live sitting happening today in its own timezone: the only case where today's agenda (the Annunciator) may
    name its Bills. A replay never reads the present-day agenda."""
    if not getattr(cfg, "live", False):
        return False
    day = effective_as_of(None, cfg).date
    try:
        today = datetime.now(ZoneInfo(_tz(cfg))).date().isoformat()
    except Exception:  # noqa: BLE001
        return False
    return bool(day) and day == today


# ---------------------------------------------------------------------------------------------------------------
# UK resolution and indexing


async def resolve_uk_title(client, title: str, as_of: str, house: str | None, *, deadline: float | None):
    """((bill_id, info, stages), "ok") for the single Bill whose short title is exactly `title` (normalised), which
    began in the house the title or the sitting names (plan 2.1: an "[HL]" title began in the Lords, otherwise the
    sitting's house when known) and which had sat in the sitting's house by `as_of`; else (None, reason). Never uses
    currentHouse, currentStage, isAct or sponsors."""
    found = await bills.search(client, title, deadline=deadline)
    if found is None:
        return None, "search_unavailable"
    originating = "Lords" if bills.has_hl_marker(title) else house
    survivors = []
    for item in bills.exact_matches(found, title, originating=originating):
        stage_rows = await bills.stages(client, item["billId"], deadline=deadline)
        if stage_rows is None:
            continue
        if not bills.history(stage_rows, as_of):
            continue
        if house and house not in bills.houses_at(item, stage_rows, as_of):
            continue   # not (yet) before the sitting's house on that day
        survivors.append((item["billId"], item, stage_rows))
    if len(survivors) != 1:
        return None, "ambiguous" if survivors else "no_match"
    return survivors[0], "ok"


def _parse_bytes(raw: bytes, fmt: str, cancel: threading.Event) -> akn.BillPrint:
    if fmt == "xml":
        return akn.extract(raw, max_bytes=CAPS["akn"])
    suffix = {"html": ".html", "pdf": ".pdf"}[fmt]
    with tempfile.TemporaryDirectory(prefix="despatch-bill-") as folder:
        path = Path(folder) / f"print{suffix}"
        path.write_bytes(raw)
        return intake.parse_file(path, "html" if fmt == "html" else "pdf", "uk", cancel)


def admissible_prints(pubs: list[dict], as_of: AsOf, *, session: str, bound: str | None = None) -> list[dict]:
    """Print publications admissible on `as_of` by their dates (an AKN FRBR date is checked after download)."""
    found = []
    for pub in pubs:
        if not bills.is_print(pub):
            continue
        pseudo = {"source": "api", "format": "", "display_date": pub.get("display_date"),
                  "first_seen_utc": pub.get("first_seen_utc"), "scope_session": ""}
        if index.print_admitted(pseudo, as_of, session=session, bound=bound):
            found.append(pub)
    return found


def _print_lock(print_id: str) -> asyncio.Lock:
    locks = _print_locks.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(print_id, asyncio.Lock())


async def _index_group(client, key: str, bill_id, title: str, group: list[dict], as_of: AsOf, *, session: str,
                       bound: str | None, deadline: float | None) -> tuple[str, str | None]:
    """Download, parse and store one print group (once per process even when two sittings warm the same Bill).
    Returns (outcome, print_id): ok | future (its own AKN date is after `as_of`) | needs_upload | unavailable |
    unparseable."""
    files = [file for pub in group for file in bills.downloadable(pub)]
    chosen = bills.pick_file(files)
    if chosen is None:
        return "needs_upload", None
    pub = next(pub for pub in group if chosen in bills.downloadable(pub))
    print_id = f"api:{bill_id}:{pub['id']}:{chosen.get('id')}"
    async with _print_lock(print_id):
        existing = await asyncio.to_thread(index.has_print, print_id)
        if not existing:
            fmt = bills.file_format(chosen)
            result = await bills.download(client, chosen, max_bytes=CAPS["akn"] if fmt == "xml" else intake.MAX_BYTES,
                                          deadline=deadline)
            if result.reason or result.status != 200:
                logger.info("Bill %s print %s unavailable (%s)", bill_id, print_id, result.reason or result.status)
                return "unavailable", None
            try:
                parsed = await run_parse(_parse_bytes, result.body, fmt)
            except (akn.AknError, intake.IntakeError, ValueError) as error:
                logger.info("Bill %s print %s unparseable (%s)", bill_id, print_id, type(error).__name__)
                return "unparseable", None
            base = bills.print_url(chosen)
            provisions = intake.provision_rows(parsed, base, PUBLISHER)
            row = {
                "print_id": print_id, "bill_key": key, "jurisdiction": "uk", "house": pub.get("house"),
                "label": pub.get("title") or "", "scope_session": "", "source": "api",
                "format": "akn" if fmt == "xml" else fmt, "publication_id": str(pub["id"]),
                "document_id": str(chosen.get("id")), "group_key": bills.group_key(pub),
                "display_date": iso_date(pub.get("display_date"), prefix=True), "frbr_date": parsed.frbr_date,
                "published_on": None, "url": base, "title": parsed.title or title,
                "first_seen_utc": pub.get("first_seen_utc"),
            }
            await asyncio.to_thread(index.store_print, row, provisions)
    stored = await asyncio.to_thread(index.read, lambda conn: conn.execute(
        "SELECT * FROM print WHERE print_id=?", (print_id,)).fetchone())
    if stored is not None and not index.print_admitted(dict(stored), as_of, session=session, bound=bound):
        return "future", print_id   # its own (AKN) date is after the sitting: stored raw, never admitted
    return "ok", print_id


async def index_uk_bill(client, cfg, bill_id, stage_rows: list[dict], as_of: AsOf, *, deadline: float | None,
                        title: str, source: str, short_title: str | None = None) -> dict:
    """Publications, the latest admissible print of each house and its amendments for one UK Bill. Returns its
    status row (decided by the same read-time selection the claim path uses)."""
    key = index.bill_key("uk", bill_id)
    pubs = await bills.publications(client, bill_id, deadline=deadline)
    house, stage = bills.stage_at(stage_rows, as_of.date) if as_of.date else (None, None)
    row = {"key": key, "title": title, "house": house, "stage": stage, "source": source, "print_id": None,
           "status": "no_print", "detail": {"bill_id": str(bill_id)}}
    if pubs is None:
        row["status"] = "unavailable"
        return row
    await asyncio.to_thread(index.record_publications, key, pubs)
    observed = {str(item["publication_id"]): item for item in await asyncio.to_thread(index.publications, key)}
    for pub in pubs:
        pub["first_seen_utc"] = (observed.get(str(pub["id"])) or {}).get("first_seen_utc")
    await asyncio.to_thread(link_manual_prints, key)
    bound = index.sitting_end_utc(as_of, _tz(cfg)) if as_of.live else None
    candidates = admissible_prints(pubs, as_of, session=cfg.id, bound=bound)
    by_house: dict[str, dict[str, list[dict]]] = {}
    for pub in candidates:
        by_house.setdefault(pub.get("house") or "", {}).setdefault(bills.group_key(pub), []).append(pub)
    failures = []
    for groups in by_house.values():
        ordered = sorted(groups, key=bills.group_date, reverse=True)
        tries = 0
        for number, group in enumerate(ordered):
            day = bills.group_date(group)
            if sum(1 for other in ordered if bills.group_date(other) == day) > 1:
                break   # two distinct prints of one house on one day: never chosen between by date
            outcome, _ = await _index_group(client, key, bill_id, title, groups[group], as_of, session=cfg.id,
                                            bound=bound, deadline=deadline)
            if outcome == "future":
                tries += 1
                if tries < MAX_PRINT_TRIES:
                    continue   # its own date is after the sitting: the previous print is the one in force
            if outcome in {"unavailable", "unparseable"}:
                failures.append(outcome)
            break
    refs = await asyncio.to_thread(index.read, lambda conn: {r["ref"] for r in conn.execute(
        "SELECT DISTINCT p.ref FROM provision p JOIN print r ON p.print_id=r.print_id WHERE r.bill_key=? AND "
        "r.source='api'", (key,))}, set())
    if refs and (deadline is None or asyncio.get_running_loop().time() < deadline):
        await index_amendments(client, bill_id, stage_rows, pubs, refs, as_of, deadline=deadline,
                               short_title=short_title)
    selected = await asyncio.to_thread(index.lookup, cfg.id, key, [], as_of, want_amendments=False, tz=_tz(cfg),
                                       house=_house(cfg))
    _apply_selection(row, selected, failures)
    return row


def _apply_selection(row: dict, selected: dict, failures: list[str] | None = None) -> None:
    chosen = selected.get("print")
    if chosen is not None:
        row.update(print_id=chosen["print_id"], status="resolved")
    elif selected.get("reason") in {"latest_print_not_indexed", "ambiguous_print"}:
        row["status"] = "needs_upload"
        row["detail"]["needs_upload"] = selected.get("needs") or []
        row["detail"]["reason"] = selected["reason"]
    elif failures:
        row["status"] = failures[0]
    else:
        row["status"] = "no_print"


async def index_amendments(client, bill_id, stage_rows, pubs, refs: set[str], as_of: AsOf, *, deadline,
                           short_title: str | None = None) -> int:
    """Raw amendment observations for every stage with a sitting, against clauses we hold. Nothing stripped.

    The amendment-paper rule (plan 1.3) needs explicit paper membership, which the Bills API does not offer as
    structured data: on a replay of a Lords stage that has not finished sitting by `as_of`, `prove_paper_membership`
    reads a few of the stage's own amendment papers and records a `paper_date` only for an explicit, verified entry.
    It is never inferred from a paper's title, stage or date."""
    stored = 0
    details_left = MAX_DETAILS
    budget = {"papers": PAPERS_PER_BILL, "bytes": PAPER_BYTES_PER_BILL}
    for stage in bills.known_stages(stage_rows):
        group = bills.stage_print_group(stage, pubs)
        if not group:
            continue  # no single print the stage's amendments could have been tabled against: never attached
        listed = await bills.amendments(client, bill_id, stage["id"], deadline=deadline)
        if not listed:
            continue
        targets = [(item, bills.amendment_target(item)) for item in listed]
        targets = [(item, target) for item, target in targets if target in refs and item.get("amendmentId")]
        targets = targets[:details_left]
        details_left -= len(targets)
        details = await bills.gather_limited([bills.amendment_detail(client, bill_id, stage["id"], item["amendmentId"],
                                                                     deadline=deadline) for item, _ in targets],
                                             DETAIL_CONCURRENCY)
        dates = bills.sittings(stage)
        rows, printed = [], {}
        for (item, target), detail in zip(targets, details):
            text = bills.amendment_text(detail) if isinstance(detail, dict) else ""
            if not text:
                continue
            printed[str(item["amendmentId"])] = bills.printed_text(detail)
            number = str(item.get("marshalledListText") or "").strip() or None
            rows.append({
                "bill_id": str(bill_id), "amendment_id": str(item["amendmentId"]), "observed_as_of": as_of.date or "",
                "stage_id": str(stage["id"]), "target_ref": target, "text": text[:20_000],
                "url": bills.amendment_url(bill_id, stage["id"], item["amendmentId"], number), "number": number,
                "house": stage.get("house"), "stage_label": stage.get("description") or "",
                "stage_last_sitting": dates[-1], "decision": str(item.get("decision") or ""),
                "decision_sitting_date": bills.decision_sitting(stage), "print_group": group,
            })
        if rows:
            await asyncio.to_thread(index.store_amendments, rows)
            stored += len(rows)
            if needs_paper_proof(stage, as_of):
                try:
                    await prove_paper_membership(client, stage, stage_rows, pubs, listed, rows, printed, as_of,
                                                 short_title=short_title, deadline=deadline, budget=budget)
                except Exception as error:  # noqa: BLE001 - no proof (fail closed); the rest of the preload goes on
                    logger.info("Bill %s amendment papers skipped (%s)", bill_id, type(error).__name__)
        if details_left <= 0:
            break
    return stored


def needs_paper_proof(stage: dict, as_of: AsOf) -> bool:
    """Only a replay of a Lords stage still sitting after `as_of` needs a paper (a finished stage is admitted by its
    last sitting, a live sitting by our own observation; Commons papers are behind a bot challenge)."""
    dates = bills.sittings(stage)
    return bool(as_of.date and not as_of.live and stage.get("house") == "Lords" and dates and dates[-1] > as_of.date)


def paper_candidates(stage: dict, stage_rows: list[dict], pubs: list[dict], group: str, as_of: AsOf) -> list[dict]:
    """The stage's own Lords amendment papers a replay may read, newest first, at most `PAPERS_PER_STAGE`.

    Selection only (membership is always proven from the paper's text): a Lords type-7 publication with a PDF on the
    API host, dated after the previous Lords stage's last sitting, not before the print the stage amends, and on or
    before both `as_of` and the stage's last sitting. Running lists print no amendment numbers, so they are skipped."""
    dates = bills.sittings(stage)
    first, last = dates[0], dates[-1]
    earlier = [bills.sittings(other)[-1] for other in bills.known_stages(stage_rows)
               if other.get("house") == "Lords" and bills.sittings(other)[-1] < first]
    after = max(earlier) if earlier else ""
    low = bills.group_date(group)
    found = []
    for pub in pubs:
        day = iso_date(pub.get("display_date"), prefix=True)
        if pub.get("type_id") != bills.AMENDMENT_PAPER_TYPE or pub.get("house") != "Lords" or not day:
            continue
        if not (day > after and (not low or day >= low) and day <= as_of.date and day <= last):
            continue
        if "running list" in " ".join(str(pub.get("title") or "").casefold().split()):
            continue
        files = [file for file in bills.downloadable(pub) if bills.file_format(file) == "pdf"]
        sized = [file for file in files if int(file.get("contentLength") or 0) <= papers.MAX_BYTES]
        if sized:
            found.append({"pub": pub, "file": sized[0], "day": day})
    found.sort(key=lambda item: (item["day"], str(item["pub"].get("id"))), reverse=True)
    return found[:PAPERS_PER_STAGE]


async def _paper(client, candidate: dict, *, deadline, budget: dict) -> papers.Paper | None:
    file = candidate["file"]
    key = f"{candidate['pub'].get('id')}:{file.get('id')}"
    hit, paper = papers.cached(key)
    if hit:
        return paper
    size = int(file.get("contentLength") or papers.MAX_BYTES)
    if budget["papers"] <= 0 or budget["bytes"] < size:
        return None
    budget["papers"] -= 1
    result = await bills.download(client, file, max_bytes=papers.MAX_BYTES, deadline=deadline)
    if result.reason or result.status != 200:
        logger.info("Amendment paper %s unavailable (%s)", key, result.reason or result.status)
        return None   # transient: not remembered, a later preload may try again
    budget["bytes"] -= len(result.body)
    try:
        paper = await run_parse(papers.parse, result.body)
    except papers.PaperError as error:
        logger.info("Amendment paper %s unreadable (%s)", key, error)
        paper = None
    papers.remember(key, paper)
    return paper


async def prove_paper_membership(client, stage: dict, stage_rows: list[dict], pubs: list[dict], listed: list[dict],
                                 rows: list[dict], printed: dict[str, str], as_of: AsOf, *, short_title: str | None,
                                 deadline, budget: dict) -> int:
    """Record a `paper_date` for each stored observation of this stage that one of the stage's own Lords amendment
    papers explicitly lists (`papers.member`), dated by that paper (the later of its API and printed dates, never
    after `as_of`). Observations already proven (kept across a refresh) download nothing. Returns proofs recorded."""
    kind = papers.stage_kind(stage.get("description"))
    group = rows[0].get("print_group") or ""
    parts = group.split("|")
    print_number = parts[2] if len(parts) == 4 else None
    if not kind or not print_number or not short_title:
        return 0
    numbers: dict[str, int] = {}
    for item in listed:
        number = str(item.get("marshalledListText") or "").strip()
        if number:
            numbers[number] = numbers.get(number, 0) + 1
    by_id = {str(item.get("amendmentId")): item for item in listed}
    proven = await asyncio.to_thread(index.read, lambda conn: {
        row["amendment_id"] for row in conn.execute(
            "SELECT amendment_id FROM amendment WHERE bill_id=? AND observed_as_of=? AND stage_id=? AND paper_date!=''",
            (rows[0]["bill_id"], as_of.date, str(stage["id"])))}, set())
    wanted = [row for row in rows if row["amendment_id"] not in proven and numbers.get(row.get("number") or "") == 1]
    if not wanted:
        return 0
    recorded = 0
    for candidate in paper_candidates(stage, stage_rows, pubs, group, as_of):
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            break
        paper = await _paper(client, candidate, deadline=deadline, budget=budget)
        if paper is None or bills.normalize_title(paper.title) != bills.normalize_title(short_title):
            continue
        day = max(candidate["day"], paper.printed_date)
        if day > as_of.date:
            continue
        proofs = []
        for row in wanted:
            item = by_id.get(row["amendment_id"]) or {}
            where = tuple(item.get(name) for name in ("clause", "pageNumber", "lineNumber"))
            if not all(isinstance(value, int) and not isinstance(value, bool) for value in where):
                continue
            if papers.member(paper, number=row.get("number"), text=printed.get(row["amendment_id"]), where=where,
                             print_number=print_number, stage=kind):
                proofs.append({**row, "paper_date": day})
        if proofs:
            recorded += await asyncio.to_thread(index.record_paper_membership, proofs)
            done = {proof["amendment_id"] for proof in proofs}
            wanted = [row for row in wanted if row["amendment_id"] not in done]
        if not wanted:
            break
    return recorded


def link_manual_prints(key: str) -> int:
    """A manual print the operator did not bind explicitly joins an observed print group only when its official URL
    is a link of exactly one group (`binding='url'`). Never inferred from titles or dates; an explicit binding (the
    operator picked the publication on the Desk) is never changed here."""
    groups: dict[str, set[str]] = {}
    for pub in index.publications(key):
        if bills.is_print(pub):
            for link in pub.get("links") or []:
                groups.setdefault(link, set()).add(bills.group_key({**pub, "id": pub.get("publication_id")}))
    changed = 0
    for row in index.prints_for(key):
        if row.get("source") != "manual" or row.get("binding") in {"explicit", "label"}:
            continue
        found = groups.get(row.get("url") or "", set())
        group = next(iter(found)) if len(found) == 1 else ""
        if group != (row.get("group_key") or ""):
            with index.write() as conn:
                conn.execute("UPDATE print SET group_key=?, binding=? WHERE print_id=?",
                             (group, "url" if group else "", row["print_id"]))
            changed += 1
    if changed:
        index.lru.clear()
    return changed


# ---------------------------------------------------------------------------------------------------------------
# ES operator file


def index_operator_entry(cfg, entry: dict) -> dict:
    """One operator-file Bill, stored for this sitting only (two sittings binding the same Bill key never see each
    other's operator entries)."""
    key = index.bill_key("es", entry.get("bill_id"), entry.get("title"))
    print_id = intake.operator_print_id(key, entry, session=cfg.id)
    if not index.has_print(print_id):
        rows = intake.provision_rows(entry["print"], entry["canonical_url"], intake.PUBLISHER["es"])
        for row in rows:
            row["flags"]["provenance"] = "operator_file"
        index.store_print({
            "print_id": print_id, "bill_key": key, "jurisdiction": "es", "house": entry.get("house"),
            "label": entry["print_label"], "scope_session": cfg.id, "source": "operator_file",
            "format": "operator_file", "published_on": entry["published_on"], "url": entry["canonical_url"],
            "title": entry["title"],
        }, rows)
    return {"key": key, "title": entry["title"], "house": entry.get("house"), "stage": None, "source": "auto",
            "print_id": print_id, "status": "resolved", "detail": {"bill_id": entry.get("bill_id"),
                                                                   "provenance": "operator_file"}}


def _es_manual_row(cfg, entry: dict, as_of: AsOf) -> dict:
    key = index.bill_key("es", entry.get("bill_id"), entry.get("title"))
    row = {"key": key, "title": entry.get("title") or f"Bill {entry.get('bill_id')}", "house": entry.get("house"),
           "stage": entry.get("stage"), "source": "manual", "via": entry_via(entry), "print_id": None,
           "status": "needs_upload", "detail": {}}
    selected = index.lookup(cfg.id, key, [], as_of, want_amendments=False, tz=_tz(cfg), house=_house(cfg))
    if selected.get("print") is not None:   # a print of THIS Bill, never any print of the sitting
        row.update(status="resolved", print_id=selected["print"]["print_id"])
    return row


# ---------------------------------------------------------------------------------------------------------------
# Entry points


async def preload_session(cfg, feed=None, client: httpx.AsyncClient | None = None, *, budget_s: float = BUDGET_S,
                          business: str | None = None, allow_search: bool = True, allow_feed: bool = True,
                          recent_s: float | None = None) -> dict:
    """Warm the index for one sitting. A no-op (no SQLite writes) when nothing names a Bill. Never raises except
    cancellation; returns `status(cfg)`. Nothing here runs SQLite or file I/O on the event loop."""
    try:
        sources = await asyncio.to_thread(plan, cfg, feed, business, allow_feed=allow_feed)
    except Exception as error:  # noqa: BLE001 - a locked or unreadable index degrades to "no Bill evidence"
        logger.info("%s: Bill sources unavailable (%s)", getattr(cfg, "id", "?"), type(error).__name__)
        return idle_status()
    if client is None or not any(sources.values()):
        return await asyncio.to_thread(status, cfg)
    owner = index.new_owner()
    try:
        taken = await asyncio.to_thread(index.acquire_lease, cfg.id, owner, recent_s=recent_s)
    except Exception as error:  # noqa: BLE001
        logger.info("%s: Bill preload lease unavailable (%s)", cfg.id, type(error).__name__)
        return await asyncio.to_thread(status, cfg)
    if not taken:
        return await asyncio.to_thread(status, cfg)
    state, rows = "partial", []
    try:
        async with asyncio.timeout(budget_s):
            rows = await _preload(cfg, sources, client, budget_s=budget_s, allow_search=allow_search)
        state = "partial" if any(row["status"] in {"unavailable", "unparseable"} for row in rows) else "done"
    except TimeoutError:
        logger.info("%s: Bill preload budget (%.0fs) spent; partial index kept", cfg.id, budget_s)
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(index.release_lease, cfg.id, owner, "partial", {"reason": "cancelled"}))
        raise
    except Exception as error:  # noqa: BLE001
        logger.warning("%s: Bill preload failed (%s)", cfg.id, type(error).__name__)
    await asyncio.to_thread(index.release_lease, cfg.id, owner, state, {"bills": len(rows)})
    index.lru.clear()
    return await asyncio.to_thread(status, cfg)


async def _preload(cfg, sources: dict, client, *, budget_s, allow_search) -> list[dict]:
    as_of = effective_as_of(None, cfg)
    if not as_of.date:
        return []
    country = str(getattr(cfg, "country", "uk") or "uk").lower()
    deadline = asyncio.get_running_loop().time() + budget_s
    rows: list[dict] = []
    seen: set[str] = set()

    async def done(row: dict) -> None:
        seen.add(row["key"])
        rows.append(row)
        await asyncio.to_thread(
            index.upsert_session_bill, cfg.id, row["key"], title=row["title"], source=row["source"],
            status=row["status"], jurisdiction=country, house=row.get("house"), stage=row.get("stage"),
            print_id=row.get("print_id"), detail=row.get("detail"),
            via=row.get("via") or ("auto" if row["source"] == "auto" else "manual"))

    if country == "es":
        for entry in sources["operator"]:
            await done(await asyncio.to_thread(index_operator_entry, cfg, entry))
        for entry in sources["manual"]:
            key = index.bill_key("es", entry.get("bill_id"), entry.get("title"))
            if key not in seen:
                await done(await asyncio.to_thread(_es_manual_row, cfg, entry, as_of))
        return rows
    if country != "uk":
        return rows
    house = _house(cfg)
    known: dict[str, tuple] = {}  # bill_id -> (title, source, via)
    titles: list[tuple[str, str, str]] = []
    for entry in sources["manual"]:
        if entry.get("bill_id"):
            known[str(entry["bill_id"])] = (entry.get("title") or "", "manual", entry_via(entry))
        else:
            titles.append((entry["title"], "manual", entry_via(entry)))
    for row in sources["known"]:
        bill_id = (row.get("detail") or {}).get("bill_id")
        if row["bill_key"].startswith("bill:uk:") and ":title:" not in row["bill_key"] and bill_id:
            known.setdefault(str(bill_id), (row.get("title") or "", row.get("source") or "auto",
                                            "auto" if row.get("source") == "auto" else "manual"))
    titles.extend((title, "auto", "auto") for title, _ in sources["feed"])
    titles.extend((title, "auto", "auto") for title in sources["text"])
    for title, source, via in titles:
        if any(bills.normalize_title(title) == bills.normalize_title(name) for name, _, _ in known.values()):
            continue
        if not allow_search:
            continue
        resolved, reason = await resolve_uk_title(client, title, as_of.date, house, deadline=deadline)
        if resolved is None:
            key = index.bill_key("uk", None, title)
            if key not in seen:
                await done({"key": key, "title": title, "house": None, "stage": None, "source": source, "via": via,
                            "print_id": None, "status": "unresolved", "detail": {"reason": reason}})
            continue
        bill_id, info, stage_rows = resolved
        known[str(bill_id)] = (info.get("shortTitle") or title, source, via)
        row = await index_uk_bill(client, cfg, bill_id, stage_rows, as_of, deadline=deadline,
                                  title=info.get("shortTitle") or title, source=source,
                                  short_title=info.get("shortTitle"))
        row["via"] = via
        if source == "manual":
            row["detail"]["title_binding"] = title   # the config entry this id resolves
        await done(row)
    for bill_id, (title, source, via) in known.items():
        if index.bill_key("uk", bill_id) in seen:
            continue
        info = await bills.bill(client, bill_id, deadline=deadline)
        stage_rows = await bills.stages(client, bill_id, deadline=deadline)
        name = title or (info or {}).get("shortTitle") or f"Bill {bill_id}"
        if info is None or stage_rows is None:
            await done({"key": index.bill_key("uk", bill_id), "title": name, "house": None, "stage": None,
                        "source": source, "via": via, "print_id": None, "status": "unavailable",
                        "detail": {"bill_id": str(bill_id)}})
            continue
        row = await index_uk_bill(client, cfg, bill_id, stage_rows, as_of, deadline=deadline, title=name,
                                  source=source, short_title=info.get("shortTitle"))
        row["via"] = via
        await done(row)
    return rows


def idle_status() -> dict:
    return {"state": "idle", "resolved": [], "unresolved": [], "needs_upload": [], "provisions": 0}


def status(cfg) -> dict:
    """What `/live/prepare` reports (SQLite reads: call it in a thread): for each bound Bill, the print the claim
    path would actually select at the sitting's cutoff, or the publication the operator must upload. Never Bill
    text, never metadata dated after the cutoff."""
    if isinstance(cfg, str):
        from despatch.live.sessions import all_sessions

        cfg = all_sessions().get(cfg)
        if cfg is None:
            return idle_status()
    session = cfg.id
    rows = index.session_bills(session)
    held = index.lease(session) or {}
    out = idle_status()
    out["state"] = held.get("state") or ("ready" if rows else "idle")
    as_of = effective_as_of(None, cfg)
    selected_ids: list[str] = []
    for row in rows:
        detail = row.get("detail") or {}
        item = {"title": row.get("title"), "bill_id": detail.get("bill_id"), "house": row.get("house"),
                "stage": row.get("stage"), "source": row.get("source")}
        if row.get("status") in {"unresolved", "unavailable"} and not detail.get("bill_id") \
                and row["bill_key"].startswith("bill:uk:title:"):
            out["unresolved"].append({**item, "reason": row.get("status")})
            continue
        selected = index.lookup(session, row["bill_key"], [], as_of, want_amendments=False, tz=_tz(cfg),
                                house=_house(cfg)) if as_of.date else {"print": None, "reason": "no_cutoff"}
        chosen = selected.get("print")
        if chosen is not None:
            selected_ids.append(chosen["print_id"])
            out["resolved"].append({**item, "print_label": chosen.get("label") or None,
                                    "print_date": index._date(chosen.get("published_on") or chosen.get("display_date")),
                                    "provisions": int(chosen.get("provisions") or 0)})
        elif selected.get("reason") in {"latest_print_not_indexed", "ambiguous_print"} or (
                row.get("status") == "needs_upload" and selected.get("reason") == "no_admissible_print"):
            choices = [need for need in selected.get("needs") or []
                       if not need.get("display_date") or not as_of.date or need["display_date"] <= _skew(as_of)]
            first = choices[0] if choices else {}
            out["needs_upload"].append({**item, "reason": selected.get("reason"), "url": first.get("url"),
                                        "display_date": first.get("display_date"), "house": first.get("house") or
                                        item["house"], "publication_id": first.get("publication_id"),
                                        "choices": choices})
        else:
            reason = row.get("status") if row.get("status") not in {"resolved", "loading"} else "no_print"
            out["unresolved"].append({**item, "reason": reason})
    out["provisions"] = sum(item["provisions"] for item in out["resolved"])
    out["as_of"] = as_of.date
    return out


def _skew(as_of: AsOf) -> str:
    from datetime import date, timedelta

    return (date.fromisoformat(as_of.date) + timedelta(days=1 if as_of.live else 0)).isoformat()


def ensure(cfg, client: httpx.AsyncClient | None) -> asyncio.Task | None:
    """Schedule (never await) a warm-up for a sitting the claim path found without Bill evidence: manual bindings
    (with an id or by title only), bindings already known and Bills named in the sitting's text. Title resolution
    happens only inside this detached warm-up. No SQLite, file or network I/O runs here: the task does it in threads,
    under the cross-process lease and its recent-run window."""
    if not ENABLED or client is None or cfg is None or not getattr(cfg, "id", None):
        return None
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        return None
    if any(getattr(task, "despatch_session", None) == cfg.id and not task.done() for task in _tasks):
        return None
    last = _ensured.get(cfg.id)
    if last is not None and running.time() - last < ENSURE_EVERY_S:
        return None
    _ensured[cfg.id] = running.time()
    task = running.create_task(preload_session(cfg, None, client, allow_search=True, allow_feed=False,
                                               recent_s=index.RECENT_PRELOAD_S))
    task.despatch_session = cfg.id
    _tasks.add(task)
    task.add_done_callback(_finished)
    return task


def _finished(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.info("Bill warm-up failed (%s)", type(task.exception()).__name__)


async def follow_business(cfg, feed, client: httpx.AsyncClient | None, business: str | None) -> dict | None:
    """A live sitting's Annunciator business line named a Bill: warm it (title search allowed, it is a warm-up).
    Only for a live sitting happening today; a replay never reads the present-day agenda. Waits (bounded) for a
    preload already holding the session's lease, so a Bill announced mid-sitting is not skipped."""
    if not ENABLED or client is None or not business or not live_today(cfg) or not feed_titles(None, business):
        return None
    loop = asyncio.get_running_loop()
    until = loop.time() + BUSINESS_WAIT_S
    while True:
        held = await asyncio.to_thread(index.lease, cfg.id)
        busy = bool(held and held.get("state") == "loading" and (held.get("expires_utc") or "") > index.now_utc())
        if not busy or loop.time() >= until:
            break
        await asyncio.sleep(2.0)
    return await preload_session(cfg, feed, client, business=business)
