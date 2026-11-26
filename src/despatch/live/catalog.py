"""Find sittings on parliamentlive.tv and bring one in to analyse live.

- `recent()`: the latest events listed on parliamentlive.tv (Commons and Lords).
- `search(day)`: events on a given day (chamber business by default).
- `week()`: events from a few days back to a few days ahead, grouped by day, each with its status
  (Replay, Live now, Starts 11:30). `WeekCache` keeps it for two minutes.
- `agenda(event)`: the order of business of an event, from its official speaker log, with how many
  people spoke in each item.
- `Importer`: downloads a window of an event (yt-dlp, a few seconds per minute of video) and registers
  it as a sitting. The analysis itself still runs live when the video is played.
"""

from __future__ import annotations

import asyncio
import html
import re
from datetime import date, datetime, timedelta, timezone

import httpx

from .feeds import ParliamentLiveLog
from .sessions import BERCOW, IMPORTED, ROOT, VIDEO_DIR, SessionConfig

BASE = "https://parliamentlive.tv"
EVENT = re.compile(r"/Event/Index/([0-9a-f-]{36})")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


async def recent(client: httpx.AsyncClient) -> list[dict]:
    """Latest events from the Commons and Lords landing pages."""
    out, seen = [], set()
    for house in ("Commons", "Lords"):
        res = await client.get(f"{BASE}/{house}", timeout=20)
        res.raise_for_status()
        for m in re.finditer(r'<a[^>]+href="[^"]*?/Event/Index/([0-9a-f-]{36})"[^>]*>(.*?)</a>', res.text, re.S):
            eid, text = m.group(1), _clean(m.group(2))
            if eid in seen or not text:
                continue
            seen.add(eid)
            m2 = re.match(r"^(\w+day (\d+ \w+ \d{4})) ([\d.]+ ?[ap]m) (.*?)(?: Play Event)?(?: \d+ of \d+)?$", text)
            if not m2:
                continue
            day = datetime.strptime(m2.group(2), "%d %B %Y").date()
            out.append({"id": eid, "house": house, "when": f"{m2.group(1)}, {m2.group(3).replace(' ', '')}",
                        "title": m2.group(4), "upcoming": day > datetime.now(timezone.utc).date()})
    out.sort(key=lambda e: e["upcoming"])
    return out


async def search(client: httpx.AsyncClient, day: str, house: str = "", business: str = "Chamber") -> list[dict]:
    d = date.fromisoformat(day).strftime("%d/%m/%Y")
    res = await client.get(f"{BASE}/Search", params={"Start": d, "End": d, "House": house, "Business": business},
                           timeout=30)
    res.raise_for_status()
    out, seen = [], set()
    for m in EVENT.finditer(res.text):
        eid = m.group(1)
        if eid in seen:
            continue
        seen.add(eid)
        thumb = re.search(r"asset/" + eid + r"_[^\"]*time=([^\"&]+)\"[^>]*alt=\"([^\"]*)\"", res.text)
        if thumb:
            start = thumb.group(1)
            out.append({"id": eid, "title": html.unescape(thumb.group(2)), "house": house or "",
                        "when": start[11:16] + " UTC", "start": start})
    return out


# -- the week on parliamentlive.tv (I2) --------------------------------------------------------
try:
    from zoneinfo import ZoneInfo
    UK = ZoneInfo("Europe/London")
except Exception:  # noqa: BLE001
    UK = timezone.utc
WHEN = re.compile(r"Start Time:\s*\w+day (\d{1,2} \w+ \d{4}) (\d{1,2})\.(\d{2})\s*([ap]m)", re.I)
UNTIL = re.compile(r"End Time:\s*(\d{1,2})\.(\d{2})\s*([ap]m)", re.I)


def _clock(h: str, m: str, ampm: str) -> tuple[int, int]:
    hour = int(h) % 12 + (12 if ampm.lower() == "pm" else 0)
    return hour, int(m)


