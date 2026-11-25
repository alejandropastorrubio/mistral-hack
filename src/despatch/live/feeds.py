"""Official "who holds the floor" feeds.

The Commons broadcast team keeps the Annunciator up to date: who is speaking, from what
time, and procedural moments (divisions, points of order). It is the official identity
signal, independent from the audio.

- `ParliamentNowFeed`: sittings that are live now (https://now-api.parliament.uk).
- `ParliamentLiveLog`: archived sittings. parliamentlive.tv keeps the same timeline as an
  event log. The replay only reveals entries once playback has reached them (no look-ahead).

Both give `FloorEntry` items with `t`, seconds from the start of our video.
"""

from __future__ import annotations

import asyncio
import html
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

import httpx

PROCEDURE = re.compile(r"^(Division( result)?|Point of [Oo]rder|Business statement|Speaker's statement|"
                       r"Urgent [Qq]uestion|Ministerial [Ss]tatement|Adjournment|Ten Minute Rule.*|Prayers)$")
MEMBER = re.compile(r"^(?P<name>.+?)(?: MP)?(?:, (?P<role>[^()]+?))? \((?P<constituency>[^()]+), (?P<party>[^,()]+(?: \([^()]+\))?)\)$")
HONORIFIC = re.compile(r"^(Rt Hon\.? |The Rt Hon\.? )")
# House of Lords: 'Baroness Blake of Leeds (Labour)', 'Lord X, Minister of State (Conservative)',
# 'The Lord Bishop of Leicester (Bishops)', 'Viscount Goschen (Conservative)'
PEER = re.compile(r"^(?P<name>(?:The )?(?:Lord|Baroness|Viscount|Earl|Countess|Lady|Duke|Marquess|Lord Bishop|Bishop)\b[^,()]*?)"
                  r"(?:, (?P<role>[^()]+?))? \((?P<party>[^,()]+)\)$")
LORDS_CHAIR = re.compile(r"\b(Lord Speaker|Deputy Speaker|Chairman of Committees|Deputy Chairman|Senior Deputy Speaker)\b")


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


@dataclass
class FloorEntry:
    t: float                  # seconds from video start
    utc: str
    kind: str                 # member | chair | procedure | item
    label: str                # as published
    name: str | None = None   # member name without "Rt Hon"/"MP"
    role: str | None = None
    constituency: str | None = None
    party: str | None = None
    member_id: int | None = None

    def event(self, session: str) -> dict:
        return {"type": "floor", "session": session, "source": "annunciator", **asdict(self)}


def parse_label(label: str) -> dict:
    label = re.sub(r"\s+", " ", label).strip()
    if re.match(r"^(Mr|Madam) (Deputy )?Speaker$", label) or label.startswith(("Chairman of Ways", "Deputy Speaker")):
        return {"kind": "chair", "name": label}
    if PROCEDURE.match(label):
        return {"kind": "procedure"}
    if re.match(r"^(The )?(Lord Speaker|Deputy Speaker|Chairman of Committees|Deputy Chairman)\b", label) or \
            re.search(r"\(in the Chair\)$", label):
        return {"kind": "chair", "name": label}
    label = re.sub(r"^Amdt:? ?[\w.]+ ", "", label)     # 'Amdt: 66 Baroness Cass (Crossbench)': the mover speaks
    m = PEER.match(label)
    if m:
        role = m["role"].strip() if m["role"] else None
        return {"kind": "chair" if role and LORDS_CHAIR.search(role) else "member", "name": m["name"].strip(),
                "role": role, "constituency": None, "party": m["party"].strip()}
    m = MEMBER.match(label)
    if m:
        name = HONORIFIC.sub("", m["name"]).replace(" KC", "").replace(" QC", "").strip()
        if " MP," in name:      # "Jim McMahon MP, Parliamentary Under-Secretary" with no constituency
            name, role = name.split(" MP,", 1)
            return {"kind": "member", "name": name.strip(), "role": role.strip(), "constituency": None, "party": None}
        return {"kind": "member", "name": name, "role": m["role"], "constituency": m["constituency"],
                "party": m["party"]}
    return {"kind": "item"}


