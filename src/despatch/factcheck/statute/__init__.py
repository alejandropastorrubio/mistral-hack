"""Clause-exact, point-in-time legal evidence for live fact-checks (plan pillar 1).

`legal_evidence()` turns citations located verbatim in what the speaker said into at most three provision texts as
they stood on the sitting date, from legislation.gov.uk (CLML) and the BOE consolidated API. Everything is bounded by
one hard live budget, fails closed to "no legal evidence" (the existing retrieval path is untouched), and returns
items whose legal metadata lives in the evidence item, never in model output.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx

from despatch.factcheck.asof import AsOf, coerce_as_of
from despatch.factcheck.cache import ByteLRU

from . import bill_evidence, boe, index, uk_legislation
from .cite import CitationRef, refs_for_claim

logger = logging.getLogger("despatch.factcheck.statute")

ENABLED = os.getenv("DESPATCH_STATUTE", "1") == "1"
LIVE_BUDGET_S = float(os.getenv("DESPATCH_STATUTE_LIVE_BUDGET_S", "4"))
CACHE_MB = float(os.getenv("DESPATCH_STATUTE_CACHE_MB", "8"))
MAX_ITEMS = 3
MAX_ITEM_CHARS = 8_000
MAX_TOTAL_CHARS = 20_000
SEED_PATH = Path(__file__).with_name("uk_acts.json")

# Per-process hot set of resolved provisions, keyed by (connector, instrument, full cited path, as_passed, as_of):
# the label and pinpoint of an item depend on the whole cited path, so two pinpoints never share an entry.
hot = ByteLRU(max_bytes=int(CACHE_MB * 2**20), ttl_s=3600)
_seed: dict[str, tuple[str, int, int]] | None = None
# (type, year, number) -> the section number of the instrument's interpretation provision, verified by the seed
# builder against its heading. A title-only claim about a definition is looked up only through this table.
_interpretation: dict[tuple[str, int, int], str] | None = None
# (type, year, number) -> the section on the Act's commencement (seed builder constant). Only ever read as optional
# neighbouring context, and only when the section's heading on the sitting date still names commencement.
_commencement: dict[tuple[str, int, int], str] | None = None
_DEFINITION = re.compile(r"\b(?:defin(?:es|ed|ition|itions)|means|meaning\s+of|interpret(?:s|ed|ation))\b", re.IGNORECASE)
_INTERPRETATION_HEADING = re.compile(r"\b(?:interpretation|definitions|meaning\s+of)\b", re.IGNORECASE)

__all__ = ["CitationRef", "ENABLED", "LIVE_BUDGET_S", "cap_items", "commencement_table", "drop_current_variants",
           "fetchable", "interpretation_table", "legal_evidence", "refs_for_claim", "resolve_ref", "resolve_uk", "seed_table"]


def _load_seed() -> None:
    global _seed, _interpretation, _commencement
    table: dict[str, tuple[str, int, int]] = {}
    interpretation: dict[tuple[str, int, int], str] = {}
    commencement: dict[tuple[str, int, int], str] = {}
    try:
        payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        for title, doc_type, year, number in payload.get("entries", []):
            table[uk_legislation.normalize_title(title)] = (str(doc_type), int(year), int(number))
        for key, section in (payload.get("interpretation") or {}).items():
            doc_type, year, number = str(key).split("/")
            interpretation[(doc_type, int(year), int(number))] = str(section)
        for key, section in (payload.get("commencement") or {}).items():
            doc_type, year, number = str(key).split("/")
            commencement[(doc_type, int(year), int(number))] = str(section)
    except (OSError, ValueError, TypeError) as error:
        logger.warning("UK statute seed table unavailable: %s", type(error).__name__)
    if _seed is None:
        _seed = table
    if _interpretation is None:
        _interpretation = interpretation
    if _commencement is None:
        _commencement = commencement


def seed_table() -> dict[str, tuple[str, int, int]]:
    """Normalised title -> (type, year, number) from the bundled, generated `uk_acts.json`."""
    if _seed is None:
        _load_seed()
    return _seed


def interpretation_table() -> dict[tuple[str, int, int], str]:
    if _interpretation is None:
        _load_seed()
    return _interpretation


def commencement_table() -> dict[tuple[str, int, int], str]:
    if _commencement is None:
        _load_seed()
    return _commencement


def resolve_uk(ref: CitationRef) -> tuple[str, int, int] | None:
    """(type, year, number) for a UK Act/SI ref: explicit S.I. number or Act chapter first, then the seed table.

    A spoken chapter must agree with the seed entry for the spoken title; a chapter for a title the seed does not know
    is only provisional (`fetch_provision` checks the document's own title against the spoken one)."""
    if ref.instrument == "si" and ref.number and ref.year and (ref.title or "").startswith("S.I. "):
        return ("uksi", int(ref.year), int(ref.number))
    seeded = seed_table().get(uk_legislation.normalize_title(ref.title)) if ref.title else None
    if ref.instrument == "act" and ref.number and ref.year:
        key = ("ukpga", int(ref.year), int(ref.number))
        if seeded and seeded != key:
            logger.info("Statute ref dropped (chapter_mismatch): %r is %s, not c. %s", ref.title[:120], seeded, ref.number)
            return None
        return key
    if ref.instrument in {"act", "si"} and seeded:
        if (ref.year is None or seeded[1] == ref.year) and (ref.instrument == "act") == (seeded[0] in uk_legislation.ACT_TYPES):
            return seeded
    return None


def _definition_ref(ref: CitationRef, claim: dict) -> CitationRef | None:
    """A title-only UK Act ref, on a claim about what the Act defines, becomes its verified interpretation section."""
    if ref.jurisdiction != "uk" or ref.instrument != "act" or ref.path:
        return None
    if not _DEFINITION.search(str(claim.get("quote") or "")):
        return None
    key = resolve_uk(ref)
    section = interpretation_table().get(key) if key else None
    if not section:
        return None
    return dataclasses.replace(ref, path=("section", section), definition=True)


def fetchable(ref: CitationRef, as_of: AsOf) -> bool:
    """Whether a lookup for this ref can possibly yield evidence (so unfetchable refs never take a slot)."""
    if not ref.path:
        return False
    if ref.as_passed and as_of.source == "none":
        return False  # the original text needs a real historical cutoff, never a pack default
    if ref.jurisdiction == "uk":
        return (ref.instrument in {"act", "si"} and uk_legislation.provision_for(ref) is not None
                and resolve_uk(ref) is not None)
    if ref.jurisdiction == "es":
        return ref.instrument in boe.RANGO and bool(ref.number) and boe.block_title(ref.path) is not None
    return False


def _today() -> date:
    """Never request a date after today: the later of UTC's and London's calendar day."""
    utc = datetime.now(ZoneInfo("UTC")).date()
    london = datetime.now(ZoneInfo("Europe/London")).date()
    return max(utc, london)


def _active_bills(session) -> list[dict]:
    bills = getattr(session, "bills", ()) or ()
    return [dict(bill) for bill in bills if isinstance(bill, dict)]


def _spoken_title(ref: CitationRef) -> str:
    return " ".join(str(ref.title or "").casefold().split())


async def _cold_get(key: str, instrument_key: str, as_of: str) -> tuple[bool, dict | None]:
    try:
        return await asyncio.to_thread(index.get_statute, key, instrument_key, as_of)
    except Exception as error:  # noqa: BLE001 - a missing or locked index is a cold miss, never a claim failure
        logger.info("Statute cold read skipped (%s)", type(error).__name__)
        return False, None


MAX_PENDING_WRITES = 16
_writes: set[asyncio.Task] = set()


def _cold_put(key: str, instrument_key: str, as_of: str, item: dict | None, jurisdiction: str) -> None:
    """Write a resolved provision back to SQLite in the background (fire and forget, at most `MAX_PENDING_WRITES`
    pending; beyond that it is skipped). Never awaited by the claim: a slow or locked index can neither delay nor
    cancel the fetch that already succeeded, and it never touches the Bill generation (Bill caches stay warm)."""
    if len(_writes) >= MAX_PENDING_WRITES:
        logger.info("Statute write-back skipped (queue full)")
        return
    try:
        task = asyncio.get_running_loop().create_task(_put(key, instrument_key, as_of, item, jurisdiction))
    except RuntimeError:
        return
    _writes.add(task)
    task.add_done_callback(_writes.discard)


async def _put(key: str, instrument_key: str, as_of: str, item: dict | None, jurisdiction: str) -> None:
    try:
        await asyncio.to_thread(index.put_statute, key, instrument_key, as_of, item, jurisdiction=jurisdiction)
    except Exception as error:  # noqa: BLE001
        logger.info("Statute write-back skipped (%s)", type(error).__name__)


async def _resolve(client: httpx.AsyncClient, ref: CitationRef, as_of: str, deadline: float, resolved: set) -> list[dict]:
    if ref.jurisdiction == "uk":
        key = resolve_uk(ref)
        if key is None or ref.instrument == "bill" or not ref.path:
            return []  # Bill clauses come from the pre-sitting index (PR 3); unknown titles were filtered earlier
        instrument = ("uk", f"{key[0]}/{key[1]}/{key[2]}")
        resolved.add(instrument)
        cache_key = ("uk", key, ref.path, ref.as_passed, as_of)
        if cache_key in hot:
            cached = hot[cache_key]
            if cached:
                resolved.add(("admitted", *instrument))
            return [cached] if cached else []
        # Cold SQLite write-back (shared across processes): exactly this instrument, path, as_passed, date and spoken
        # title; the per-claim safeguards (definition heading, admitted bookkeeping) run again on every hit.
        cold_key = index.statute_key("uk", "/".join(ref.path), int(ref.as_passed), int(ref.definition), _spoken_title(ref))
        hit, cached = await _cold_get(cold_key, instrument[1], as_of)
        if hit and not (cached and ref.definition
                        and not _INTERPRETATION_HEADING.search(cached["text"].split("\n", 1)[0])):
            hot[cache_key] = cached
            if cached:
                resolved.add(("admitted", *instrument))
            return [cached] if cached else []
        outcome = await uk_legislation.fetch_provision(client, ref, key, ref.title or "", as_of, today=_today(),
                                                       deadline=deadline,
                                                       expect_title=None if (ref.title or "").startswith("S.I. ") else ref.title)
        if outcome.kind == "ok" and ref.definition and not _INTERPRETATION_HEADING.search(outcome.item["text"].split("\n", 1)[0]):
            outcome = uk_legislation.ProvisionOutcome("skip", "not_interpretation")
        if outcome.kind in {"ok", "absent"}:
            hot[cache_key] = outcome.item if outcome.kind == "ok" else None
            _cold_put(cold_key, instrument[1], as_of, hot[cache_key], "uk")
        if outcome.kind != "ok":
            logger.info("Statute provision not admitted (%s/%s): %s %s", outcome.kind, outcome.reason, key, ref.path)
            return []
        resolved.add(("admitted", *instrument))
        return [outcome.item]
    if ref.jurisdiction == "es":
        if not ref.path:
            return []
        instruments = [("es", ref.instrument, ref.number)]
        resolved.add(instruments[0])
        cache_key = ("es", ref.instrument, ref.number, ref.path, ref.as_passed, as_of)
        cold_key = index.statute_key("es", "/".join(ref.path), int(ref.as_passed), _spoken_title(ref))
        cold_instrument = f"{ref.instrument}/{ref.number}"
        if cache_key not in hot:
            hit, cached = await _cold_get(cold_key, cold_instrument, as_of)
            if hit:
                hot[cache_key] = cached
        if cache_key in hot:
            cached = hot[cache_key]
            if cached:
                for instrument in (*instruments, ("es_id", cached["legal"]["instrument_key"])):
                    resolved.update({instrument, ("admitted", *instrument)})
            return [cached] if cached else []
        outcome = await boe.fetch_block(client, ref, as_of, deadline=deadline)
        if outcome.norm_id:
            instruments.append(("es_id", outcome.norm_id))
            resolved.add(instruments[-1])
        if outcome.kind in {"ok", "absent"}:
            hot[cache_key] = outcome.item if outcome.kind == "ok" else None
            _cold_put(cold_key, cold_instrument, as_of, hot[cache_key], "es")
        if outcome.kind != "ok":
            logger.info("BOE block not admitted (%s/%s): %s %s", outcome.kind, outcome.reason, ref.number, ref.path)
            return []
        resolved.update(("admitted", *instrument) for instrument in instruments)
        return [outcome.item]
    return []


async def resolve_ref(client: httpx.AsyncClient | None, ref: CitationRef, as_of: AsOf, *, deadline: float) -> list[dict]:
    """One provision as it stood on `as_of` (hot cache, SQLite write-back, then the official API), for the second
    reader's neighbouring context. The same point-in-time gates as `legal_evidence`; `[]` on anything uncertain.
    Never raises except on cancellation."""
    if client is None or not ENABLED or not as_of.date or not fetchable(ref, as_of):
        return []
    try:
        return await _resolve(client, ref, as_of.date, deadline, set())
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - neighbouring context is optional
        logger.info("Neighbouring provision skipped (%s)", type(error).__name__)
        return []


def _slices(item: dict) -> list[dict]:
    """A provision over the per-item cap becomes contiguous subsection slices, each with its own URL fragment. The
    slice holding the cited pinpoint comes first, wherever it sits in the provision."""
    text = item["text"]
    if len(text) <= MAX_ITEM_CHARS:
        return [item]
    chunks: list[tuple[int, str]] = []  # (offset in text, chunk)
    current, current_at, offset = "", 0, 0
    for line in text.split("\n"):
        line_at = offset
        offset += len(line) + 1
        while len(line) > MAX_ITEM_CHARS:  # one enormous subsection: cut on a word boundary
            cut = line.rfind(" ", 0, MAX_ITEM_CHARS)
            cut = cut if cut > 0 else MAX_ITEM_CHARS
            if current:
                chunks.append((current_at, current))
                current = ""
            chunks.append((line_at, line[:cut]))
            rest = line[cut:]
            line_at += cut + (len(rest) - len(rest.lstrip()))
            line = rest.lstrip()
        if not current:
            current, current_at = line, line_at
        elif len(current) + 1 + len(line) > MAX_ITEM_CHARS:
            chunks.append((current_at, current))
            current, current_at = line, line_at
        else:
            current = f"{current}\n{line}"
    if current:
        chunks.append((current_at, current))
    base, _, fragment = item["url"].partition("#")
    found = []
    for number, (_, chunk) in enumerate(chunks, start=1):
        found.append({**item, "url": f"{base}#{fragment}-slice-{number}", "text": chunk,
                      "label": f"{item['label']} [part {number}/{len(chunks)}]"[:300],
                      "legal": {**item["legal"], "slice": number}})
    span = (item.get("legal") or {}).get("pinpoint_span")
    if span:
        cited = next((index for index, (at, chunk) in enumerate(chunks) if at <= span[0] < at + len(chunk) + 1), None)
        if cited:
            found.insert(0, found.pop(cited))
    return found


def cap_items(items: list[dict]) -> list[dict]:
    """≤ 3 items, each ≤ 8,000 characters (slices beyond that), ≤ 20,000 combined, every URL unique.

    Every cited provision gets its leading slice (the one holding the cited pinpoint) before any provision gets a
    second slice, so one long provision never crowds out the others."""
    sliced = [_slices(item) for item in items]
    rounds = [[pieces[0] for pieces in sliced if pieces], [piece for pieces in sliced for piece in pieces[1:]]]
    capped: list[dict] = []
    seen: set[str] = set()
    total = 0
    for piece in (piece for round_ in rounds for piece in round_):
        if len(capped) >= MAX_ITEMS:
            break
        if piece["url"] in seen:
            logger.warning("Duplicate legal evidence URL dropped: %s", piece["url"])
            continue
        if total + len(piece["text"]) > MAX_TOTAL_CHARS:
            continue
        seen.add(piece["url"])
        total += len(piece["text"])
        capped.append(piece)
    assert len({item["url"] for item in capped}) == len(capped)
    return capped


# ---------------------------------------------------------------------------------------------------------------
# Current-text variants of an instrument we resolved point-in-time

_UK_VARIANT = re.compile(r"^/(?:id/)?(ukpga|uksi)/(\d{4})/(\d+)(/.*)?$")
_ELI_ES = re.compile(r"^/eli/es/(l|lo|rdl|rd|rdlg)/(\d{4})/\d{2}/\d{2}/(\d+)(/.*)?$")
_ELI_INSTRUMENT = {"l": "ley", "lo": "lo", "rdl": "rdl", "rd": "rd", "rdlg": "rdleg"}
_HISTORICAL_SEGMENT = re.compile(r"/(enacted|made|(\d{4}-\d{2}-\d{2}))(?:/|$)")


def _current_variant(url: str, resolved: set, as_of: str | None) -> bool:
    """Whether `url` is an undated (current) or post-`as_of` official text of an instrument resolved point-in-time:
    legislation.gov.uk without a version date, a BOE consolidated text (`act.php`, ELI `/con`, the consolidated API)."""
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if host.endswith("legislation.gov.uk"):
        match = _UK_VARIANT.match(parsed.path)
        if not match or ("uk", f"{match.group(1)}/{match.group(2)}/{match.group(3)}") not in resolved:
            return False
        version = _HISTORICAL_SEGMENT.search(match.group(4) or "")
        if version is None:
            return True  # undated: today's text
        return bool(version.group(2) and as_of and version.group(2) > as_of)
    if host.endswith("boe.es"):
        ids = parse_qs(parsed.query).get("id", [])
        if parsed.path.startswith("/buscar/act.php") and any(("es_id", norm) in resolved for norm in ids):
            return True
        api = re.search(r"/legislacion-consolidada/id/(BOE-A-\d{4}-\d+)", parsed.path)
        if api and ("es_id", api.group(1)) in resolved:
            return True
        eli = _ELI_ES.match(parsed.path)
        if eli and "/con" in (eli.group(4) or ""):
            return ("es", _ELI_INSTRUMENT[eli.group(1)], f"{int(eli.group(3))}/{eli.group(2)}") in resolved
    return False


def drop_current_variants(items: list[dict], resolved: set, as_of: AsOf | str | None) -> list[dict]:
    """Remove current/undated official texts of instruments the legal connector handled, so a point-in-time provision
    never sits next to today's wording of the same instrument. Unrelated instruments (and every legal item) stay.

    On a replay every resolved instrument counts (today's text is hindsight even when no provision was admitted, e.g.
    it did not exist yet). On a live sitting only instruments with an admitted provision count, so a lookup that ran
    out of budget still leaves the existing web fallback in place."""
    live = isinstance(as_of, AsOf) and as_of.live
    date_ = as_of.date if isinstance(as_of, AsOf) else as_of
    keys = {key[1:] for key in resolved if key[0] == "admitted"} if live else {key for key in resolved if key[0] != "admitted"}
    if not keys:
        return items
    kept = [item for item in items if item.get("legal") or not _current_variant(item.get("url", ""), keys, date_)]
    if len(kept) != len(items):
        logger.info("Dropped %d current-text variant(s) of point-in-time instruments", len(items) - len(kept))
    return kept


async def legal_evidence(client: httpx.AsyncClient | None, claim: dict, session, as_of: AsOf | str | None, *,
                         turn: str | dict = "", budget_s: float | None = None, pack=None,
                         resolved: set | None = None, bills: str = "official") -> list[dict]:
    """Legal evidence items for a claim, within one hard budget; `[]` whenever anything is uncertain. Never raises
    (except cancellation): the claim path must not depend on this connector.

    `resolved`, when given, collects the instruments the connector identified (even when no provision was admitted),
    for `drop_current_variants`."""
    try:
        return await _legal_evidence(client, claim, session, as_of, turn=turn, budget_s=budget_s, pack=pack,
                                     resolved=resolved if resolved is not None else set(), bills=bills)
    except Exception as error:  # noqa: BLE001 - fail closed to "no legal evidence"
        logger.warning("Legal evidence failed: %s", type(error).__name__)
        return []


async def _legal_evidence(client, claim, session, as_of, *, turn, budget_s, pack, resolved: set, bills: str) -> list[dict]:
    if not ENABLED or not isinstance(claim, dict):
        return []
    jurisdiction = str(getattr(pack, "code", None) or getattr(session, "country", None) or "uk").lower()
    if jurisdiction not in {"uk", "es"}:
        return []
    as_of = coerce_as_of(as_of, claim) if not isinstance(as_of, AsOf) else as_of
    if not as_of.date or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of.date):
        return []
    if isinstance(turn, dict):
        turn = str(turn.get("text") or "")
    refs = []
    if client is not None:
        try:
            candidates = refs_for_claim(claim, session, _active_bills(session), turn=turn, jurisdiction=jurisdiction,
                                        limit=None)
        except Exception as error:  # the parser must never break the claim path
            logger.warning("Citation parse failed: %s", type(error).__name__)
            candidates = []
        for ref in candidates:  # unfetchable refs (Bill clauses, unknown titles, title-only) never take a slot
            ref = _definition_ref(ref, claim) or ref
            if fetchable(ref, as_of):
                refs.append(ref)
            if len(refs) >= MAX_ITEMS:
                break
    budget = LIVE_BUDGET_S if budget_s is None else budget_s
    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget
    tasks = [asyncio.create_task(_resolve(client, ref, as_of.date, deadline, resolved)) for ref in refs]
    bill_task = None
    if bills != "none" and getattr(session, "id", None):
        bill_task = asyncio.create_task(asyncio.to_thread(_bill_items, claim, session, as_of, turn, jurisdiction, bills))
        tasks.append(bill_task)
    if not tasks:
        return []
    try:
        await asyncio.wait(tasks, timeout=budget)
    finally:
        # On the budget, on an error and on cancellation alike: cancel and drain every lookup we spawned, so none
        # outlives the claim (and a half-open breaker probe is always released by its own `finally`).
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.wait(tasks)
    dropped = sum(1 for task in tasks if task.cancelled())
    if dropped:
        logger.info("%s: legal evidence budget (%.1fs) spent; %d lookup(s) dropped", claim.get("id"), budget, dropped)
    statute_items: list[dict] = []
    for task in tasks:
        if task is bill_task or task.cancelled():
            continue
        if task.exception() is not None:
            logger.warning("Legal lookup failed: %s", type(task.exception()).__name__)
            continue
        statute_items.extend(task.result())
    bill_found: list[dict] = []
    if bill_task is not None and not bill_task.cancelled():
        if bill_task.exception() is not None:
            logger.warning("Bill evidence failed: %s", type(bill_task.exception()).__name__)
        else:
            bill_found, needs_warm = bill_task.result()
            if needs_warm and client is not None:
                from . import preload

                preload.ensure(session, client)  # scheduled in the background, never awaited here
    return cap_items(order_legal(statute_items, bill_found))