def parse_search_page(text: str) -> list[dict]:
    """Events on one page of parliamentlive.tv/Search: id, channel (House of Commons, Westminster
    Hall, Lords Grand Committee…), UK start and end time, whether it has started, first item."""
    out = []
    for block in text.split('class="col-md-12 search-item"')[1:]:
        block = block.split("<hr />")[0]
        m = EVENT.search(block)
        clean = _clean(block)
        when = WHEN.search(clean)
        if not m or not when:
            continue
        day = datetime.strptime(when.group(1), "%d %B %Y").date()
        hour, minute = _clock(*when.group(2, 3, 4))
        start = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UK)
        until = UNTIL.search(clean)
        end = None
        if until:
            h, mi = _clock(*until.group(1, 2, 3))
            end = datetime(day.year, day.month, day.day, h, mi, tzinfo=UK)
        channel = re.search(r"<p><strong>(.*?)</strong></p>", block, re.S)
        channel = _clean(channel.group(1)) if channel else ""
        first = re.search(r"\d{2}:\d{2}:\d{2} (.+?)(?: Play item|$)", clean)
        out.append({"id": m.group(1), "channel": channel, "title": (first.group(1).strip() if first else "") or channel,
                    "house": "Lords" if "lords" in channel.lower() else "Commons",
                    "day": day.isoformat(), "start": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "start_local": f"{hour:02d}:{minute:02d}",
                    "end_local": end.strftime("%H:%M") if end else None,
                    "started": "Play event from start" in clean,
                    "business": first.group(1).strip() if first else None})
    return out


def status_of(ev: dict, now: datetime, live_ids: set[str]) -> dict:
    """Replay / Live now / Starts 11:30, with the label the drawer shows."""
    if ev["id"] in live_ids:
        return {"status": "live", "label": "Live now"}
    if ev.get("started"):
        return {"status": "replay", "label": "Replay"}
    start = datetime.fromisoformat(ev["start"].replace("Z", "+00:00"))
    if start <= now:
        return {"status": "due", "label": f"Due at {ev['start_local']}"}   # scheduled, not on air yet
    return {"status": "upcoming", "label": f"Starts {ev['start_local']}"}


def group_by_day(events: list[dict], today: date) -> list[dict]:
    """[{day, label: 'Today' | 'Yesterday' | 'Tomorrow' | 'Monday 23 November', events}], oldest first,
    each day's events by start time."""
    days: dict[str, list[dict]] = {}
    for ev in events:
        days.setdefault(ev["day"], []).append(ev)
    names = {today: "Today", today - timedelta(days=1): "Yesterday", today + timedelta(days=1): "Tomorrow"}
    out = []
    for day in sorted(days):
        d = date.fromisoformat(day)
        out.append({"day": day, "label": names.get(d, f"{d:%A} {d.day} {d:%B}"), "today": d == today,
                    "events": sorted(days[day], key=lambda e: (e["start"], e["channel"]))})
    return out