class FloorFeed:
    """A timeline of floor entries, queried without looking ahead of `now`."""

    def __init__(self):
        self.entries: list[FloorEntry] = []

    def revealed(self, until: float, since: float = float("-inf")) -> list[FloorEntry]:
        """Entries published in (since, until]: what a live feed would have shown by `until`."""
        return [e for e in self.entries if since < e.t <= until]

    def holder_at(self, t: float, now: float) -> FloorEntry | None:
        """Who held the floor at second `t`, using only what was published by `now`."""
        held = None
        for e in self.entries:
            if e.t > min(t, now):
                break
            if e.kind in ("member", "chair"):
                held = e
            elif e.kind == "procedure" and e.label == "Division":
                held = None   # the House is voting; nobody holds the floor
        return held

    def in_division(self, now: float) -> bool:
        """True while the House is voting (a "Division" entry is the latest revealed event)."""
        last = None
        for e in self.entries:
            if e.t > now:
                break
            if e.kind in ("member", "chair", "procedure"):
                last = e
        return bool(last and last.kind == "procedure" and last.label == "Division")

    def mentioned_near(self, name_key: str, t: float, now: float, window: float = 20.0) -> bool:
        return any(e.kind in ("member", "chair") and key(e.name) == name_key and abs(e.t - t) <= window
                   for e in self.entries if e.t <= now)


class ParliamentLiveLog(FloorFeed):
    """Speaker log of a parliamentlive.tv event: archived, or live (call `refresh` every few seconds)."""

    def __init__(self, event_id: str, clip_start_utc: str):
        super().__init__()
        self.event_id = event_id
        self.start = utc(clip_start_utc)
        self.call_list: list[str] = []   # who is down to speak, in order (GetShareVideo `stacks`)

    async def load(self, client: httpx.AsyncClient) -> "ParliamentLiveLog":
        if not self.call_list:
            try:
                res = await client.get(f"https://www.parliamentlive.tv/Event/GetShareVideo/{self.event_id}", timeout=20)
                res.raise_for_status()
                self.call_list = [s["iasDisplayAs"] for s in res.json().get("stacks") or [] if s.get("iasDisplayAs")]
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                pass
        res = await client.get(f"https://parliamentlive.tv/Event/Logs/{self.event_id}", timeout=20)
        res.raise_for_status()
        rows = re.findall(r'data-time="([^"]+)".*?<header class="stack-item">(.*?)</header>', res.text, re.S)
        entries = []
        for stamp, body in rows:
            label = html.unescape(re.sub(r"<[^>]+>", " ", body))
            label = re.sub(r"\s+", " ", label).strip()
            t = (utc(stamp) - self.start).total_seconds()
            entries.append(FloorEntry(t=t, utc=stamp, label=label, **parse_label(label)))
        self.entries = sorted(entries, key=lambda e: e.t)
        return self

    refresh = load   # a live event's log grows as the broadcast team logs each speaker


class ParliamentNowFeed:
    """The Annunciator screens (now-api.parliament.uk): current business and, when shown, the member.

    Checked on real data: it names the business ("PRIME MINISTER'S QUESTIONS") and sometimes a
    member, but does not change with every speaker, so it gives context, not turn-by-turn identity.
    """

    URL = "https://now-api.parliament.uk/api/Message/message/{house}/{when}"

    def __init__(self, house: str = "CommonsMain"):
        self.house = house

    async def message(self, client: httpx.AsyncClient, when: str = "current") -> dict:
        res = await client.get(self.URL.format(house=self.house, when=when), timeout=10)
        res.raise_for_status()
        return res.json()

    @staticmethod
    def parse(msg: dict) -> dict:
        """{'business': 'PRIME MINISTER'S QUESTIONS', 'member': {...} | None, 'type': 'Debate', 'since': ...}"""
        for slide in msg.get("slides", []):
            lines = sorted(slide.get("lines", []), key=lambda l: l.get("displayOrder", 0))
            business = " ".join((l.get("content") or "").strip() for l in lines
                                if l.get("contentType") != "Member" and (l.get("content") or "").strip())
            member = next((l["member"] for l in lines if l.get("member")), None)
            if business or member:
                return {"type": slide.get("type"), "business": business or None, "since": slide.get("speakerTime") or slide.get("slideTime"),
                        "member": {"id": member["id"], "name": member.get("nameDisplayAs"),
                                   "party": (member.get("latestParty") or {}).get("name")} if member else None}
        return {"type": None, "business": None, "since": None, "member": None}


def key(name: str | None) -> str:
    """Comparable key for a person's name: 'Rt Hon Sir Edward Leigh MP' -> 'edwardleigh'."""
    if not name:
        return ""
    name = re.sub(r"\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC|Lord|Baroness)\b\.?", " ", name)
    return re.sub(r"[^a-z]", "", name.lower())
