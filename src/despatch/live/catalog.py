"""Find sittings on parliamentlive.tv and bring one in to analyse live.

- `recent()`: the latest events listed on parliamentlive.tv (Commons and Lords).
- `search(day)`: events on a given day (chamber business by default).
- `agenda(event)`: the order of business of an event, from its official speaker log, with how many
  people spoke in each item.
- `Importer`: downloads a window of an event (yt-dlp, a few seconds per minute of video) and registers
  it as a sitting. The analysis itself still runs live when the video is played.
- `Importer.start_url`: the same for any public media URL yt-dlp understands. `validate_import_url` keeps
  the server from fetching its own network (SSRF); `classify_import_error` tells a site that blocks
  server downloads (bot checks, datacenter IPs) from other failures, and points to the two fallbacks that
  never download on the server: browser tab audio capture and a local file upload.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import html
import ipaddress
import math
import os
import re
import shutil
import socket
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from . import sessions as _sessions
from .feeds import ParliamentLiveLog, is_lords
from .sessions import (
    BERCOW,
    COUNTRY_TIMEZONES,
    LANGUAGE_COUNTRIES,
    ROOT,
    VIDEO_DIR,
    SessionConfig,
    fact_check_sources,
)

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
            title = html.unescape(thumb.group(2))
            chamber = title if title in ("House of Commons", "House of Lords") else house
            out.append({"id": eid, "title": title, "house": chamber,
                        "when": start[11:16] + " UTC", "start": start})
    return out


async def video_metadata(event_id: str) -> tuple[datetime, str]:
    """UTC time of second zero and the broadcaster's event title."""
    proc = await asyncio.create_subprocess_exec(
        str(ROOT / ".venv/bin/yt-dlp"), "--print", "%(timestamp)s\t%(title)s", f"{BASE}/Event/Index/{event_id}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    timestamp, title = out.decode().strip().splitlines()[-1].split("\t", 1)
    return datetime.fromtimestamp(int(timestamp), tz=timezone.utc), title


async def agenda(client: httpx.AsyncClient, event_id: str) -> dict:
    start, title = await video_metadata(event_id)
    house = title if title in ("House of Lords", "House of Commons") else ""
    log = await ParliamentLiveLog(event_id, start.isoformat(), house).load(client)
    items, current = [], None
    for e in log.entries:
        if e.kind == "item" and re.match(r"^(Q\d+|T\d+)\.", e.label):
            continue          # a numbered question belongs to the heading above it
        if e.kind == "item" or (e.kind == "procedure" and e.label in ("Point of order", "Urgent question")):
            current = {"label": e.label, "display_label": re.sub(r"^Debate - ", "", e.label), "utc": e.utc, "t": e.t, "speakers": [], "end_t": None}
            items.append(current)
        elif e.kind == "member" and current is not None and e.name not in current["speakers"]:
            current["speakers"].append(e.name)
    for a, b in zip(items, items[1:]):
        a["end_t"] = b["t"]
    if items:
        items[-1]["end_t"] = log.entries[-1].t + 60
    # keep business items, drop numbered oral questions folded into their heading
    shown = [i for i in items if i["speakers"]]
    return {"event": event_id, "title": title, "house": house, "video_start": start.isoformat(),
            "timezone": "Europe/London", "items": shown}


def speaker_on(day: str) -> tuple[str, tuple | None]:
    d = date.fromisoformat(day)
    if date(2009, 6, 22) <= d < date(2019, 11, 4):
        return "John Bercow", BERCOW
    if d >= date(2019, 11, 4):
        return "Lindsay Hoyle", None
    return "Mr Speaker", None


def government_on(day: str) -> tuple[str, ...]:
    d = date.fromisoformat(day)
    if d >= date(2024, 7, 5):
        return ("Labour", "Labour (Co-op)")
    if d >= date(2010, 5, 11):
        return ("Conservative",) + (("Liberal Democrat",) if d < date(2015, 5, 8) else ())
    return ("Labour", "Labour (Co-op)")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


def hms(seconds: float) -> str:
    return f"{int(seconds // 3600):02d}:{int(seconds % 3600 // 60):02d}:{int(seconds % 60):02d}"


def max_upload_mb() -> int:
    """Largest upload or URL download, in MB (DESPATCH_MAX_UPLOAD_MB, read on every call)."""
    try:
        return max(1, int(os.getenv("DESPATCH_MAX_UPLOAD_MB", "250")))
    except ValueError:
        return 250


def max_import_minutes() -> float:
    """Longest stretch a link import downloads, in minutes (DESPATCH_MAX_IMPORT_MINUTES, read on every call):
    the cap for "the whole recording" too."""
    try:
        return float(max(1, int(os.getenv("DESPATCH_MAX_IMPORT_MINUTES", "300"))))
    except ValueError:
        return 300.0


async def _output_lines(stream, chunk: int = 65536):
    """Non-empty lines of a process's output, split on \\n and on the \\r ffmpeg ends its progress lines with,
    read in chunks so a long run of progress updates never trips asyncio's line-length limit."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")   # a title's Cyrillic may span two chunks
    pending = ""
    while True:
        data = await stream.read(chunk)
        if not data:
            break
        parts = re.split(r"[\r\n]", pending + decoder.decode(data))
        pending = parts.pop()
        for part in parts:
            if part.strip():
                yield part.rstrip()
    if pending.strip():
        yield pending.rstrip()


def unique_session_id(base: str) -> str:
    """`base`, or `base-2`, `base-3`... when a sitting with that id is already saved or built in."""
    sid, n = base, 1
    while (_sessions.IMPORTED / f"{sid}.json").exists() or sid in _sessions.BUILT_IN:
        n += 1
        sid = f"{base}-{n}"
    return sid


# -- importing any public media URL ---------------------------------------------------------------
_BLOCKED_HOSTS = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback", "metadata",
                  "metadata.google.internal", "instance-data"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa", ".lan")


def _host_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a host names literally, including the forms a resolver accepts (2130706433, 0x7f.1)."""
    try:
        return ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    if re.fullmatch(r"[0-9a-fx.]+", host) and any(c.isdigit() for c in host):
        with contextlib.suppress(OSError):
            return ipaddress.ip_address(socket.inet_aton(host))
    return None


def _unsafe_ip(ip) -> bool:
    mapped = getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
    if mapped is not None and _unsafe_ip(mapped):
        return True
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
            or ip.is_unspecified or not ip.is_global)


