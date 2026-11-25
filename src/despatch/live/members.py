"""Who a speaker is, on the day of the sitting, from Parliament's open APIs.

- Members API: identity, party and constituency *at that date*, posts held then, years in the House.
- Commons Votes API: their recent votes on the subject of the sitting, and division results.
- `Roster`: a read-only view of the people looked up so far (member id, post, party) that the turn
  builder uses for the role on each turn (B7), and `government_parties` (who was in government
  on the day, from the posts people held, instead of a table by date).

Everything is fetched live (about 1-2 s per new speaker) and cached for the session.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Mapping
from datetime import date, timedelta

import httpx

from .feeds import key

MEMBERS = "https://members-api.parliament.uk/api"
VOTES = "https://commonsvotes-api.parliament.uk/data"


def _d(value: str | None) -> date | None:
    return date.fromisoformat(value[:10]) if value else None


def _covers(start: str | None, end: str | None, day: date) -> bool:
    s, e = _d(start), _d(end)
    return (s is None or s <= day) and (e is None or day <= e)


class Members:
    def __init__(self, client: httpx.AsyncClient, sitting: str):
        self.client = client
        self.day = date.fromisoformat(sitting)
        self.cache: dict[str, dict | None] = {}
        self.votes_cache: dict[tuple, list] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    async def _get(self, url: str, **params):
        res = await self.client.get(url, params=params, timeout=15)
        res.raise_for_status()
        return res.json()

    async def find(self, name: str, constituency: str | None = None, member_id: int | None = None) -> int | None:
        """Member id of the person called `name` who sat in Parliament (Commons, else Lords) on the sitting day."""
        if member_id:
            return member_id
        plain = re.sub(r"^(Sir|Dame|Dr|Mr|Mrs|Ms|Miss) ", "", name).strip()
        if re.match(r"^(The )?(Lord|Baroness|Viscount|Earl|Countess|Lady|Duke|Marquess)\b", plain):
            plain = re.sub(r" of .*$", "", plain)       # 'Baroness Blake of Leeds' is listed as 'Baroness Blake'
            plain = re.sub(r"^The ", "", plain)
        # Full name and surname in parallel: former MPs now in the Lords only match by surname.
        found = await asyncio.gather(*(self._get(f"{MEMBERS}/Members/Search", Name=q, take=20)
                                       for q in dict.fromkeys([plain, plain.split()[-1]])))
        ids = list(dict.fromkeys(item["value"]["id"] for f in found for item in f.get("items", [])))
        if not ids:
            return None
        history = await self._get(f"{MEMBERS}/Members/History", ids=ids[:20])
        best, best_score = None, 0
        for row in history:
            v = row["value"]
            seats = [h for h in v.get("houseMembershipHistory", [])
                     if _covers(h["membershipStartDate"], h["membershipEndDate"], self.day)]
            if not seats:
                continue
            house_bonus = 0.5 if any(h["house"] == 1 for h in seats) and not re.match(
                r"^(Lord|Baroness|Viscount|Earl|Countess|Lady|Duke|Marquess)\b", plain) else 0
            names = {key(n.get("nameDisplayAs")) for n in v.get("nameHistory", [])}
            score = 1 + 2 * (key(name) in names or key(plain) in names) + house_bonus
            if constituency and any(s["membershipFrom"] == constituency for s in seats):
                score += 3
            if score > best_score:
                best, best_score = v["id"], score
        return best

    async def profile(self, name: str, constituency: str | None = None, member_id: int | None = None) -> dict | None:
        """Identity on the sitting day (about 1-2 s). Votes come separately: `recent_votes`."""
        k = key(name)
        async with self.locks.setdefault(k, asyncio.Lock()):
            if k in self.cache:
                return self.cache[k]
            try:
                mid = await self.find(name, constituency, member_id)
                self.cache[k] = await self._build(mid, name) if mid else None
            except (httpx.HTTPError, ValueError, KeyError):
                self.cache[k] = None
            return self.cache[k]

    async def _build(self, mid: int, name: str) -> dict:
        history, bio = await asyncio.gather(
            self._get(f"{MEMBERS}/Members/History", ids=[mid]),
            self._get(f"{MEMBERS}/Members/{mid}/Biography"),
        )
        v = history[0]["value"]
        party = next((p["party"] for p in v.get("partyHistory", [])
                      if _covers(p["startDate"], p["endDate"], self.day)), None)
        houses = [h for h in v.get("houseMembershipHistory", [])
                  if _covers(h["membershipStartDate"], h["membershipEndDate"], self.day)]
        house = houses[0]["house"] if houses else 1
        seats = [h for h in v.get("houseMembershipHistory", []) if h["house"] == house]
        seat = next((h for h in seats if _covers(h["membershipStartDate"], h["membershipEndDate"], self.day)), None)
        first = min((_d(h["membershipStartDate"]) for h in seats), default=None)
        shown = next((n for n in v.get("nameHistory", []) if _covers(n["startDate"], n["endDate"], self.day)), None)
        posts = []
        for group, label in (("governmentPosts", "government"), ("oppositionPosts", "opposition"), ("otherPosts", "other")):
            for post in bio.get("value", {}).get(group, []) or []:
                if _covers(post.get("startDate"), post.get("endDate"), self.day):
                    posts.append({"name": post["name"], "kind": label, "since": (post.get("startDate") or "")[:10]})
        posts.sort(key=lambda p: not re.search(r"Leader|Prime Minister|Speaker|Chair|Secretary of State", p["name"]))
        committees = [c["name"] for c in bio.get("value", {}).get("committeeMemberships", []) or []
                      if _covers(c.get("startDate"), c.get("endDate"), self.day)]
        years = (self.day - first).days // 365 if first else None
        election = None
        if seat and house == 1:
            with contextlib.suppress(httpx.HTTPError, KeyError, ValueError, TypeError):
                election = await self.election(seat["membershipFromId"])
        return {
            "member_id": mid,
            "name": name,
            "display": (shown or {}).get("nameDisplayAs") or name,
            "party": party["name"] if party else None,
            "party_abbr": party["abbreviation"] if party else None,
            "party_colour": f"#{party['backgroundColour']}" if party and party.get("backgroundColour") else None,
            "constituency": seat["membershipFrom"] if seat and house == 1 else None,
            "house": "Lords" if house == 2 else "Commons",
            "mp_since": first.isoformat() if first else None,
            "years_in_commons": years,
            "posts": posts[:4],
            "committees": committees[:3],
            "photo": f"{MEMBERS}/Members/{mid}/Thumbnail",
            "election": election,
        }

    async def government_parties(self, people: list[tuple[str, str | None]]) -> set[str]:
        """Parties of the people (name, constituency) who held a government post on the sitting day."""
        found: set[str] = set()
        profiles = await asyncio.gather(*(self.profile(n, c) for n, c in people), return_exceptions=True)
        for p in profiles:
            if isinstance(p, dict) and p.get("party") and any(post["kind"] == "government" for post in p.get("posts", [])):
                found.add(p["party"])
        return found

    async def election(self, constituency_id: int) -> dict | None:
        """The last election in their seat before the sitting: result, majority, turnout."""
        rows = (await self._get(f"{MEMBERS}/Location/Constituency/{constituency_id}/ElectionResults")).get("value", [])
        past = [r for r in rows if _d(r.get("electionDate")) and _d(r["electionDate"]) <= self.day]
        if not past:
            return None
        r = max(past, key=lambda r: r["electionDate"])
        turnout = r.get("turnout") or 0
        return {"title": r.get("electionTitle"), "result": r.get("result"), "majority": r.get("majority"),
                "majority_pct": round(100 * r["majority"] / turnout, 1) if turnout and r.get("majority") else None,
                "turnout_pct": round(100 * turnout / r["electorate"], 1) if r.get("electorate") else None}

    async def recent_votes(self, mid: int, keywords: tuple[str, ...], days: int = 60) -> list[dict]:
        """Their recorded votes on the subject of the sitting in the weeks before it."""
        if not keywords:
            return []
        if (mid, keywords, days) in self.votes_cache:
            return self.votes_cache[(mid, keywords, days)]
        rows = await self._get(f"{VOTES}/divisions.json/membervoting", **{
            "queryParameters.memberId": mid,
            "queryParameters.startDate": (self.day - timedelta(days=days)).isoformat(),
            "queryParameters.endDate": (self.day - timedelta(days=1)).isoformat(),
            "queryParameters.take": 100})
        out = []
        for row in rows:
            division = row.get("PublishedDivision", {})
            title = division.get("Title", "")
            if any(k.lower() in title.lower() for k in keywords):
                out.append({"date": division.get("Date", "")[:10], "title": title,
                            "vote": "Aye" if row.get("MemberVotedAye") else "No",
                            "ayes": division.get("AyeCount"), "noes": division.get("NoCount"),
                            "division_id": division.get("DivisionId")})
        self.votes_cache[(mid, keywords, days)] = out[:3]
        return out[:3]

    async def divisions_on(self, day: str) -> list[dict]:
        rows = await self._get(f"{VOTES}/divisions.json/search", **{
            "queryParameters.startDate": day, "queryParameters.endDate": day, "queryParameters.take": 25})
        return sorted(rows, key=lambda r: r.get("Number", 0))

    async def division(self, division_id: int) -> dict:
        return await self._get(f"{VOTES}/division/{division_id}.json")


class Roster(Mapping):
    """person key -> {"member_id", "role", "party", "constituency"} for everyone looked up so far.
    A live view over `Members.cache`: the turn builder reads it, the server fills it as people appear."""

    def __init__(self, members: "Members"):
        self.members = members

    def _row(self, profile: dict) -> dict:
        posts = profile.get("posts") or []
        return {"member_id": profile.get("member_id"), "role": posts[0]["name"] if posts else None,
                "party": profile.get("party"), "constituency": profile.get("constituency")}

    def __getitem__(self, k: str) -> dict:
        profile = self.members.cache.get(k)
        if not profile:
            raise KeyError(k)
        return self._row(profile)

    def __iter__(self):
        return (k for k, v in self.members.cache.items() if v)

    def __len__(self):
        return sum(1 for v in self.members.cache.values() if v)
