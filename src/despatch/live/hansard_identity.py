"""Find the author of a UK parliamentary passage. A match is a candidate for human review."""
from __future__ import annotations

import asyncio
import re
from datetime import date
from urllib.parse import quote
from uuid import UUID

import httpx

SEARCH = "https://hansard-api.parliament.uk/search/contributions/Spoken.json"
MEMBERS = "https://members-api.parliament.uk/api/Members"
HOUSES = ("Commons", "Lords")


def words(text: str) -> list[str]:
    return re.findall(r"[\w’']+", text.casefold().replace("’", "'"))


def phrases(text: str) -> list[str]:
    """Sample independent parts of the speech. Skip short sentences and common greetings."""
    sentences = re.split(r"[.!?;]+", text[:6000])
    options = []
    for sentence in sentences:
        tokens = words(re.sub(r"^\s*(my lords|mr speaker|madam deputy speaker)[, ]+", "", sentence, flags=re.I))
        if len(tokens) >= 7:
            start = (len(tokens) - 7) // 2
            phrase = " ".join(tokens[start:start + 7])
            if phrase not in options:
                options.append(phrase)
    if len(options) > 3:
        return [options[0], options[len(options) // 2], options[-1]]
    return options


async def candidate(client: httpx.AsyncClient, text: str, day: date, house: str) -> dict | None:
    excerpts = phrases(text)
    if house not in HOUSES or len(excerpts) < 2:
        return None

    async def search(phrase: str) -> dict | None:
        res = await client.get(SEARCH, params={"searchTerm": f'"{phrase}"', "house": house,
                               "startDate": day.isoformat(), "endDate": day.isoformat(), "take": 3},
                               headers={"User-Agent": "DespatchFactCheck/0.1"}, timeout=6, follow_redirects=False)
        res.raise_for_status()
        rows = res.json()["Results"]
        if len(rows) != 1:
            return None
        row = rows[0]
        if (row.get("House") != house or str(row.get("SittingDate"))[:10] != day.isoformat()
                or not isinstance(row.get("MemberId"), int) or row["MemberId"] <= 0 or not row.get("MemberName")
                or f" {phrase} " not in " " + " ".join(words(row.get("ContributionTextFull") or "")) + " "):
            return None
        return row

    rows = await asyncio.gather(*(search(p) for p in excerpts))
    hits = [(row, p) for row, p in zip(rows, excerpts) if row]
    if len(hits) < 2 or len({(x["MemberId"], x["ContributionExtId"]) for x, _ in hits}) != 1:
        return None
    row = hits[0][0]
    debate, contribution = UUID(row["DebateSectionExtId"]), UUID(row["ContributionExtId"])
    mid = row["MemberId"]
    members = await _members_on_day(client, [mid], day, house)
    if len(members) != 1 or members[0]["member_id"] != mid:
        return None
    slug = quote("".join((row.get("DebateSection") or "").split()), safe="")
    source = (f"https://hansard.parliament.uk/{house}/{day}/debates/{str(debate).upper()}/{slug}"
              f"#contribution-{str(contribution).upper()}")
    return {**members[0], "quotes": [phrase for _, phrase in hits], "source": source}


async def directory_candidate(client: httpx.AsyncClient, name: str, day: date, house: str) -> dict | None:
    """An operator-supplied name must match a unique official name and a seat on the recording date."""
    house_id = {"Commons": 1, "Lords": 2}.get(house)
    if not house_id or not 3 <= len(name.strip()) <= 100:
        return None
    headers = {"User-Agent": "DespatchFactCheck/0.1"}
    res = await client.get(f"{MEMBERS}/Search", params={"Name": name, "take": 20}, headers=headers,
                           follow_redirects=False, timeout=6)
    res.raise_for_status()
    payload = res.json()
    if payload["totalResults"] > 20:
        return None
    ids = [row["value"]["id"] for row in payload["items"]]
    if not ids:
        return None
    members = await _members_on_day(client, ids, day, house)
    hits = [m for m in members if words(m["name"]) == words(name)]
    return hits[0] if len(hits) == 1 else None


async def _members_on_day(client: httpx.AsyncClient, ids: list[int], day: date, house: str) -> list[dict]:
    headers = {"User-Agent": "DespatchFactCheck/0.1"}
    house_id = {"Commons": 1, "Lords": 2}[house]
    res = await client.get(f"{MEMBERS}/History", params={"ids": ids}, headers=headers, follow_redirects=False, timeout=6)
    res.raise_for_status()

    def covers(row, start, end):
        return bool(row.get(start)) and row[start][:10] <= day.isoformat() and (
            not row.get(end) or day.isoformat() <= row[end][:10])

    hits = []
    for row in res.json():
        member = row["value"]
        if not any(s["house"] == house_id and covers(s, "membershipStartDate", "membershipEndDate")
                   for s in member["houseMembershipHistory"]):
            continue
        label = next((n["nameDisplayAs"] for n in member["nameHistory"] if covers(n, "startDate", "endDate")), None)
        if label:
            mid = int(member["id"])
            profile = f"https://members.parliament.uk/member/{mid}"
            hits.append({"name": label, "member_id": mid, "house": house, "date": day.isoformat(), "quotes": [],
                         "source": profile + "/career", "portrait": f"{MEMBERS}/{mid}/Portrait",
                         "profile": profile + "/portrait"})
    return hits