def order_legal(statute_items: list[dict], bill_found: list[dict]) -> list[dict]:
    """Exact Bill clauses and cited statute provisions first; then amendments and heading matches (plan 2.4)."""
    exact = [item for item in bill_found if item["legal"].get("legal_kind") == "bill" and item["legal"].get("match") == "ref"]
    rest = [item for item in bill_found if item not in exact]
    return exact + statute_items + rest


def _bill_items(claim, session, as_of: AsOf, turn: str, jurisdiction: str, only: str) -> tuple[list[dict], bool]:
    """(items, needs_warm): SQLite only (runs in a thread). `needs_warm` when nothing was found and this index has
    never warmed the sitting (no lease row: a fresh or rebuilt index), so `preload.ensure` may schedule a warm-up."""
    found = bill_evidence.bill_items(claim, session, as_of, turn=turn, jurisdiction=jurisdiction, only=only)
    return found, (not found and index.lease(session.id) is None)


def reference_bill_evidence(claim: dict, session, as_of: AsOf | str | None, *, turn: str | dict = "") -> list[dict]:
    """Bill clauses from prints the operator uploaded (or synced) for this sitting: `source_type="reference"`, priority
    -1, every legal field set. Capped like any legal evidence. Never raises; SQLite only (call it in a thread)."""
    try:
        jurisdiction = str(getattr(session, "country", None) or "uk").lower()
        if not ENABLED or jurisdiction not in {"uk", "es"} or not getattr(session, "id", None):
            return []
        as_of = coerce_as_of(as_of, claim) if not isinstance(as_of, AsOf) else as_of
        if not as_of.date:
            return []
        if isinstance(turn, dict):
            turn = str(turn.get("text") or "")
        return cap_items(bill_evidence.bill_items(claim, session, as_of, turn=str(turn or ""),
                                                  jurisdiction=jurisdiction, only="reference"))
    except Exception as error:  # noqa: BLE001 - fail closed to "no Bill evidence"
        logger.warning("Reference Bill evidence failed: %s", type(error).__name__)
        return []


def merge_legal(reference_items: list[dict], legal: list[dict]) -> list[dict]:
    """One shared cap (3 items, 8,000 / 20,000 characters) over operator Bill clauses (first) and connector items."""
    seen: set[str] = set()
    unique = []
    for item in [*reference_items, *legal]:
        if item["url"] not in seen:
            seen.add(item["url"])
            unique.append(item)
    return cap_items(unique)
