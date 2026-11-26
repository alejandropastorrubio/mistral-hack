"""E2 · Official sources as evidence: statistical series and Parliament's own records, each with a health test.

Series (exact figures with their period; only periods published before the sitting are used):
- ONS time series (CPI, CPIH, unemployment, employment and inactivity rates, pay growth, GDP growth,
  public sector net debt and borrowing): `www.ons.gov.uk/<topic>/timeseries/<cdid>/<dataset>/data`.
- Eurostat HICP for Spain (`prc_hicp_minr`, ECOICOP ver.2) and INE's CPI (`IPC290750`, base 2025). The series
  the plan tested first (`prc_hicp_manr`, INE `IPC251856`) stop at December 2025: they are kept here as
  `legacy` entries so the health test keeps showing that they are dead.

Documents (literal text a verdict can quote):
- Hansard search (what was said in either House before the sitting), written questions with their answers,
  written ministerial statements, the Bills API, legislation.gov.uk and GOV.UK statistics releases.

`evidence(client, claim)` returns the documents for one claim, in the shape the checker's `primary` list uses.
`health()` checks every source: a series is `dead` if it answers with nothing or an error, `stale` if its last
period is older than its cadence allows (the sign of a renumbered or rebased series), `ok` otherwise.

    uv run --no-sync python -m despatch.factcheck.official --health
    uv run --no-sync python -m despatch.factcheck.official --claim "Inflation is 3.6 per cent" --session 2026-11-25-pmqs
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from urllib.parse import quote

import httpx

from .retrieval import query_terms, session_date

logger = logging.getLogger("despatch.factcheck")
UA = {"User-Agent": "Mozilla/5.0 (compatible; MarxFactCheck/0.2)"}
TIMEOUT = float(os.getenv("DESPATCH_OFFICIAL_TIMEOUT", "8"))
MONTHS = {m.upper(): i for i, m in enumerate(calendar.month_abbr) if m}


@dataclass(frozen=True)
class Series:
    id: str
    label: str
    publisher: str
    source: str                 # "ons" | "eurostat" | "ine"
    ref: str                    # ONS "<path>|<cdid>|<dataset>"; Eurostat "<dataset>?<query>"; INE series code
    unit: str
    cadence: str                # "month" | "quarter"
    lag_days: int               # typical days from the end of a period to its first release
    topics: str                 # regex over the claim's words
    country: str = "UK"
    legacy: bool = False        # known to have stopped; kept so the health test shows it

    @property
    def page(self) -> str:
        if self.source == "ons":
            path, cdid, ds = self.ref.split("|")
            return f"https://www.ons.gov.uk/{path}/timeseries/{cdid}/{ds}"
        if self.source == "eurostat":
            return f"https://ec.europa.eu/eurostat/databrowser/view/{self.ref.split('?')[0]}/default/table"
        return f"https://www.ine.es/consul/serie.do?s={self.ref}"


SERIES = [
    Series("ons-cpi", "CPI annual rate (all items)", "Office for National Statistics", "ons",
           "economy/inflationandpriceindices|d7g7|mm23", "%", "month", 20, r"inflation|\bCPI\b|cost of living|prices (?:are )?(?:ris|fall|up|down)"),
    Series("ons-cpih", "CPIH annual rate (all items, including owner occupiers' housing costs)", "Office for National Statistics", "ons",
           "economy/inflationandpriceindices|l55o|mm23", "%", "month", 20, r"\bCPIH\b|housing costs inflation"),
    Series("ons-unemployment", "Unemployment rate, aged 16 and over, seasonally adjusted", "Office for National Statistics", "ons",
           "employmentandlabourmarket/peoplenotinwork/unemployment|mgsx|lms", "%", "month", 80, r"unemploy|jobless|out of work"),
    Series("ons-employment", "Employment rate, aged 16 to 64, seasonally adjusted", "Office for National Statistics", "ons",
           "employmentandlabourmarket/peopleinwork/employmentandemployeetypes|lf24|lms", "%", "month", 80, r"employment rate|people in work|record employment"),
    Series("ons-inactivity", "Economic inactivity rate, aged 16 to 64, seasonally adjusted", "Office for National Statistics", "ons",
           "employmentandlabourmarket/peoplenotinwork/economicinactivity|lf2s|lms", "%", "month", 80, r"inactiv|long-term sick|not looking for work"),
    Series("ons-pay", "Average weekly earnings, whole economy, year-on-year three-month average growth", "Office for National Statistics", "ons",
           "employmentandlabourmarket/peopleinwork/earningsandworkinghours|kac3|lms", "%", "month", 80, r"\bwages?\b|pay growth|earnings|pay packets?|real pay"),
    Series("ons-gdp", "GDP quarter-on-quarter growth, chained volume measures, seasonally adjusted (first estimate)", "Office for National Statistics", "ons",
           "economy/grossdomesticproductgdp|ihyq|pn2", "%", "quarter", 45, r"\bGDP\b|economic growth|economy (?:grew|shrank|contracted|is growing)|recession|growth"),
    Series("ons-debt", "Public sector net debt (excluding public sector banks) as a % of GDP", "Office for National Statistics", "ons",
           "economy/governmentpublicsectorandtaxes/publicsectorfinance|hf6x|pusf", "% of GDP", "month", 22, r"national debt|public debt|\bdebt\b"),
    Series("ons-borrowing", "Public sector net borrowing (excluding public sector banks), £ million, not seasonally adjusted", "Office for National Statistics", "ons",
           "economy/governmentpublicsectorandtaxes/publicsectorfinance|j5ii|pusf", "£ million", "month", 22, r"borrowing|deficit"),
    Series("eurostat-hicp-es", "HICP annual rate of change, Spain (ECOICOP ver.2)", "Eurostat", "eurostat",
           "prc_hicp_minr?geo=ES&coicop18=TOTAL&unit=RCH_A", "%", "month", 20, r"inflaci[oó]n|\bIPC\b|IPCA|precios|HICP", "ES"),
    Series("ine-cpi", "IPC, índice general, variación anual (base 2025)", "Instituto Nacional de Estadística", "ine",
           "IPC290750", "%", "month", 15, r"inflaci[oó]n|\bIPC\b|precios|subida de precios", "ES"),
    Series("eurostat-hicp-es-legacy", "HICP annual rate, Spain (ECOICOP ver.1, prc_hicp_manr)", "Eurostat", "eurostat",
           "prc_hicp_manr?geo=ES&coicop=CP00", "%", "month", 20, r"(?!)", "ES", legacy=True),
    Series("ine-cpi-legacy", "IPC general, variación anual (base 2021, IPC251856)", "Instituto Nacional de Estadística", "ine",
           "IPC251856", "%", "month", 15, r"(?!)", "ES", legacy=True),
]
BY_ID = {s.id: s for s in SERIES}


@dataclass
class Obs:
    period: str           # "2026-10" or "2026-Q3"
    value: float
    released: date | None = None

    @property
    def end(self) -> date:
        year, rest = self.period.split("-")
        if rest.startswith("Q"):
            month = int(rest[1]) * 3
        else:
            month = int(rest)
        return date(int(year), month, calendar.monthrange(int(year), month)[1])

    @property
    def label(self) -> str:
        year, rest = self.period.split("-")
        return f"{rest} {year}" if rest.startswith("Q") else f"{calendar.month_name[int(rest)]} {year}"


# ------------------------------------------------------------------------------------ fetching series
def parse_ons(data: dict) -> list[Obs]:
    rows = data.get("months") or data.get("quarters") or []
    out = []
    for row in rows:
        try:
            value = float(row["value"])
        except (KeyError, TypeError, ValueError):
            continue
        year, _, part = str(row.get("date") or "").partition(" ")
        if part.startswith("Q"):
            period = f"{year}-{part}"
        elif part.upper() in MONTHS:
            period = f"{year}-{MONTHS[part.upper()]:02d}"
        else:
            continue
        released = None
        if row.get("updateDate"):
            try:
                released = date.fromisoformat(row["updateDate"][:10])
            except ValueError:
                pass
        out.append(Obs(period, value, released))
    return out


def parse_eurostat(data: dict) -> list[Obs]:
    times = (data.get("dimension") or {}).get("time", {}).get("category", {}).get("index", {})
    values = data.get("value") or {}
    out = []
    for period, i in sorted(times.items(), key=lambda kv: kv[1]):
        v = values.get(str(i))
        if v is not None and re.fullmatch(r"\d{4}-\d{2}", period):
            out.append(Obs(period, float(v)))
    return out


def parse_ine(data: dict) -> list[Obs]:
    out = []
    for row in (data.get("Data") or []) if isinstance(data, dict) else []:
        try:
            period = f"{int(row['Anyo'])}-{int(row['FK_Periodo']):02d}"
            if int(row["FK_Periodo"]) > 12:
                continue
            out.append(Obs(period, float(row["Valor"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda o: o.period)


async def fetch_series(client: httpx.AsyncClient, s: Series, last: int = 30) -> list[Obs]:
    if s.source == "ons":
        path, cdid, ds = s.ref.split("|")
        res = await client.get(f"https://www.ons.gov.uk/{path}/timeseries/{cdid}/{ds}/data", headers=UA, timeout=TIMEOUT, follow_redirects=True)
        res.raise_for_status()
        return parse_ons(res.json())[-last:]
    if s.source == "eurostat":
        dataset, _, query = s.ref.partition("?")
        res = await client.get(f"https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{dataset}?{query}&lastTimePeriod={last}&format=JSON",
                               headers=UA, timeout=TIMEOUT)
        res.raise_for_status()
        return parse_eurostat(res.json())
    res = await client.get(f"https://servicios.ine.es/wstempus/js/ES/DATOS_SERIE/{s.ref}", params={"nult": last}, headers=UA, timeout=TIMEOUT)
    res.raise_for_status()
    return parse_ine(res.json())


def available(obs: list[Obs], s: Series, as_of: date | None) -> list[Obs]:
    """Periods that had been published by `as_of` (a release date when known, else the series' usual lag)."""
    if as_of is None:
        return obs
    return [o for o in obs if (o.released or o.end + timedelta(days=s.lag_days)) <= as_of]


def series_text(s: Series, obs: list[Obs], as_of: date | None) -> str:
    latest = obs[-1]
    previous = "; ".join(f"{o.label}: {o.value:g}" for o in reversed(obs[-13:-1]))
    when = f" published by {as_of.isoformat()}" if as_of else ""
    released = f" (released {latest.released.isoformat()})" if latest.released else ""
    return (f"{s.publisher}, {s.label} [{s.ref.split('|')[1].upper() if s.source == 'ons' else s.ref}], unit: {s.unit}. "
            f"Latest figure{when}: {latest.label}: {latest.value:g}{released}. Earlier periods: {previous}. "
            f"Figures as currently published; earlier releases may have differed after revisions.")


def series_doc(s: Series, obs: list[Obs], as_of: date | None) -> dict | None:
    obs = available(obs, s, as_of)
    if not obs:
        return None
    return {"url": s.page, "label": f"{s.publisher}: {s.label}", "publisher": s.publisher,
            "date": (obs[-1].released or obs[-1].end).isoformat(), "text": series_text(s, obs, as_of), "primary": True,
            "series": s.id, "latest": {"period": obs[-1].period, "value": obs[-1].value}}


def matching_series(claim: dict, country: str = "UK") -> list[Series]:
    text = " ".join(str(claim.get(k) or "") for k in ("argument", "quote", "topic"))
    return [s for s in SERIES if not s.legacy and s.country == country and re.search(s.topics, text, re.IGNORECASE)]


# ------------------------------------------------------------------------------------ documents
def _clip(text: str, n: int = 2400) -> str:
    text = " ".join(re.sub(r"<[^>]+>", " ", str(text or "")).split())
    return text[:n]


def _date(value) -> str | None:
    return str(value)[:10] if value and re.match(r"\d{4}-\d{2}-\d{2}", str(value)) else None


async def hansard_search(client: httpx.AsyncClient, term: str, as_of: date | None, take: int = 3) -> list[dict]:
    params = {"queryParameters.searchTerm": term, "queryParameters.take": take}
    if as_of:
        params["queryParameters.endDate"] = (as_of - timedelta(days=1)).isoformat()
        params["queryParameters.startDate"] = (as_of - timedelta(days=365)).isoformat()
    res = await client.get("https://hansard-api.parliament.uk/search/contributions/Spoken.json", params=params, timeout=TIMEOUT)
    res.raise_for_status()
    out = []
    for r in res.json().get("Results") or []:
        day = _date(r.get("SittingDate"))
        house, ext = r.get("House") or "Commons", r.get("DebateSectionExtId")
        url = f"https://hansard.parliament.uk/{house}/{day}/debates/{ext}/x" + (f"#contribution-{r['ContributionExtId']}" if r.get("ContributionExtId") else "")
        out.append({"url": url, "label": f"Hansard, {r.get('DebateSection')}: {r.get('AttributedTo')}", "publisher": "UK Parliament",
                    "date": day, "text": f"{r.get('AttributedTo')} in {house} on {day} ({r.get('DebateSection')}): " + _clip(r.get("ContributionTextFull") or r.get("ContributionText")),
                    "primary": True})
    return out


async def written_answers(client: httpx.AsyncClient, term: str, as_of: date | None, take: int = 3) -> list[dict]:
    params = {"searchTerm": term, "answered": "Answered", "take": take, "expandMember": "true"}
    if as_of:
        params["answeredWhenTo"] = (as_of - timedelta(days=1)).isoformat()
        params["answeredWhenFrom"] = (as_of - timedelta(days=365)).isoformat()
    res = await client.get("https://questions-statements-api.parliament.uk/api/writtenquestions/questions", params=params, timeout=TIMEOUT)
    res.raise_for_status()
    out = []
    for item in res.json().get("results") or []:
        v = item.get("value") or {}
        day = _date(v.get("dateAnswered"))
        url = f"https://questions-statements.parliament.uk/written-questions/detail/{_date(v.get('dateTabled'))}/{v.get('uin')}"
        text = (f"Written question {v.get('uin')} to {v.get('answeringBodyName')}, answered {day}. Question: {_clip(v.get('questionText'), 600)} "
                f"Answer: {_clip(v.get('answerText'), 2200)}")
        out.append({"url": url, "label": f"Written answer: {v.get('heading') or v.get('answeringBodyName')}", "publisher": "UK Parliament",
                    "date": day, "text": text, "primary": True})
    return out


async def written_statements(client: httpx.AsyncClient, term: str, as_of: date | None, take: int = 2) -> list[dict]:
    params = {"searchTerm": term, "take": take}
    if as_of:
        params["madeWhenTo"] = (as_of - timedelta(days=1)).isoformat()
        params["madeWhenFrom"] = (as_of - timedelta(days=365)).isoformat()
    res = await client.get("https://questions-statements-api.parliament.uk/api/writtenstatements/statements", params=params, timeout=TIMEOUT)
    res.raise_for_status()
    out = []
    for item in res.json().get("results") or []:
        v = item.get("value") or {}
        day = _date(v.get("dateMade"))
        out.append({"url": f"https://questions-statements.parliament.uk/written-statements/detail/{day}/{v.get('uin')}",
                    "label": f"Written statement: {v.get('title')}", "publisher": "UK Parliament", "date": day,
                    "text": f"{v.get('memberRole') or 'Minister'}, {v.get('answeringBodyName')}, written statement {v.get('uin')} on {day}: {v.get('title')}. " + _clip(v.get("text"), 2400),
                    "primary": True})
    return out


async def bills(client: httpx.AsyncClient, term: str, as_of: date | None, take: int = 2) -> list[dict]:
    res = await client.get("https://bills-api.parliament.uk/api/v1/Bills", params={"SearchTerm": term, "Take": take, "SortOrder": "DateUpdatedDescending"}, timeout=TIMEOUT)
    res.raise_for_status()
    out = []
    for b in res.json().get("items") or []:
        stage = b.get("currentStage") or {}
        updated = _date(b.get("lastUpdate"))
        if as_of and updated and updated > as_of.isoformat():
            continue        # its current stage may postdate the sitting
        out.append({"url": f"https://bills.parliament.uk/bills/{b.get('billId')}", "label": f"Bill: {b.get('shortTitle')}", "publisher": "UK Parliament",
                    "date": updated, "primary": True,
                    "text": f"{b.get('shortTitle')}: {'an Act (Royal Assent)' if b.get('isAct') else 'a Bill'}; originating House {b.get('originatingHouse')}; "
                            f"current stage {stage.get('description')} in the {stage.get('house')}; last updated {updated}; "
                            f"{'withdrawn' if b.get('billWithdrawn') else 'not withdrawn'}; {'defeated' if b.get('isDefeated') else 'not defeated'}."})
    return out


ATOM = {"a": "http://www.w3.org/2005/Atom"}


async def legislation(client: httpx.AsyncClient, title: str, as_of: date | None, take: int = 2) -> list[dict]:
    res = await client.get("https://www.legislation.gov.uk/all/data.feed", params={"title": title, "results-count": take}, headers=UA, timeout=TIMEOUT, follow_redirects=True)
    res.raise_for_status()
    root = ET.fromstring(res.content)
    out = []
    for entry in root.findall("a:entry", ATOM)[:take]:
        link = next((l.get("href") for l in entry.findall("a:link", ATOM) if l.get("rel") in (None, "alternate") and "/data" not in (l.get("href") or "")), None)
        name = (entry.findtext("a:title", "", ATOM) or "").strip()
        made = _date(entry.findtext("a:published", "", ATOM) or entry.findtext("a:updated", "", ATOM))
        if not link or (as_of and made and made > as_of.isoformat()):
            continue
        out.append({"url": link.replace("http://", "https://"), "label": f"legislation.gov.uk: {name}", "publisher": "legislation.gov.uk",
                    "date": made, "primary": True, "text": f"{name}. {_clip(entry.findtext('a:summary', '', ATOM), 1200)} Published {made}."})
    return out


async def gov_statistics(client: httpx.AsyncClient, term: str, as_of: date | None, take: int = 3) -> list[dict]:
    """GOV.UK statistics releases (HMRC, DWP, DHSC, Home Office...): titles and summaries, before the sitting."""
    res = await client.get("https://www.gov.uk/api/search.json", timeout=TIMEOUT, params={
        "q": term, "count": 10, "filter_content_purpose_supergroup": "research_and_statistics",
        "fields": "title,link,public_timestamp,description,organisations"})
    res.raise_for_status()
    out = []
    for r in res.json().get("results") or []:
        day = _date(r.get("public_timestamp"))
        if not day or (as_of and day > as_of.isoformat()) or not str(r.get("link", "")).startswith("/"):
            continue
        orgs = ", ".join(o.get("title", "") for o in r.get("organisations") or [] if isinstance(o, dict)) or "GOV.UK"
        out.append({"url": "https://www.gov.uk" + quote(r["link"], safe="/%-._~"), "label": f"{orgs}: {r.get('title')}", "publisher": orgs,
                    "date": day, "text": f"{r.get('title')} ({orgs}, {day}). {r.get('description') or ''}"})
        if len(out) >= take:
            break
    return sorted(out, key=lambda d: d["date"] or "", reverse=True)


DOCUMENTS = {"hansard": hansard_search, "written_answers": written_answers, "written_statements": written_statements,
             "bills": bills, "legislation": legislation, "gov_statistics": gov_statistics}
NAMED_LAW = re.compile(r"\b((?:[A-Z][\w()'-]*\s+){1,7}(?:Act|Bill)(?:\s+\d{4})?)\b")
SAID = re.compile(r"\b(said|told|promised|pledged|claimed|stated|announced|in this House|at the despatch box|last week|last month)\b", re.IGNORECASE)


async def _safe(name: str, coro) -> list[dict]:
    try:
        return await coro
    except Exception as error:      # noqa: BLE001 - one source failing never stops the others
        logger.info("official source %s failed: %s", name, type(error).__name__)
        return []


async def evidence(client: httpx.AsyncClient, claim: dict, *, series_cache: dict | None = None, limit: int = 6) -> list[dict]:
    """Official documents for one claim: matching series first, then Parliament's records."""
    as_of = session_date(str(claim.get("session") or ""))
    country = "ES" if re.search(r"[áéíóñ]|\b(el|la|los|las|del|que)\b", str(claim.get("quote") or "")) and not re.search(r"\b(the|and)\b", str(claim.get("quote") or "")) else "UK"
    jobs = []
    for s in matching_series(claim, country)[:2]:
        cached = (series_cache or {}).get(s.id)

        async def one(s=s, cached=cached):
            obs = [Obs(**o) if isinstance(o, dict) else o for o in cached] if cached is not None else await fetch_series(client, s)
            doc = series_doc(s, obs, as_of)
            return [doc] if doc else []
        jobs.append(_safe(s.id, one()))
    if country == "UK":
        terms = query_terms(claim)
        text = " ".join(str(claim.get(k) or "") for k in ("argument", "quote"))
        law = NAMED_LAW.search(text)
        if terms:
            jobs.append(_safe("written_answers", written_answers(client, terms[0], as_of, 2)))
            jobs.append(_safe("gov_statistics", gov_statistics(client, terms[0], as_of, 2)))
        if law:
            jobs.append(_safe("bills", bills(client, law.group(1), as_of, 1)))
            jobs.append(_safe("legislation", legislation(client, law.group(1), as_of, 1)))
        if terms and SAID.search(text):
            jobs.append(_safe("hansard", hansard_search(client, terms[0], as_of, 2)))
    groups = await asyncio.gather(*jobs)
    out, seen = [], set()
    for group in groups:
        for doc in group:
            if doc["url"] not in seen:
                seen.add(doc["url"])
                out.append(doc)
    return out[:limit]


# ------------------------------------------------------------------------------------ health
STALE_AFTER = {"month": 75, "quarter": 150}     # days after a period's end + its usual lag


async def series_health(client: httpx.AsyncClient, s: Series, today: date | None = None) -> dict:
    today = today or date.today()
    try:
        obs = await fetch_series(client, s, last=3)
    except Exception as error:      # noqa: BLE001
        return {"source": s.id, "status": "dead", "detail": f"{type(error).__name__}: {str(error)[:120]}", "legacy": s.legacy}
    if not obs:
        return {"source": s.id, "status": "dead", "detail": "no observations", "legacy": s.legacy}
    latest = obs[-1]
    age = (today - latest.end).days
    stale = age > STALE_AFTER[s.cadence] + s.lag_days
    return {"source": s.id, "status": "stale" if stale else "ok", "latest": latest.period, "value": latest.value,
            "age_days": age, "legacy": s.legacy,
            "detail": "stopped updating: renumbered or rebased? find the current code" if stale else ""}


DOCUMENT_PROBES = {"hansard": "inflation", "written_answers": "inflation", "written_statements": "update",
                   "bills": "Finance", "legislation": "Finance Act", "gov_statistics": "inflation"}


async def document_health(client: httpx.AsyncClient, name: str) -> dict:
    try:
        docs = await DOCUMENTS[name](client, DOCUMENT_PROBES[name], date.today(), 1)
    except Exception as error:      # noqa: BLE001
        return {"source": name, "status": "dead", "detail": f"{type(error).__name__}: {str(error)[:120]}"}
    return {"source": name, "status": "ok" if docs else "dead", "detail": "" if docs else "no results for a common term"}


async def health(client: httpx.AsyncClient | None = None, today: date | None = None) -> list[dict]:
    own = client is None
    client = client or httpx.AsyncClient(headers=UA, follow_redirects=True)
    try:
        return list(await asyncio.gather(*(series_health(client, s, today) for s in SERIES),
                                         *(document_health(client, name) for name in DOCUMENTS)))
    finally:
        if own:
            await client.aclose()


async def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--health", action="store_true")
    p.add_argument("--claim")
    p.add_argument("--session", default=date.today().isoformat())
    args = p.parse_args()
    if args.health:
        rows = await health()
        for r in rows:
            print(f"{r['source']:26} {r['status']:6} {r.get('latest', ''):9} {str(r.get('value', '')):8} {'legacy ' if r.get('legacy') else ''}{r.get('detail', '')}")
        bad = [r for r in rows if r["status"] != "ok" and not r.get("legacy")]
        raise SystemExit(1 if bad else 0)
    async with httpx.AsyncClient(headers=UA, follow_redirects=True) as client:
        docs = await evidence(client, {"argument": args.claim, "quote": args.claim, "session": args.session})
    print(json.dumps(docs, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