def validate_import_url(raw_url: str) -> str:
    """A public http(s) URL that is safe to hand to yt-dlp, or ValueError saying why not."""
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("Paste the address of a video or audio page.")
    if url.startswith("-"):
        raise ValueError("That is not a web address.")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port                                            # noqa: B018  (raises on a bad port)
    except ValueError as error:
        raise ValueError(f"That is not a valid web address ({error}).") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("Only http:// and https:// addresses can be imported.")
    if not host:
        raise ValueError("That address has no host name.")
    host = host.lower().rstrip(".")
    if not host or host.startswith("-") or any(c.isspace() for c in host):
        raise ValueError("That address has no valid host name.")
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        raise ValueError("Addresses on this server's own network cannot be imported.")
    ip = _host_ip(host)
    if ip is not None and _unsafe_ip(ip):
        raise ValueError("Private, local and reserved network addresses cannot be imported.")
    if ip is None and "." not in host:
        raise ValueError("Use the full public address of the page (for example https://example.com/video).")
    return url


_BLOCK_SIGNS = (
    "confirm you're not a bot", "confirm you’re not a bot", "confirm you are not a bot", "not a bot",
    "sign in to confirm", "sign in to view", "http error 403", "http error 429", "too many requests",
    "cookies", "login required", "log in", "logged-in", "private video", "members-only", "drm",
    "available in your country", "geo restrict", "geo-restrict", "blocked", "forbidden",
    "requested content is not available", "captcha",
    "age-restricted", "age restricted",
)
FALLBACK_HINT = ("Use Listen to a browser tab instead: open the video in Chrome or Edge, start the analysis and "
                 "share that tab with its audio (it is captured live in your browser, with no server download). "
                 "Or download the file yourself and use Upload an audio or video file.")


def _last_error_line(output: str) -> str:
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    errors = [line for line in lines if line.upper().startswith("ERROR")]
    line = (errors or lines or [""])[-1]
    line = re.sub(r"^ERROR:\s*", "", line, flags=re.I)
    return line[:300]


