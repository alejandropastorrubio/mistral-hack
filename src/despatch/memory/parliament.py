"""Parliament's open APIs for the memory features, cached on disk.

- Commons Votes: a member's recent votes, and for each division how their party voted, so a vote
  against the party line can be shown (G3). Published divisions do not change: cached for good.
  A member's vote list is cached for six hours.
- Hansard search: what a member said before on a subject, from the official report (D6), cached
  for a day per query.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path

import httpx

VOTES = "https://commonsvotes-api.parliament.uk/data"
HANSARD = "https://hansard-api.parliament.uk"
UA = {"User-Agent": "Marx/0.1 (parliamentary analysis prototype)"}


class Parliament:
    def __init__(self, cache_dir: Path, client: httpx.AsyncClient | None = None):
        self.dir = cache_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self._client = client
        self.locks: dict[str, asyncio.Lock] = {}

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(headers=UA, follow_redirects=True)
        return self._client

    async def _cached(self, name: str, url: str, params: dict, ttl: float | None, timeout: float = 20):
        path = self.dir / f"{name}.json"
        if path.exists() and (ttl is None or time.time() - path.stat().st_mtime < ttl):
            try:
                return json.loads(path.read_text())
            except ValueError:
                pass
        async with self.locks.setdefault(name, asyncio.Lock()):
            res = await self.client.get(url, params=params, timeout=timeout)
            res.raise_for_status()
            data = res.json()
            path.write_text(json.dumps(data, ensure_ascii=False))
            return data

    # -- votes ------------------------------------------------------------------------------------
    async def member_votes(self, member_id: int, take: int = 25) -> list[dict]:
        rows = await self._cached(f"votes-{member_id}-{take}", f"{VOTES}/divisions.json/membervoting",
                                  {"queryParameters.memberId": member_id, "queryParameters.take": take}, ttl=6 * 3600)
        out = []
        for row in rows or []:
            d = row.get("PublishedDivision") or {}
            out.append({"division_id": d.get("DivisionId"), "date": (d.get("Date") or "")[:10], "title": d.get("Title"),
                        "vote": "Aye" if row.get("MemberVotedAye") else "No", "teller": bool(row.get("MemberWasTeller")),
                        "ayes": d.get("AyeCount"), "noes": d.get("NoCount"),
                        "url": f"https://votes.parliament.uk/votes/commons/division/{d.get('DivisionId')}"})
        return out

    async def division(self, division_id: int) -> dict:
        return await self._cached(f"division-{division_id}", f"{VOTES}/division/{division_id}.json", {}, ttl=None)

    async def votes_with_party(self, member_id: int, take: int = 12) -> list[dict]:
        """Recent votes, each with how the member's own party voted and whether they broke with it."""
        votes = (await self.member_votes(member_id, take=max(take, 25)))[:take]

        async def annotate(v: dict) -> dict:
            try:
                d = await self.division(v["division_id"])
            except (httpx.HTTPError, ValueError):
                return v
            lists = {"Aye": (d.get("Ayes") or []) + (d.get("AyeTellers") or []),
                     "No": (d.get("Noes") or []) + (d.get("NoTellers") or [])}
            party = next((m.get("Party") for side in lists.values() for m in side if m.get("MemberId") == member_id), None)
            if not party:
                return v
            ayes = sum(1 for m in lists["Aye"] if m.get("Party") == party)
            noes = sum(1 for m in lists["No"] if m.get("Party") == party)
            line = "Aye" if ayes > noes else "No" if noes > ayes else None
            return {**v, "party": party, "party_ayes": ayes, "party_noes": noes, "party_line": line,
                    "rebel": bool(line and v["vote"] != line and ayes + noes >= 3)}

        return list(await asyncio.gather(*(annotate(v) for v in votes)))

    # -- Hansard ------------------------------------------------------------------------------------
    async def hansard(self, member_id: int, terms: str, before: str | None = None, take: int = 5) -> list[dict]:
        """Spoken contributions by this member matching `terms`, newest first, before a date (exclusive)."""
        h = hashlib.sha1(f"{member_id}|{terms}|{take}".encode()).hexdigest()[:16]
        data = await self._cached(f"hansard-{h}", f"{HANSARD}/search/contributions/Spoken.json",
                                  {"queryParameters.searchTerm": terms, "queryParameters.memberId": member_id,
                                   "queryParameters.take": max(take * 3, 10),
                                   "queryParameters.orderBy": "SittingDateDesc"}, ttl=24 * 3600, timeout=8)
        out = []
        for r in (data or {}).get("Results") or []:
            day = (r.get("SittingDate") or "")[:10]
            if before and day >= before:     # the API's own date filter is not reliable: filter here
                continue
            house = r.get("House") or "Commons"
            out.append({"date": day, "debate": r.get("DebateSection"), "text": (r.get("ContributionText") or "").strip(),
                        "member": r.get("MemberName"), "attributed_to": r.get("AttributedTo"), "house": house,
                        "url": (f"https://hansard.parliament.uk/{house}/{day}/debates/{r.get('DebateSectionExtId')}/"
                                f"#contribution-{r.get('ContributionExtId')}")})
            if len(out) >= take:
                break
        return out
