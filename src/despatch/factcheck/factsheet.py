"""E1 · Pre-sitting fact sheets: official figures and documents for the order of business, fetched before anyone speaks.

For a sitting we read its order of business from Parliament's What's On calendar (falling back to the sitting's
title), then cache:
- the core economic series every Commons sitting touches (inflation, jobs, pay, growth, debt, borrowing) and any
  series a business item names, each with ~30 periods (`official.SERIES`);
- for each business item: recent written statements, written answers and GOV.UK statistics releases.

At check time `lookup` answers from the cache with no network call: a claim about inflation gets the CPI series
document in well under a second, so the quick pass can settle it while the speaker is still talking.

    uv run --no-sync python -m despatch.factcheck.factsheet --session 2026-11-26-...    # build and print a summary

Sheets live in `_local/factsheets/<session>.json` and are rebuilt when older than DESPATCH_FACTSHEET_TTL_S (6 h).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import time
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from . import official
from .retrieval import STOPWORDS, session_date

logger = logging.getLogger("despatch.factcheck")
FOLDER = Path(__file__).resolve().parents[3] / "_local/factsheets"
TTL_S = float(os.getenv("DESPATCH_FACTSHEET_TTL_S", str(6 * 3600)))
CORE_UK = ("ons-cpi", "ons-unemployment", "ons-employment", "ons-pay", "ons-gdp", "ons-debt", "ons-borrowing", "ons-inactivity")
CORE_ES = ("ine-cpi", "eurostat-hicp-es")
_building: dict[str, asyncio.Task] = {}
_sheets: dict[str, dict] = {}


def location_of(house: str) -> tuple[str, str]:
    """(What's On house, location) for a sitting's house label."""
    h = (house or "").lower()
    if "lords" in h:
        return "Lords", "Main Chamber"
    if "westminster hall" in h:
        return "Commons", "Westminster Hall"
    return "Commons", "Main Chamber"


async def order_of_business(client: httpx.AsyncClient, day: str, house: str) -> list[str]:
    which, where = location_of(house)
    res = await client.get("https://whatson-api.parliament.uk/calendar/events/list.json", timeout=official.TIMEOUT, params={
        "queryParameters.startDate": day, "queryParameters.endDate": day, "queryParameters.house": which})
    res.raise_for_status()
    items = []
    for e in res.json() or []:
        if e.get("Type") != where:
            continue
        label = " ".join(str(e.get("Description") or e.get("Category") or "").split())
        label = re.sub(r"\s*\((?:including|incl\.)[^)]*\)", "", label).strip()
        if label and label not in items:
            items.append(label)
    return items


def topic_terms(topic: str) -> str:
    """'Business Questions to the Leader of the House' -> a short search term."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]+", topic) if w.lower() not in STOPWORDS | {"questions", "debate", "statement", "general", "update", "motion", "report", "select", "committee"}]
    return " ".join(words[:5])


async def build(client: httpx.AsyncClient, cfg, *, topics: list[str] | None = None) -> dict:
    as_of = date.fromisoformat(cfg.date)
    spanish = not getattr(cfg, "uk_commons", True) and "lords" not in (cfg.house or "").lower()
    if topics is None:
        topics = []
        if not spanish:
            try:
                topics = await order_of_business(client, cfg.date, cfg.house)
            except Exception as error:      # noqa: BLE001 - the title still gives a topic
                logger.info("What's On unavailable: %s", type(error).__name__)
        topics = topics or [cfg.title]
    text = " ".join(topics)
    wanted = list(CORE_ES if spanish else CORE_UK)
    wanted += [s.id for s in official.SERIES if not s.legacy and s.id not in wanted and re.search(s.topics, text, re.IGNORECASE)
               and s.country == ("ES" if spanish else "UK")]
    started = time.perf_counter()

    async def series(sid):
        try:
            return sid, [asdict(o) | {"released": o.released.isoformat() if o.released else None} for o in await official.fetch_series(client, official.BY_ID[sid])]
        except Exception as error:      # noqa: BLE001
            logger.info("fact sheet: series %s unavailable (%s)", sid, type(error).__name__)
            return sid, None

    async def documents(topic):
        term = topic_terms(topic)
        if not term or spanish:
            return []
        groups = await asyncio.gather(official._safe("written_statements", official.written_statements(client, term, as_of, 2)),
                                      official._safe("written_answers", official.written_answers(client, term, as_of, 2)),
                                      official._safe("gov_statistics", official.gov_statistics(client, term, as_of, 2)))
        return [{**d, "topic": topic} for g in groups for d in g]

    got = await asyncio.gather(*(series(s) for s in wanted))
    docs = await asyncio.gather(*(documents(t) for t in topics[:10]))
    sheet = {"session": cfg.id, "date": cfg.date, "house": cfg.house, "topics": topics,
             "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
             "seconds": round(time.perf_counter() - started, 1),
             "series": {sid: obs for sid, obs in got if obs},
             "documents": list({d["url"]: d for group in docs for d in group}.values())}
    return sheet