def classify_import_error(output: str) -> tuple[str, str, str]:
    """(code, message, fallback_hint) for what yt-dlp printed: "blocked" when the site refuses server
    downloads (bot checks, datacenter IPs, sign-in, geo or DRM walls), "failed" otherwise."""
    low = (output or "").lower()
    if any(sign in low for sign in _BLOCK_SIGNS):
        return ("blocked",
                "This site blocked the download from our server. Many video sites refuse downloads from cloud "
                "and datacenter servers, or ask for a sign-in, a bot check or a different country.",
                FALLBACK_HINT)
    detail = _last_error_line(output)
    message = f"The download failed: {detail}" if detail else "The download failed."
    return "failed", message, ("If the page plays in your browser, " + FALLBACK_HINT[0].lower() + FALLBACK_HINT[1:])


def _yt_dlp_bin() -> str:
    local = ROOT / ".venv/bin/yt-dlp"
    if local.exists():
        return str(local)
    found = shutil.which("yt-dlp")
    if found:
        return found
    raise RuntimeError("yt-dlp is not installed")


def _ffmpeg_on_path():
    if shutil.which("ffmpeg"):
        return
    with contextlib.suppress(Exception):
        import static_ffmpeg
        static_ffmpeg.add_paths()


def _media_briefing(what: str, when: datetime, country: str) -> str:
    return (f"{what}, imported on {when:%d %B %Y}. Nothing is known about the speakers in advance: they are identified from "
            f"what they say. Facts should be checked against {fact_check_sources(country)} using the selected evidence cutoff.")


IMPORT_MODES = ("live", "batch")


def _clean_bias(raw) -> tuple[str, ...]:
    """Distinct, non-empty context-bias terms, in order."""
    if isinstance(raw, str):
        raw = re.split(r"[,\n]", raw)
    out: list[str] = []
    for term in raw or ():
        term = str(term or "").strip()
        if term and term not in out:
            out.append(term)
    return tuple(out[:40])