async def week(client: httpx.AsyncClient, back: int = 3, ahead: int = 4, business: str = "Chamber",
               now: datetime | None = None, event_info=None) -> dict:
    """parliamentlive.tv events from `back` days ago to `ahead` days on, grouped by day with a status.
    An event is live when it has started and its metadata has no actual end yet (one lookup per
    event that started in the last 18 hours)."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(UK).date()
    first, last = today - timedelta(days=back), today + timedelta(days=ahead)
    events, seen = [], set()
    for page in range(1, 9):       # 10 events a page
        res = await client.get(f"{BASE}/Search", timeout=30, params={
            "Start": first.strftime("%d/%m/%Y"), "End": last.strftime("%d/%m/%Y"), "House": "",
            "Business": business, "page": page})
        res.raise_for_status()
        found = [e for e in parse_search_page(res.text) if e["id"] not in seen]
        if not found:
            break
        seen.update(e["id"] for e in found)
        events += found
    if event_info is None:
        from .ingest import event_info
    recent = [e for e in events if e["started"]
              and (now - datetime.fromisoformat(e["start"].replace("Z", "+00:00"))).total_seconds() < 18 * 3600]

    async def on_air(e):
        try:
            info = await event_info(client, e["id"])
            return e["id"] if info.get("video_start") and not info.get("actual_end") else None
        except (httpx.HTTPError, ValueError, KeyError):
            return None
    live_ids = {x for x in await asyncio.gather(*map(on_air, recent)) if x}
    for e in events:
        e.update(status_of(e, now, live_ids))
        e["upcoming"] = e["status"] in ("upcoming", "due")
        e["when"] = f"{e['start_local']}" + (f"–{e['end_local']}" if e.get("end_local") else "")
    return {"from": first.isoformat(), "to": last.isoformat(), "today": today.isoformat(),
            "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "days": group_by_day(events, today)}


class WeekCache:
    """`week()` for a few minutes: the drawer opens often, parliamentlive.tv changes slowly."""

    def __init__(self, ttl: float = 120.0):
        self.ttl = ttl
        self.value: tuple[float, tuple, dict] | None = None
        self.lock = asyncio.Lock()

    async def get(self, client: httpx.AsyncClient, back: int, ahead: int, fresh: bool = False) -> dict:
        import time
        async with self.lock:
            if not fresh and self.value and self.value[1] == (back, ahead) and time.monotonic() - self.value[0] < self.ttl:
                return self.value[2]
            data = await week(client, back, ahead)
            self.value = (time.monotonic(), (back, ahead), data)
            return data


async def video_start(event_id: str) -> datetime:
    """UTC time of second 0 of the event's video (yt-dlp metadata)."""
    proc = await asyncio.create_subprocess_exec(
        str(ROOT / ".venv/bin/yt-dlp"), "--print", "timestamp", f"{BASE}/Event/Index/{event_id}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    return datetime.fromtimestamp(int(out.decode().strip().splitlines()[-1]), tz=timezone.utc)


async def agenda(client: httpx.AsyncClient, event_id: str) -> dict:
    start = await video_start(event_id)
    log = await ParliamentLiveLog(event_id, start.isoformat()).load(client)
    items, current = [], None
    for e in log.entries:
        if e.kind == "item" and re.match(r"^(Q\d+|T\d+)\.", e.label):
            continue          # a numbered question belongs to the heading above it
        if e.kind == "item" or (e.kind == "procedure" and e.label in ("Point of order", "Urgent question")):
            current = {"label": e.label, "utc": e.utc, "t": e.t, "speakers": [], "end_t": None}
            items.append(current)
        elif e.kind == "member" and current is not None and e.name not in current["speakers"]:
            current["speakers"].append(e.name)
    for a, b in zip(items, items[1:]):
        a["end_t"] = b["t"]
    if items:
        items[-1]["end_t"] = log.entries[-1].t + 60
    # keep business items, drop numbered oral questions folded into their heading
    shown = [i for i in items if i["speakers"]]
    return {"event": event_id, "video_start": start.isoformat(), "items": shown}


def speaker_on(day: str, house: str = "House of Commons") -> tuple[str, tuple | None]:
    """Who chairs (and a reference recording of their voice, if we have one). The name is only shown
    on the chair's card; identity does not depend on it. Fallback table for the Commons Speaker."""
    if "lords" in (house or "").lower():
        return "Lord Speaker", None
    if "westminster hall" in (house or "").lower() or "committee" in (house or "").lower():
        return "The Chair", None
    d = date.fromisoformat(day)
    if date(2009, 6, 22) <= d < date(2019, 11, 4):
        return "John Bercow", BERCOW
    if d >= date(2019, 11, 4):
        return "Lindsay Hoyle", None
    return "Mr Speaker", None


def government_on(day: str) -> tuple[str, ...]:
    """Fallback only: `government_for` derives it from the day's own data."""
    d = date.fromisoformat(day)
    if d >= date(2024, 7, 5):
        return ("Labour", "Labour (Co-op)")
    if d >= date(2010, 5, 11):
        return ("Conservative",) + (("Liberal Democrat",) if d < date(2015, 5, 8) else ())
    return ("Labour", "Labour (Co-op)")


async def government_for(client: httpx.AsyncClient, day: str, event_id: str | None, start_utc: str) -> tuple[str, ...]:
    """Parties in government on `day`: from the ministerial posts in the event's official log, else
    from the Members API posts of the people on its call list, else the fallback table."""
    from .identity import government_from_log, party_family
    from .members import Members
    if event_id:
        try:
            log = await ParliamentLiveLog(event_id, start_utc).load(client)
            found = government_from_log(log.entries)
            if found:
                return tuple(sorted(found))
            from .feeds import parse_label
            people = [(p["name"], p.get("constituency")) for p in map(parse_label, log.call_list + [e.label for e in log.entries])
                      if p.get("kind") == "member" and p.get("name")]
            people = list(dict.fromkeys(people))[:12]
            if people:
                found = await Members(client, day).government_parties(people)
                if found:
                    fams = {party_family(p) for p in found}
                    return tuple(sorted(fams | {f"{f} (Co-op)" for f in fams if f == "Labour"}))
        except (httpx.HTTPError, ValueError, KeyError):
            pass
    return government_on(day)


def refine_government(cfg: SessionConfig, feed) -> SessionConfig:
    """A sitting's government parties from its own log, when the log shows ministers."""
    from dataclasses import replace
    from .identity import government_from_log
    if cfg.mic or not cfg.uk_commons or feed is None:
        return cfg
    found = government_from_log(feed.entries)
    return replace(cfg, government_parties=tuple(sorted(found))) if found else cfg


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


async def follow(client: httpx.AsyncClient, event_id: str, title: str | None = None,
                 house: str | None = None) -> SessionConfig:
    """Register a parliamentlive.tv event as a sitting that the server streams itself (no download).
    Second 0 is the start of the event's video, like a yt-dlp download of the whole event."""
    from .ingest import event_info
    info = await event_info(client, event_id)
    if not info.get("video_start"):
        raise RuntimeError("the event has not started")
    begin = datetime.fromisoformat(info["video_start"].replace("Z", "+00:00"))
    day = begin.date().isoformat()
    title = title or "Live sitting"
    house = house or "House of Commons"
    chair, chair_voice = speaker_on(day, house)
    start = begin.strftime("%Y-%m-%dT%H:%M:%SZ")
    cfg = SessionConfig(
        id=f"{day}-{slug(title)}-{begin:%H%M}-live", title=title, house=house, date=day,
        clip_start_utc=start, video="", parliamentlive_event=event_id,
        chair=chair, government_parties=await government_for(client, day, event_id, start),
        briefing=f"{house}, {begin:%A %d %B %Y}. Business: {title}.",
        voice_refs={"Mr Speaker": chair_voice} if chair_voice else {}, imported=True,
        live=not info.get("actual_end"))
    cfg.save()
    return cfg


class Importer:
    """One download at a time; progress is polled by the dashboard."""

    def __init__(self):
        self.jobs: dict[str, dict] = {}

    def status(self, job_id: str) -> dict | None:
        return self.jobs.get(job_id)

    def start(self, event_id: str, title: str, house: str, video_start_utc: str, from_t: float, minutes: float) -> dict:
        begin = datetime.fromisoformat(video_start_utc) + timedelta(seconds=from_t)
        day = begin.date().isoformat()
        sid = f"{day}-{slug(title)}-{begin:%H%M}"
        job = {"id": sid, "state": "downloading", "progress": 0.0, "message": "Starting download", "session": None}
        self.jobs[sid] = job
        asyncio.create_task(self._run(job, event_id, title, house, begin, from_t, minutes))
        return job

    async def _run(self, job, event_id, title, house, begin, from_t, minutes):
        sid = job["id"]
        video = f"import_{sid}.mp4"
        to_t = from_t + minutes * 60
        import shutil
        import static_ffmpeg
        from .ingest import audio_rendition, event_info, play, video_rendition
        static_ffmpeg.add_paths()
        try:
            VIDEO_DIR.mkdir(parents=True, exist_ok=True)
            # The same HLS archive and clock the live ingest uses: second 0 is the event's video_start, the
            # clock of the official speaker log. (yt-dlp's --download-sections counts from another origin:
            # a clip of a statement came back three hours later in the day.)
            async with httpx.AsyncClient(follow_redirects=True, headers={"User-Agent": "Marx/0.1"}) as client:
                info = await event_info(client, event_id)
                stream = await play(client, event_id)
                master = (await client.get(stream["master"], timeout=15)).text
            video_url = video_rendition(stream["master"], master) or stream["master"]
            audio_url = audio_rendition(stream["master"], master)
            origin = datetime.fromisoformat(info["video_start"].replace("Z", "+00:00")) if info.get("video_start") else begin - timedelta(seconds=from_t)
            seek = max(0.0, (begin - origin).total_seconds())
            cmd = [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-y",
                   "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "10",
                   "-ss", f"{seek:.2f}", "-i", video_url, "-ss", f"{seek:.2f}", "-i", audio_url,
                   "-t", f"{to_t - from_t:.2f}", "-map", "0:v:0?", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart", str(VIDEO_DIR / video)]
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.STDOUT)
            async for raw in proc.stdout:
                line = raw.decode(errors="ignore")
                m = re.search(r"time=(\d+):(\d+):(\d+)", line)   # ffmpeg progress
                if m:
                    done = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
                    job["progress"] = min(0.99, done / (to_t - from_t))
                    job["message"] = f"Downloading video: {int(job['progress'] * 100)}%"
            await proc.wait()
            if proc.returncode != 0 or not (VIDEO_DIR / video).exists():
                raise RuntimeError("the download failed")
            day = begin.date().isoformat()
            chair, chair_voice = speaker_on(day, house)
            start = begin.strftime("%Y-%m-%dT%H:%M:%SZ")
            async with httpx.AsyncClient(follow_redirects=True, headers={"User-Agent": "Marx/0.1"}) as client:
                government = await government_for(client, day, event_id, start)
            cfg = SessionConfig(
                id=sid, title=title, house=house or "House of Commons", date=day,
                clip_start_utc=begin.strftime("%Y-%m-%dT%H:%M:%SZ"), video=video,
                parliamentlive_event=event_id, chair=chair, government_parties=government,
                briefing=f"{house or 'House of Commons'}, {begin:%A %d %B %Y}. Business: {title}.",
                voice_refs={"Mr Speaker": chair_voice} if chair_voice else {}, imported=True)
            cfg.save()
            job.update(state="ready", progress=1.0, message="Ready", session=sid)
        except Exception as error:   # surface the reason in the dashboard
            job.update(state="failed", message=f"Could not import: {error}")
