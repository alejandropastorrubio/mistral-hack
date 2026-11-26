"""Where a sitting's audio comes from. The server owns it: dashboards only watch.

Every source yields the same thing the browser used to send over /live/audio: 16 kHz mono
s16le PCM in ~100 ms frames, plus the odd control message (a dict). When the source runs out on
its own, `end_reason` says so ("end of recording"); if it is cut, it raises.

- `ParliamentSource`: parliamentlive.tv through Red Bee's exposure API (anonymous token → plain
  HLS, audio-only rendition). Live events start at a UTC instant (`?start=`), archived ones are
  seeked with ffmpeg. Second 0 of a sitting is its `clip_start_utc`, so the same offset means the
  same moment whichever source is used.
- `FileSource`: a recording on disk (the demos), paced at real time.
- `WebSocketSource`: the browser, as before (local microphone debates, or no server ingest).

One `IngestManager` keeps at most one source per sitting and restarts it after a failure, picking
up from the last second that reached Voxtral (gap recovery).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit, parse_qsl

import httpx

log = logging.getLogger("despatch.live.ingest")

RATE = 16000
FRAME = RATE // 10 * 2          # 100 ms of 16-bit mono
REDBEE = "https://exposure.api.redbee.live/v2/customer/UKParliament/businessunit/ParliamentLive"
SHARE = "https://www.parliamentlive.tv/Event/GetShareVideo/{event}"


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _leaves(group: BaseException):
    """The individual exceptions inside (nested) exception groups."""
    if isinstance(group, BaseExceptionGroup):
        for e in group.exceptions:
            yield from _leaves(e)
    else:
        yield group


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------------------------ Red Bee
async def event_info(client: httpx.AsyncClient, event_id: str) -> dict:
    """Public metadata of a parliamentlive.tv event: times, call list (`stacks`) and player state."""
    res = await client.get(SHARE.format(event=event_id), timeout=20)
    res.raise_for_status()
    data = res.json()
    ev = data.get("event") or {}
    return {
        "event": event_id,
        "video_start": ev.get("publishedStartTime") or ev.get("actualLiveStartTime") or ev.get("actualStartTime"),
        "actual_start": ev.get("actualStartTime"),
        "actual_end": ev.get("actualEndTime"),
        "scheduled_start": ev.get("scheduledStartTime"),
        "call_list": [s.get("iasDisplayAs") for s in data.get("stacks") or [] if s.get("iasDisplayAs")],
    }


async def play(client: httpx.AsyncClient, event_id: str) -> dict:
    """Anonymous entitlement → {'master': HLS url, 'live': bool}. Raises if only DRM formats exist."""
    device = str(uuid.uuid4())
    res = await client.post(f"{REDBEE}/auth/anonymous", timeout=15,
                            json={"deviceId": device, "device": {"deviceId": device, "name": "marx-ingest", "type": "WEB"}})
    res.raise_for_status()
    token = res.json()["sessionToken"]
    res = await client.get(f"{REDBEE}/entitlement/{event_id}/play", timeout=15,
                           headers={"Authorization": f"Bearer {token}"})
    res.raise_for_status()
    data = res.json()
    hls = next((f["mediaLocator"] for f in data.get("formats", [])
                if f.get("format") == "HLS" and not f.get("drm")), None)
    if not hls:
        raise RuntimeError("parliamentlive.tv offers no unencrypted HLS for this event")
    return {"master": hls, "live": bool((data.get("streamInfo") or {}).get("live"))}


def audio_rendition(master_url: str, master_text: str) -> str:
    """URL of the audio-only media playlist named in a master playlist (lowest bitrate is plenty)."""
    best = None
    for line in master_text.splitlines():
        if line.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in line and 'URI="' in line:
            uri = line.split('URI="', 1)[1].split('"', 1)[0]
            best = best or uri
    if not best:      # some packagers only list audio as a variant without video
        lines = master_text.splitlines()
        for i, line in enumerate(lines[:-1]):
            if line.startswith("#EXT-X-STREAM-INF") and "avc1" not in line and "RESOLUTION" not in line:
                best = lines[i + 1].strip()
                break
    if not best:
        return master_url
    url = urljoin(master_url, best)
    # the master's query (e.g. ?start=) applies to its media playlists too
    query = urlsplit(master_url).query
    if query and not urlsplit(url).query:
        url = urlunsplit(urlsplit(url)._replace(query=query))
    return url


def video_rendition(master_url: str, master_text: str, max_height: int = 576) -> str | None:
    """URL of the best video variant no taller than `max_height` (the smallest if none is)."""
    lines = master_text.splitlines()
    variants = []
    for i, line in enumerate(lines[:-1]):
        if line.startswith("#EXT-X-STREAM-INF") and "RESOLUTION=" in line:
            h = int(line.split("RESOLUTION=", 1)[1].split("x", 1)[1].split(",", 1)[0])
            bw = int(line.split("BANDWIDTH=", 1)[1].split(",", 1)[0]) if "BANDWIDTH=" in line else 0
            variants.append((h, bw, urljoin(master_url, lines[i + 1].strip())))
    if not variants:
        return None
    fitting = [v for v in variants if v[0] <= max_height]
    return (max(fitting) if fitting else min(variants))[2]


def with_start(url: str, start: datetime) -> str:
    parts = urlsplit(url)
    q = dict(parse_qsl(parts.query))
    q["start"] = _iso(start)
    return urlunsplit(parts._replace(query=urlencode(q)))


# ------------------------------------------------------------------------------------ sources
class Source:
    kind = "source"

    def __init__(self):
        self.end_reason = "stream stopped"

    def frames(self) -> AsyncIterator[bytes | dict]:
        raise NotImplementedError

    async def close(self):
        pass

    def describe(self) -> dict:
        return {"kind": self.kind}


class FFmpegSource(Source):
    """PCM from an ffmpeg command, paced at `speed`× real time (None: as fast as it comes)."""

    def __init__(self, cmd: list[str], speed: float | None = 1.0):
        super().__init__()
        self.cmd = cmd
        self.speed = speed
        self.proc: asyncio.subprocess.Process | None = None
        self.stderr: list[str] = []

    async def frames(self):
        self.proc = await asyncio.create_subprocess_exec(*self.cmd, stdout=asyncio.subprocess.PIPE,
                                                         stderr=asyncio.subprocess.PIPE)
        errors = asyncio.create_task(self._drain_stderr())
        t0, sent = time.perf_counter(), 0
        try:
            while True:
                chunk = await self.proc.stdout.readexactly(FRAME)
                sent += 1
                yield chunk
                if self.speed:
                    wait = t0 + sent * 0.1 / self.speed - time.perf_counter()
                    if wait > 0:
                        await asyncio.sleep(wait)
        except asyncio.IncompleteReadError as tail:
            if tail.partial:
                yield tail.partial[: len(tail.partial) // 2 * 2]
            code = await self.proc.wait()
            if code != 0:
                raise RuntimeError(f"ffmpeg exited with {code}: {' | '.join(self.stderr[-3:])}")
            self.end_reason = "end of recording"
        finally:
            errors.cancel()
            await self.close()

    async def _drain_stderr(self):
        async for raw in self.proc.stderr:
            line = raw.decode(errors="ignore").strip()
            if line:
                self.stderr = (self.stderr + [line])[-20:]

    async def close(self):
        proc = self.proc
        if not proc:
            return
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        # asyncio only reports the exit once the pipes are closed: drain what is left, never hang
        with contextlib.suppress(Exception):
            async def drain():
                while await proc.stdout.read(1 << 16):
                    pass
            await asyncio.wait_for(drain(), 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)


def pcm_cmd(ffmpeg: str, url_or_path: str, seek: float = 0.0, duration: float | None = None,
            network: bool = False) -> list[str]:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin"]
    if network:
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "10",
                "-rw_timeout", "20000000"]
    if seek > 0:
        cmd += ["-ss", f"{seek:.2f}"]
    cmd += ["-i", url_or_path]
    if duration:
        cmd += ["-t", f"{duration:.2f}"]
    return cmd + ["-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"]


class FileSource(FFmpegSource):
    kind = "file"

    def __init__(self, ffmpeg: str, path: str, offset: float, until: float | None = None, speed: float = 1.0):
        super().__init__(pcm_cmd(ffmpeg, path, offset, (until - offset) if until else None), speed)
        self.path = path

    def describe(self):
        return {"kind": self.kind, "path": self.path, "speed": self.speed}


class ParliamentSource(FFmpegSource):
    """parliamentlive.tv over HLS. Build with `await ParliamentSource.open(...)`."""

    kind = "parliamentlive"

    def __init__(self, cmd, event_id: str, live: bool, url: str):
        super().__init__(cmd, speed=1.0 if not live else None)   # live HLS is paced by the edge
        self.event_id, self.live, self.url = event_id, live, url

    @classmethod
    async def open(cls, client: httpx.AsyncClient, ffmpeg: str, event_id: str, clip_start_utc: str,
                   offset: float, until: float | None = None) -> "ParliamentSource":
        info = await event_info(client, event_id)
        stream = await play(client, event_id)
        master = (await client.get(stream["master"], timeout=15)).text
        audio = audio_rendition(stream["master"], master)
        moment = _utc(clip_start_utc) + timedelta(seconds=offset)
        if stream["live"]:
            # DVR: ask the packager to start exactly at that UTC instant (behind the edge = catch up)
            url = with_start(audio, moment)
            cmd = pcm_cmd(ffmpeg, url, 0, (until - offset) if until else None, network=True)
        else:
            origin = _utc(info["video_start"]) if info.get("video_start") else _utc(clip_start_utc)
            seek = max(0.0, (moment - origin).total_seconds())
            url = audio
            cmd = pcm_cmd(ffmpeg, url, seek, (until - offset) if until else None, network=True)
        log.info("parliamentlive %s: %s from %s", event_id, "live" if stream["live"] else "archive", _iso(moment))
        return cls(cmd, event_id, stream["live"], url)

    def describe(self):
        return {"kind": self.kind, "event": self.event_id, "live": self.live}


class WebSocketSource(Source):
    """The browser pushes PCM, as the dashboard always did. JSON text = control; "ended" = end."""

    kind = "browser"

    def __init__(self, ws):
        super().__init__()
        self.ws = ws

    async def frames(self):
        from fastapi import WebSocketDisconnect
        while True:
            msg = await self.ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect()
            data = msg.get("bytes")
            if data is not None:
                if len(data) <= RATE * 2 and not len(data) % 2:
                    yield data
                continue
            text = msg.get("text") or ""
            if text.startswith("{"):
                with contextlib.suppress(ValueError):
                    yield json.loads(text)
                continue
            if text == "ended":
                self.end_reason = "end of recording"
            return


# ------------------------------------------------------------------------------------ supervision
class IngestManager:
    """One supervised server-side ingest per sitting, restarted from where it stopped."""

    RETRIES = 8

    def __init__(self):
        self.jobs: dict[str, dict] = {}

    def status(self, session: str | None = None) -> dict:
        public = lambda j: {k: v for k, v in j.items() if k != "task"}
        if session:
            job = self.jobs.get(session)
            return public(job) if job else {"session": session, "state": "idle"}
        return {s: public(j) for s, j in self.jobs.items()}

    def running(self, session: str) -> bool:
        job = self.jobs.get(session)
        return bool(job and job["task"] and not job["task"].done())

    async def stop(self, session: str):
        job = self.jobs.get(session)
        if job and job["task"] and not job["task"].done():
            job["state"] = "stopping"
            job["task"].cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job["task"]
        if job:
            job["state"] = "stopped"

    def start(self, session: str, make_source, run, offset: float, until: float | None = None) -> dict:
        """`make_source(offset)` builds a Source; `run(source, offset)` streams it and returns the
        position reached. Failures restart from that position with backoff."""
        job = {"session": session, "state": "starting", "from": offset, "until": until, "position": offset,
               "restarts": 0, "error": None, "source": None, "started_at": _iso(datetime.now(timezone.utc)),
               "task": None}
        self.jobs[session] = job

        async def supervise():
            position, backoff = offset, 2.0
            while True:
                source = None
                try:
                    source = await make_source(position)
                    job.update(state="running", source=source.describe(), error=None)
                    position = await run(source, position, job)
                    job["position"] = round(position, 1)
                    if source.end_reason == "end of recording" or (until and position >= until - 0.5):
                        job["state"] = "finished"
                        return
                    raise RuntimeError("the audio stopped")
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # noqa: BLE001 - every failure is retried, then reported
                    position = max(position, job.get("position") or position)
                    job["restarts"] += 1
                    job["error"] = f"{type(error).__name__}: {error}"[:300]
                    if isinstance(error, BaseExceptionGroup):   # say what actually failed inside the task group
                        leaves = [e for e in _leaves(error) if not isinstance(e, asyncio.CancelledError)]
                        job["error"] = "; ".join(f"{type(e).__name__}: {e}" for e in leaves)[:300] or job["error"]
                    log.warning("%s: ingest failed at %.1f s (%s); retry %d", session, position, job["error"],
                                job["restarts"], exc_info=error)
                    if job["restarts"] > self.RETRIES:
                        job["state"] = "failed"
                        return
                    job["state"] = "retrying"
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
                finally:
                    if source:
                        await source.close()

        job["task"] = asyncio.create_task(supervise())
        return self.status(session)