def path_for(session: str) -> Path:
    return FOLDER / f"{re.sub(r'[^A-Za-z0-9_.-]+', '-', session)}.json"


def save(sheet: dict) -> Path:
    FOLDER.mkdir(parents=True, exist_ok=True)
    path = path_for(sheet["session"])
    path.write_text(json.dumps(sheet, ensure_ascii=False, indent=1))
    _sheets[sheet["session"]] = sheet
    return path


def load(session: str, max_age_s: float | None = None) -> dict | None:
    sheet = _sheets.get(session)
    path = path_for(session)
    if sheet is None and path.exists():
        try:
            sheet = _sheets[session] = json.loads(path.read_text())
        except ValueError:
            return None
    if sheet is None:
        return None
    if max_age_s is not None and path.exists() and time.time() - path.stat().st_mtime > max_age_s:
        return None
    return sheet


def _overlap(text: str, claim: dict) -> int:
    question = " ".join(str(claim.get(k) or "") for k in ("argument", "quote", "topic"))
    terms = {w.lower() for w in re.findall(r"[A-Za-z]{4,}", question) if w.lower() not in STOPWORDS}
    return len(terms & {w.lower() for w in re.findall(r"[A-Za-z]{4,}", text)})


def lookup(sheet: dict, claim: dict, limit: int = 4) -> list[dict]:
    """Documents from the sheet for this claim, without any network call."""
    as_of = session_date(str(claim.get("session") or "")) or date.fromisoformat(sheet["date"])
    country = "ES" if any(s in sheet.get("series", {}) for s in CORE_ES) else "UK"
    out = []
    for s in official.matching_series(claim, country)[:2]:
        raw = sheet.get("series", {}).get(s.id)
        if raw:
            obs = [official.Obs(o["period"], o["value"], date.fromisoformat(o["released"]) if o.get("released") else None) for o in raw]
            doc = official.series_doc(s, obs, as_of)
            if doc:
                out.append({**doc, "factsheet": True})
    ranked = sorted(((_overlap(d["text"] + " " + d.get("topic", ""), claim), d) for d in sheet.get("documents", [])), key=lambda x: -x[0])
    out += [{**d, "factsheet": True} for score, d in ranked if score >= 2][: max(0, limit - len(out))]
    return out[:limit]


async def ensure(client: httpx.AsyncClient, session: str) -> dict | None:
    """The sheet for a sitting, building it once in the background if it is missing or old."""
    sheet = load(session, TTL_S)
    if sheet is not None:
        return sheet
    if session not in _building or _building[session].done():
        from despatch.live.sessions import all_sessions
        cfg = all_sessions().get(session)
        if cfg is None:
            return None

        async def run():
            try:
                save(await build(client, cfg))
            except Exception as error:      # noqa: BLE001
                logger.warning("fact sheet for %s failed: %s", session, error)
        _building[session] = asyncio.create_task(run())
    return load(session)        # an older sheet is still better than none while the new one builds


async def evidence(client: httpx.AsyncClient, claim: dict) -> list[dict]:
    """E1 + E2 for the checker: the fact sheet when there is one (instant), else the live official sources."""
    sheet = await ensure(client, str(claim.get("session") or ""))
    found = lookup(sheet, claim) if sheet else []
    if any(d.get("series") for d in found):
        return found
    live = await official.evidence(client, claim)
    return list({d["url"]: d for d in found + live}.values())[:6]


async def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--session", required=True)
    p.add_argument("--claim", help="look a claim up in the sheet")
    args = p.parse_args()
    from despatch.live.sessions import all_sessions
    cfg = all_sessions()[args.session]
    async with httpx.AsyncClient(headers=official.UA, follow_redirects=True) as client:
        sheet = load(args.session) if args.claim else None
        if sheet is None:
            sheet = await build(client, cfg)
            print("saved", save(sheet))
    if args.claim:
        started = time.perf_counter()
        docs = lookup(sheet, {"argument": args.claim, "quote": args.claim, "session": args.session})
        print(f"lookup {1000 * (time.perf_counter() - started):.1f} ms")
        print(json.dumps(docs, indent=1, ensure_ascii=False)[:3000])
    else:
        print(json.dumps({k: (v if k != "series" else {s: len(o) for s, o in v.items()}) for k, v in sheet.items() if k != "documents"}, indent=1),
              f"\n{len(sheet['documents'])} documents")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