class Importer:
    """Downloads that become sittings. Each job is a plain dict the dashboard polls (or watches through
    `job_manager`, a jobs.JobManager, when one is given). `on_session_ready(cfg, mode, job)` runs once the
    sitting is saved and before the job reads as ready: poster frame, duration, a batch analysis."""

    def __init__(self, job_manager=None, on_session_ready=None):
        self.jobs: dict[str, dict] = {}
        self.tasks: set[asyncio.Task] = set()
        self.job_tasks: dict[str, asyncio.Task] = {}
        self.job_manager = job_manager
        self.on_session_ready = on_session_ready
        self._last_notified: dict[str, int] = {}
        self._preparing: set[str] = set()

    def _spawn(self, coro, job_id: str | None = None):
        task = asyncio.create_task(coro)
        self.tasks.add(task)              # keep a reference: a bare task can be garbage-collected mid-download
        task.add_done_callback(self.tasks.discard)
        if job_id is not None:
            self.job_tasks[job_id] = task
            task.add_done_callback(lambda _t: self.job_tasks.pop(job_id, None))
        return task

    def _publish_job(self, job: dict, *, kind: str, title: str) -> None:
        if self.job_manager is None:
            return
        try:
            self.job_manager.register_external(job, kind=kind, title=title)
        except Exception:            # watching jobs is a nicety: it never stops an import
            pass

    def _notify(self, job: dict, *, force: bool = True) -> None:
        if self.job_manager is None:
            return
        if not force:                # progress lines come many times a second: tell watchers once per percent
            pct = int((job.get("progress") or 0.0) * 100)
            if self._last_notified.get(job["id"]) == pct:
                return
            self._last_notified[job["id"]] = pct
        try:
            self.job_manager.notify_external(job)
        except Exception:
            pass

    def _finish(self, job: dict, **fields) -> None:
        job.update(**fields)
        if "stage" not in fields and fields.get("state") in ("ready", "failed", "cancelled"):
            job["stage"] = fields["state"]
        self._last_notified.pop(job["id"], None)
        self._notify(job)

    async def _session_ready(self, cfg: SessionConfig, mode: str, job: dict) -> None:
        if self.on_session_ready is None:
            return
        self._preparing.add(job["id"])
        try:
            job["stage"] = "preparing"
            job["message"] = "Preparing the sitting"
            self._notify(job)
            try:
                await self.on_session_ready(cfg, mode, job)
            except asyncio.CancelledError:
                raise
            except Exception:            # a missing poster frame or a batch that could not start never fails the import
                pass
        finally:
            self._preparing.discard(job["id"])

    def status(self, job_id: str) -> dict | None:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> dict | None:
        """Stop a download in progress. The job reads as cancelled; finished jobs are returned unchanged."""
        job = self.jobs.get(job_id)
        if job is None:
            return None
        if job_id in getattr(self, "_preparing", ()) or job.get("stage") == "preparing":
            return job
        task = self.job_tasks.get(job_id)
        if job.get("state") == "downloading":
            if task is not None and not task.done():
                task.cancel()
            self._finish(job, state="cancelled", message="Cancelled")
        return job

    def start(self, event_id: str, title: str, house: str, video_start_utc: str, from_t: float, minutes: float) -> dict:
        begin = datetime.fromisoformat(video_start_utc) + timedelta(seconds=from_t)
        day = begin.date().isoformat()
        sid = f"{day}-{slug(title)}-{begin:%H%M}"
        job = {"id": sid, "state": "downloading", "stage": "downloading", "progress": 0.0,
               "message": "Starting download", "session": None}
        self.jobs[sid] = job
        self._publish_job(job, kind="import_parliamentlive", title=title or sid)
        self._spawn(self._run(job, event_id, title, house, begin, from_t, minutes), sid)
        return job

    async def _run(self, job, event_id, title, house, begin, from_t, minutes):
        sid = job["id"]
        video = f"import_{sid}.mp4"
        to_t = from_t + minutes * 60
        try:
            import static_ffmpeg
            static_ffmpeg.add_paths()
            cmd = [str(ROOT / ".venv/bin/yt-dlp"), "--newline", "-f", "bv*[height<=576]+ba/bv*+ba/b",
                   "--download-sections", f"*{hms(from_t)}-{hms(to_t)}", "--merge-output-format", "mp4",
                   "-o", str(VIDEO_DIR / video), "--force-overwrites", f"{BASE}/Event/Index/{event_id}"]
            VIDEO_DIR.mkdir(parents=True, exist_ok=True)
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.STDOUT)
            async for raw in proc.stdout:
                line = raw.decode(errors="ignore")
                m = re.search(r"time=(\d+):(\d+):(\d+)", line)   # ffmpeg progress while cutting the section
                if m:
                    done = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
                    job["progress"] = min(0.99, done / (to_t - from_t))
                    job["message"] = f"Downloading video: {int(job['progress'] * 100)}%"
                    self._notify(job, force=False)
            await proc.wait()
            if proc.returncode != 0 or not (VIDEO_DIR / video).exists():
                raise RuntimeError("the download failed")
            day = begin.date().isoformat()
            lords = is_lords(house or title)
            house = house or ("House of Lords" if lords else "House of Commons")
            chair, chair_voice = ("Lord Speaker", None) if lords else speaker_on(day)
            cfg = SessionConfig(
                id=sid, title=title, house=house, date=day,
                clip_start_utc=begin.strftime("%Y-%m-%dT%H:%M:%SZ"), video=video,
                parliamentlive_event=event_id, chair=chair, government_parties=government_on(day),
                uk_commons=not lords, briefing=f"{house}, {begin:%A %d %B %Y}. Business: {title}.",
                voice_refs={"Mr Speaker": chair_voice} if chair_voice else {}, imported=True)
            cfg.save()
            await self._session_ready(cfg, "live", job)
            self._finish(job, state="ready", progress=1.0, message="Ready", session=sid)
        except asyncio.CancelledError:
            with contextlib.suppress(OSError):
                (VIDEO_DIR / video).unlink(missing_ok=True)
            if job.get("state") != "cancelled":
                self._finish(job, state="cancelled", message="Cancelled")
            raise
        except Exception as error:   # surface the reason in the dashboard
            self._finish(job, state="failed", message=f"Could not import: {error}")

    # -- any public media URL ---------------------------------------------------------------------
    def start_url(self, url: str, *, title: str = "", source_language: str = "en", country: str = "",
                  layout: str = "single", minutes: float | str | None = 30.0, start_minute: float = 0.0,
                  format: str | None = None, question: str = "",
                  stance_for: str = "", stance_against: str = "", briefing: str = "",
                  context_bias: tuple[str, ...] | list[str] = (), mode: str = "live",
                  as_of: str | None = None, evidence_mode: str | None = None) -> dict:
        """Download `minutes` of a public video or audio page, from `start_minute`, and register it as a
        sitting. `minutes` "all" (or None) takes the whole recording; either way at most
        `max_import_minutes()` are downloaded.
        ValueError for an unsafe URL or an unsupported language, country, layout, format or mode.
        mode "batch" analyses the whole recording once it is saved (through `on_session_ready`)."""
        clean_url = validate_import_url(url)
        source_language = (source_language or "en").strip().lower()
        if source_language not in LANGUAGE_COUNTRIES:
            raise ValueError(f"Unsupported language: {source_language}")
        country = (country or LANGUAGE_COUNTRIES[source_language]).strip().lower()
        if country not in COUNTRY_TIMEZONES:
            raise ValueError(f"Unsupported country: {country}")
        layout = (layout or "single").strip().lower()
        if layout not in ("single", "split"):
            raise ValueError(f"Unsupported layout: {layout}")
        mode = (mode or "live").strip().lower()
        if mode not in IMPORT_MODES:
            raise ValueError(f"Unsupported mode: {mode}")
        format = (format or "").strip().lower() or None
        if format is not None and format not in _sessions.FORMATS:
            raise ValueError(f"Unsupported format: {format}")
        cap = max_import_minutes()
        whole = minutes is None or (isinstance(minutes, str) and minutes.strip().lower() == "all")
        try:
            asked, start = (cap if whole else float(minutes)), float(start_minute or 0)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid minutes: {minutes!r} from {start_minute!r}") from None
        if not (math.isfinite(asked) and math.isfinite(start)):
            raise ValueError(f"Invalid minutes: {minutes!r} from {start_minute!r}")
        minutes, start_minute = min(cap, max(1.0, asked)), max(0.0, start)
        stance_for, stance_against = (stance_for or "").strip()[:60], (stance_against or "").strip()[:60]
        options = {
            "format": format or ("debate" if layout == "split" else "briefing"),
            "question": (question or "").strip() or None,
            "stance_labels": ((stance_for or "For", stance_against or "Against")
                              if stance_for or stance_against else None),
            "briefing": (briefing or "").strip(),
            "context_bias": _clean_bias(context_bias),
            "dates": _sessions.recording_dates(as_of, evidence_mode),
            "mode": mode,
        }
        title = (title or "").strip()[:80]
        now = datetime.now(timezone.utc)
        host = urlsplit(clean_url).hostname or "web"
        sid = unique_session_id(f"{now:%Y-%m-%d}-url-{slug(title or host) or 'media'}-{now:%H%M%S}")
        while sid in self.jobs:
            sid = unique_session_id(f"{sid}-{len(self.jobs) + 1}")
        job = {"id": sid, "state": "downloading", "stage": "downloading", "progress": 0.0,
               "message": "Starting download", "session": None,
               "error_code": None, "fallback_hint": None}
        self.jobs[sid] = job
        self._publish_job(job, kind="import_url", title=title or host)
        self._spawn(self._run_url(job, clean_url, title, source_language, country, layout, minutes, now, options,
                                  start_minute=start_minute), sid)
        return job

    async def _run_url(self, job, clean_url, title, source_language, country, layout, minutes, now, options=None,
                       start_minute=0.0):
        options = options or {}
        sid = job["id"]
        video = f"url_{sid}.mp4"
        target = VIDEO_DIR / video
        tail: list[str] = []
        found_title = ""
        begin, window = start_minute * 60, minutes * 60
        expected = window            # seconds the section should last; shortened once yt-dlp says the duration
        try:
            _ffmpeg_on_path()
            # --print implies --quiet, which yt-dlp passes on to ffmpeg as -loglevel quiet: --no-quiet keeps
            # ffmpeg's time= progress while it cuts the section. The format prefers <=576p even when the site
            # only offers combined audio+video formats (Rutube), so a long recording is not fetched in 720p.
            cmd = [_yt_dlp_bin(), "--no-playlist", "--newline", "--progress", "--no-warnings", "--no-quiet",
                   "-f", "bv*[height<=576]+ba/b[height<=576]/bv*+ba/b", "--merge-output-format", "mp4",
                   "--max-filesize", f"{max_upload_mb()}M",
                   "--download-sections", f"*{hms(begin)}-{hms(begin + window)}",
                   "--print", "before_dl:DESPATCH_DURATION:%(duration)s",
                   "--print", "after_move:DESPATCH_TITLE:%(title)s",
                   "-o", str(target), "--force-overwrites", "--", clean_url]
            VIDEO_DIR.mkdir(parents=True, exist_ok=True)
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.STDOUT)
            async for line in _output_lines(proc.stdout):
                if line.startswith("DESPATCH_TITLE:"):
                    found_title = line[len("DESPATCH_TITLE:"):].strip()
                    continue
                if line.startswith("DESPATCH_DURATION:"):
                    with contextlib.suppress(ValueError):
                        total = float(line[len("DESPATCH_DURATION:"):])
                        if total > begin:
                            expected = min(window, total - begin)
                    continue
                tail = (tail + [line])[-40:]
                pct = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
                at = re.search(r"time=(\d+):(\d+):(\d+)", line)       # ffmpeg, while cutting the section
                if pct:
                    job["progress"] = min(0.99, float(pct[1]) / 100)
                elif at:
                    done = int(at[1]) * 3600 + int(at[2]) * 60 + int(at[3])
                    job["progress"] = min(0.99, done / max(1.0, expected))
                else:
                    continue
                job["message"] = f"Downloading: {int(job['progress'] * 100)}%"
                self._notify(job, force=False)
            await proc.wait()
            if proc.returncode != 0 or not target.exists() or target.stat().st_size == 0:
                raise RuntimeError("yt-dlp did not produce a file")
        except asyncio.CancelledError:
            for partial in VIDEO_DIR.glob(f"url_{sid}*"):
                with contextlib.suppress(OSError):
                    partial.unlink()
            if job.get("state") != "cancelled":
                self._finish(job, state="cancelled", message="Cancelled")
            raise
        except Exception as error:   # surface the reason, and the fallbacks, in the dashboard
            for partial in VIDEO_DIR.glob(f"url_{sid}*"):
                with contextlib.suppress(OSError):
                    partial.unlink()
            output = "\n".join(tail) or str(error)
            code, message, hint = classify_import_error(output)
            self._finish(job, state="failed", error_code=code, message=message, fallback_hint=hint)
            return
        for leftover in VIDEO_DIR.glob(f"url_{sid}*"):         # fragments yt-dlp did not merge away
            if leftover.name != video:
                with contextlib.suppress(OSError):
                    leftover.unlink()
        host = urlsplit(clean_url).hostname or "Web media"
        name = (title or found_title or host).strip()[:80] or "Web media"
        extra = {}
        if options.get("question"):
            extra["question"] = options["question"]
        if options.get("stance_labels"):
            extra["stance_labels"] = tuple(options["stance_labels"])
        if options.get("context_bias"):
            extra["context_bias"] = tuple(options["context_bias"])
        try:
            cfg = SessionConfig(
                id=sid, title=name, house=host, date=now.date().isoformat(),
                clip_start_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), video=video, parliamentlive_event=None,
                chair="", government_parties=(), source_language=source_language, country=country,
                timezone=COUNTRY_TIMEZONES[country], uk_commons=False, mic=False, tab_audio=False, imported=True,
                voice_policy="open", layout=layout, **options.get("dates", {}),
                format=options.get("format") or ("debate" if layout == "split" else "briefing"),
                briefing=options.get("briefing") or _media_briefing(f"Media imported from {host} ({name})", now, country),
                **extra)
            cfg.save()
            await self._session_ready(cfg, options.get("mode") or "live", job)
        except asyncio.CancelledError:
            if job.get("state") != "cancelled":
                self._finish(job, state="cancelled", message="Cancelled")
            raise
        except Exception as error:
            self._finish(job, state="failed", error_code="failed", message=f"Could not save the sitting: {error}")
            return
        self._finish(job, state="ready", progress=1.0, message="Ready", session=sid)
