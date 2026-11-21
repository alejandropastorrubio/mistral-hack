"""Despatch live: follow a sitting as it happens and build the dashboard in real time.

    uv run python -m despatch.hub.live            # http://127.0.0.1:8080

One process runs the whole chain, all through the event hub (mounted at /hub):

  browser plays the sitting ──16 kHz PCM──► /live/audio ─► Voxtral Realtime (diarization + voice library)
                                                               │ words + voices
  official floor feed (Annunciator / parliamentlive log) ─────►│ TurnBuilder ─► turn
                                                               ├─► block 2 TurnAnalyzer ─► claim ─► block 3 LiveGraph ─► graph.patch
                                                               ├─► Reader (insight) ─► insight
                                                               └─► fact-check worker (listens to /hub) ─► check
  Members API + Commons Votes ─► speaker profiles, recent votes, division results

The dashboard (web/) listens to /hub/stream and shows each piece as soon as it exists.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import logging
import os
import shutil
import string
import subprocess
import sys
import time
from array import array
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[3]
load_dotenv(ROOT / ".env")
PORT = int(os.getenv("DESPATCH_PORT", "8080"))
os.environ.setdefault("DESPATCH_HUB", f"http://127.0.0.1:{PORT}/hub")   # before importing the worker

import uvicorn  # noqa: E402
from fastapi import FastAPI, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from mistralai.client import Mistral  # noqa: E402
from mistralai.client.models import AudioFormat  # noqa: E402

from despatch.analysis import TurnAnalyzer  # noqa: E402
from . import app as hub  # noqa: E402
from .feeds import FloorEntry, ParliamentLiveLog, key  # noqa: E402
from .insight import Reader, contains_quote, opening_passage  # noqa: E402
from .members import Members  # noqa: E402
from .sessions import DEFAULT, SESSIONS, SessionConfig  # noqa: E402
from .turns import Identity, Turn, TurnBuilder  # noqa: E402

log = logging.getLogger("despatch.live")
RATE = 16000
ASR_DELAY = 0.5           # Voxtral target_streaming_delay (0.48 s), so a word was said ~0.5 s earlier
UA = {"User-Agent": "Despatch/0.1 (hackathon prototype)"}


def ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import static_ffmpeg
    static_ffmpeg.add_paths()
    return shutil.which("ffmpeg") or "ffmpeg"


def voice_library(cfg: SessionConfig) -> dict[str, str]:
    """name -> base64 WAV, cut once from the recording and cached under _local/voices/."""
    out = {}
    folder = ROOT / "_local/voices" / cfg.id
    folder.mkdir(parents=True, exist_ok=True)
    for name, (start, length) in cfg.voice_refs.items():
        wav = folder / f"{key(name)}.wav"
        if not wav.exists() and cfg.video_path.exists():
            subprocess.run([ffmpeg(), "-loglevel", "error", "-y", "-ss", str(start), "-i", str(cfg.video_path),
                            "-t", str(length), "-vn", "-ac", "1", "-ar", str(RATE), str(wav)], check=True)
        if wav.exists():
            out[name] = base64.b64encode(wav.read_bytes()).decode()
    return out


class Runtime:
    """Everything that belongs to one sitting: survives reconnects, reset with /live/reset."""

    def __init__(self, cfg: SessionConfig, http: httpx.AsyncClient):
        self.cfg = cfg
        self.http = http
        self.feed: ParliamentLiveLog | None = None
        self.members = Members(http, cfg.date)
        self.analyzer = TurnAnalyzer(session=cfg.id, lang="English", briefing=cfg.briefing)
        if cfg.topics:
            self.analyzer.topics = dict(cfg.topics)
        self.reader = Reader(cfg.briefing, cfg.question)
        self.reader.discovering = cfg.discover_question
        self.reader_lock = asyncio.Lock()
        self.graph = None
        self.turns: list[dict] = []
        self.count = 0
        self.revealed_until = float("-inf")
        self.profiled: set[str] = set()
        self.last_business = None
        self.business_at = float("-inf")
        self.refreshed_at = float("-inf")
        self.jobs: set[asyncio.Task] = set()
        self.voices = voice_library(cfg)
        self.stats = {"asr_lag": None, "analysis_s": None, "insight_s": None, "profile_s": None,
                      "turns": 0, "claims": 0, "listening": False, "position": None}
        self.stream_task: asyncio.Task | None = None

    # -- plumbing ------------------------------------------------------------------
    def publish(self, event: dict):
        event.setdefault("session", self.cfg.id)
        try:
            hub.ingest(event)
        except Exception as error:   # a bad event must never stop the live chain
            log.warning("rejected %s: %s", event.get("type"), error)

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)
        return task

    async def start(self):
        if self.cfg.parliamentlive_event:
            try:
                self.feed = await ParliamentLiveLog(self.cfg.parliamentlive_event, self.cfg.clip_start_utc).load(self.http)
                log.info("official log: %d entries", len(self.feed.entries))
            except httpx.HTTPError as error:
                log.warning("no official log (%s); identity from voices only", error)
        if os.getenv("DESPATCH_GRAPH", "1") == "1":
            try:
                from despatch.graph.engine import LiveGraph
                from despatch.graph.summarizers import MistralSummarizer
                self.graph = LiveGraph(summarizer=MistralSummarizer(), log=lambda m: log.debug("graph %s", m),
                                       on_patch=self.publish)
            except Exception as error:
                log.warning("graph disabled: %s", error)
        self.publish({"type": "status", "id": "status", **self.stats})

    def side_of(self, who: Identity) -> str:
        if who.kind == "chair":
            return "chair"
        if who.kind == "unknown" or not who.party:
            return "unknown"
        return "government" if who.party in self.cfg.government_parties else "opposition"

    def next_id(self) -> str:
        self.count += 1
        return f"t_{self.count:04d}"

    # -- official feed -------------------------------------------------------------
    async def reveal(self, position: float):
        """Publish feed entries that a live Annunciator would have shown by `position`."""
        if not self.feed:
            return
        if position <= self.revealed_until:     # two streams overlapping, or a jump back: nothing new
            return
        new = self.feed.revealed(position, self.revealed_until)
        if self.revealed_until == float("-inf"):   # first look: what the Annunciator shows now, not history
            current = self.feed.holder_at(position, position)
            if self.feed.in_division(position):
                current = next(e for e in reversed(self.feed.revealed(position)) if e.label == "Division")
            business = next((e for e in reversed(self.feed.revealed(position)) if e.kind == "item"), None)
            new = [e for e in (business, current) if e]
        self.revealed_until = position
        for entry in new:
            self.publish(entry.event(self.cfg.id))
            if entry.kind in ("member", "chair"):
                self.spawn(self.ensure_profile(Identity.from_entry(entry)))
            elif entry.label.startswith("Division"):
                self.spawn(self.division(entry))

    async def business(self, position: float):
        """Current business from the Annunciator screens (Parliament Now), when it has that moment."""
        from datetime import timedelta
        from .feeds import ParliamentNowFeed, utc
        when = (utc(self.cfg.clip_start_utc) + timedelta(seconds=position)).strftime("%Y-%m-%dT%H:%M:%S")
        try:
            info = ParliamentNowFeed.parse(await ParliamentNowFeed().message(self.http, when))
        except (httpx.HTTPError, ValueError):
            return
        if info["business"] and info["business"] != self.last_business:
            self.last_business = info["business"]
            self.publish({"type": "floor", "kind": "business", "label": string.capwords(info["business"].lower()), "t": position,
                          "source": "parliament-now", "member": info["member"]})

    async def ensure_profile(self, who: Identity):
        if who.kind == "unknown" or who.key in self.profiled:
            return
        self.profiled.add(who.key)
        started = time.perf_counter()
        if not self.cfg.uk_commons:
            self.publish({"type": "speaker", "id": who.key, "name": who.name, "role": who.role,
                          "kind": who.kind, "party": who.party, "source": who.source})
            return
        name = self.cfg.chair if who.kind == "chair" else who.name
        profile = await self.members.profile(name, None if who.kind == "chair" else who.constituency, who.member_id)
        base = {"type": "speaker", "id": who.key, "name": who.name, "kind": who.kind, "role": who.role,
                "constituency": who.constituency, "party": who.party, "source": who.source}
        if profile:
            base.update({k: v for k, v in profile.items() if v not in (None, [], "")})
            base["name"] = who.name if who.kind == "chair" else profile.get("name", who.name)
            if who.kind == "chair":
                base["holder"] = self.cfg.chair
        self.stats["profile_s"] = round(time.perf_counter() - started, 1)
        self.publish(base)
        if profile and who.kind != "chair" and self.cfg.vote_keywords:
            try:
                votes = await self.members.recent_votes(profile["member_id"], self.cfg.vote_keywords)
                self.publish({"type": "speaker", "id": who.key, "recent_votes": votes})
            except httpx.HTTPError:
                pass

    async def division(self, entry: FloorEntry):
        if entry.label == "Division":
            number = sum(1 for e in self.feed.entries if e.label == "Division" and e.t <= entry.t)
            self.publish({"type": "division", "id": f"div_{number}", "status": "voting",
                          "t": entry.t, "utc": entry.utc})
            return
        results = [e for e in self.feed.entries if e.label == "Division result"]
        number = next((i + 1 for i, e in enumerate(results) if e.t == entry.t), len(results))
        try:
            divisions = await self.members.divisions_on(self.cfg.date)
            d = divisions[number - 1]
            detail = await self.members.division(d["DivisionId"])
        except (httpx.HTTPError, IndexError, KeyError) as error:
            log.warning("division result unavailable: %s", error)
            return
        ayes = {m["MemberId"] for m in detail.get("Ayes", [])}
        noes = {m["MemberId"] for m in detail.get("Noes", [])}
        votes = {}
        for speaker in hub.sessions[self.cfg.id]["speakers"].values():
            mid = speaker.get("member_id")
            if mid and speaker.get("kind") != "chair":
                votes[speaker["id"]] = "Aye" if mid in ayes else "No" if mid in noes else "Did not vote"
        verdict = "approved" if d.get("AyeCount", 0) > d.get("NoCount", 0) else "rejected"
        self.reader.events.append(f"{entry.utc[11:16]} {d.get('Title')}: Ayes {d.get('AyeCount')}, Noes {d.get('NoCount')}, {verdict}.")
        self.reader.summary = f"The House {verdict} {d.get('Title')} by {d.get('AyeCount')} to {d.get('NoCount')}."
        self.publish({"type": "division", "id": f"div_{number}", "status": "result", "t": entry.t,
                      "utc": entry.utc, "title": d.get("Title"), "ayes": d.get("AyeCount"),
                      "noes": d.get("NoCount"), "number": d.get("Number"), "votes": votes,
                      "source": f"https://commonsvotes.digiminster.com/Divisions/Details/{d['DivisionId']}"})

    # -- turns ---------------------------------------------------------------------
    async def on_open(self, turn: Turn):
        self.spawn(self.ensure_profile(turn.who))
        if not self.cfg.uk_commons:
            self.publish({"type": "floor", "kind": turn.who.kind, "name": turn.who.name,
                          "role": turn.who.role, "party": turn.who.party, "t": turn.t_start, "source": turn.who.source})

    async def on_close(self, event: dict, turn: Turn):
        self.turns.append(event)
        self.stats["turns"] = len(self.turns)
        self.publish(event)
        self.analyzer.observe(event)
        self.spawn(self.analyse(event))
        self.spawn(self.read(event))

    async def analyse(self, turn: dict):
        started = time.perf_counter()
        try:
            events = await self.analyzer.analyse(turn)
        except Exception as error:
            log.warning("analysis failed for %s: %s", turn["id"], error)
            self.publish({"type": "insight", "id": turn["id"], "turn_id": turn["id"], "analysis": "failed"})
            return
        claims = 0
        for ev in events:
            data = ev.model_dump()
            if data["type"] == "claim":
                claims += 1
            self.publish({**data, "speaker_key": turn["speaker_key"], "side": turn["side"]}
                         if data["type"] == "claim" else data)
            if self.graph:
                try:
                    await self.graph.ingest(data)
                except Exception as error:
                    log.debug("graph skipped %s: %s", data.get("id"), error)
        self.stats["claims"] += claims
        if claims:
            self.stats["analysis_s"] = round(time.perf_counter() - started, 1)
        self.publish({"type": "insight", "id": turn["id"], "turn_id": turn["id"], "analysis": "done",
                      "claims": claims, "analysis_s": self.stats["analysis_s"]})

    async def read(self, turn: dict):
        if turn["side"] == "chair" and len(turn["text"].split()) < 25:
            return
        async with self.reader_lock:     # in order, so the rolling summary stays coherent
            started = time.perf_counter()
            index = next(i for i, t in enumerate(self.turns) if t["id"] == turn["id"])
            previous = self.turns[max(0, index - 4):index]
            try:
                if self.reader.discovering and not self.reader.choice:
                    agenda = self.cfg.title
                    if self.feed:
                        agenda = next((e.label for e in reversed(self.feed.revealed(turn["t_start"]))
                                       if e.kind == "item"), agenda)
                    passage, source_start = opening_passage(turn, previous)
                    choice = await self.reader.discover(agenda, passage)
                    if choice:
                        if contains_quote(turn["text"], choice.quote):
                            source_start = turn["t_start"]
                        self.reader.choice = choice
                        self.reader.question = choice.question
                        self.publish({"type": "debate.question", "id": turn["id"], "turn_id": turn["id"],
                                      "agenda": agenda, "speaker": turn["speaker"], "t_start": source_start,
                                      "t_end": turn["t_end"], **choice.model_dump()})
            except Exception as error:
                log.warning("question discovery unavailable for %s: %s", turn["id"], error)
            try:
                reading = await self.reader.read(turn, previous)
            except Exception as error:
                log.warning("reading failed for %s: %s", turn["id"], error)
                return
            if not self.cfg.uk_commons and not self.reader.question:
                reading.position, reading.position_quote = "not_stated", ""
                self.reader.positions.clear()
            self.stats["insight_s"] = round(time.perf_counter() - started, 1)
            self.publish({"type": "insight", "id": turn["id"], "turn_id": turn["id"],
                          "speaker_key": turn["speaker_key"], **reading.model_dump(),
                          "insight_s": self.stats["insight_s"]})

    # -- one audio stream ------------------------------------------------------------
    async def stream(self, ws: WebSocket, offset: float):
        client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        position = offset
        last_sound = offset
        builder = TurnBuilder(self.cfg.id, self.feed, set(self.voices), self.next_id, self.side_of,
                              self.on_open, self.on_close, participant_parties=self.cfg.participant_parties,
                              moderator=None if self.cfg.uk_commons else self.cfg.chair, speaker_cues=self.cfg.speaker_cues)
        end_reason = "stream stopped"
        caption = {"t": 0.0}
        await self.reveal(position)
        async with await client.audio.realtime.connect(
                model="voxtral-mini-transcribe-realtime-3", diarize=True, language=self.cfg.audio_language,
                speaker_references=self.voices or None, context_bias=list(self.cfg.context_bias) or None,
                audio_format=AudioFormat(encoding="pcm_s16le", sample_rate=RATE),
                target_streaming_delay_ms=480) as upstream:

            async def send_audio():
                nonlocal position, last_sound, end_reason
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        raise WebSocketDisconnect()
                    data = msg.get("bytes")
                    if data is None:
                        if msg.get("text") == "ended":
                            end_reason = "end of recording"
                        await upstream.flush_audio()
                        await upstream.end_audio()
                        return
                    if len(data) > RATE * 2 or len(data) % 2:
                        continue
                    samples = array("h", data)
                    position += len(samples) / RATE
                    if samples and sum(v * v for v in samples[::8]) * 8 > len(samples) * 180 ** 2:
                        last_sound = position
                    await upstream.send_audio(data)

            async def words():
                async for ev in upstream:
                    kind = getattr(ev, "type", "")
                    if kind == "transcription.done":
                        break
                    if "error" in kind:
                        raise RuntimeError(f"Voxtral: {ev}")
                    if kind != "transcription.segment" or not ev.text:
                        continue
                    t = max(offset, position - ASR_DELAY)
                    voice = ev.speaker_id if isinstance(ev.speaker_id, str) else None
                    builder.add(voice, ev.text, t)
                    self.stats["asr_lag"] = round(position - t, 1)
                    caption["t"] = t
                    guess = builder.guess(voice, t)
                    active = builder.active
                    self.publish({"type": "caption", "id": "caption", "t": round(t, 1), "text": ev.text,
                                  "speaker": guess.name, "speaker_key": guess.key, "side": self.side_of(guess),
                                  "turn_id": active.id if active and active.who.key == guess.key else None})
                    await builder.advance(position)

            async def ticker():
                while True:
                    await asyncio.sleep(0.5)
                    await self.reveal(position)
                    await builder.advance(position)
                    if self.cfg.live and self.feed and position - self.refreshed_at >= 10:
                        self.refreshed_at = position
                        self.spawn(self.feed.refresh(self.http))
                    if self.cfg.uk_commons and position - self.business_at >= 30:
                        self.business_at = position
                        self.spawn(self.business(position))
                    # the House stops for a division: close the open turn
                    if builder.active and self.feed and self.feed.in_division(position):
                        await builder.flush(position, "division")
                    self.stats.update(listening=True, position=round(position, 1),
                                      silent_s=round(position - last_sound, 1))
                    self.publish({"type": "status", "id": "status", **self.stats})

            tick = asyncio.create_task(ticker())
            try:
                async with asyncio.TaskGroup() as group:
                    group.create_task(send_audio())
                    group.create_task(words())
            finally:
                tick.cancel()
                await builder.flush(position, end_reason)
                self.stats["listening"] = False
                self.publish({"type": "status", "id": "status", **self.stats})


# ------------------------------------------------------------------------------------ app
api = FastAPI(title="Despatch live")
api.mount("/hub", hub.app)
runtimes: dict[str, Runtime] = {}
http_client: httpx.AsyncClient | None = None


async def runtime(session: str) -> Runtime:
    if session not in runtimes:
        rt = Runtime(SESSIONS[session], http_client)
        runtimes[session] = rt
        await rt.start()
    return runtimes[session]


@api.on_event("startup")
async def startup():
    global http_client
    http_client = httpx.AsyncClient(headers=UA, follow_redirects=True)
    if os.getenv("DESPATCH_FACTCHECK", "1") == "1":
        async def factcheck():
            await asyncio.sleep(1.0)        # let uvicorn start serving /hub first
            from despatch.factcheck import worker
            await worker.main()
        asyncio.create_task(factcheck())


@api.get("/live/sessions")
async def list_sessions():
    return {"default": DEFAULT, "sessions": [s.public() for s in SESSIONS.values()]}


@api.post("/live/reset")
async def reset(session: str = DEFAULT):
    old = runtimes.pop(session, None)
    if old:
        for task in list(old.jobs):
            task.cancel()
        if old.stream_task:
            old.stream_task.cancel()
    hub.reset(session)
    await runtime(session)
    return {"reset": session}


@api.post("/live/prepare")
async def prepare(session: str = DEFAULT):
    rt = await runtime(session)
    return {"session": session, "voices": sorted(rt.voices), "feed": len(rt.feed.entries) if rt.feed else 0}


@api.websocket("/live/audio")
async def audio(ws: WebSocket):
    origin = ws.headers.get("origin", "")
    if origin and not origin.startswith(("http://127.0.0.1", "http://localhost")):
        await ws.close(code=1008)
        return
    await ws.accept()
    rt = None
    try:
        hello = await ws.receive_json()
        session = hello.get("session") or DEFAULT
        offset = float(hello.get("offset", 0))
        if session not in SESSIONS or not 0 <= offset <= 6 * 3600:
            await ws.close(code=1008)
            return
        rt = await runtime(session)
        if rt.stream_task and not rt.stream_task.done():
            rt.stream_task.cancel()                   # one audio source per sitting
        await ws.send_json({"type": "ready"})
        rt.stream_task = asyncio.current_task()
        await rt.stream(ws, offset)
        await ws.send_json({"type": "done"})
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception as error:
        log.exception("live stream ended")
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "message": f"Live stream ended: {type(error).__name__}"})
    finally:
        with contextlib.suppress(Exception):
            await ws.close()


api.mount("/media", StaticFiles(directory=ROOT / "_local/video", check_dir=False), name="media")
api.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", stream=sys.stderr)
    for noisy in ("httpx", "httpx2", "mistralai", "mistralai.vibe"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if not os.getenv("MISTRAL_API_KEY"):
        raise SystemExit("MISTRAL_API_KEY is missing (.env)")
    uvicorn.run(api, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
