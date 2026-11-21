"""Marx live: follow a sitting as it happens and build the dashboard in real time.

    uv run python -m despatch.live            # http://127.0.0.1:8080

One process runs the whole chain on top of the team hub (despatch.hub, mounted at /hub):

  browser plays the sitting ──16 kHz PCM──► /live/audio ─► Voxtral Realtime (diarization + voice library)
  official speaker log (parliamentlive.tv) ──► TurnBuilder ─► turn
        turn ─► block 2 TurnAnalyzer ─► claim ─► block 3 LiveGraph ─► graph.patch
             │                          └──► fact-check worker (listens to /hub) ─► check
             └► Reader ─► insight (headline, answer, position, right now), points, topic cards
  Members API + Commons Votes ─► speaker profiles, recent votes, division results
  Parliament Now ─► current business

Durable events go to the hub (and its log on disk, so a restart keeps the sitting). Captions and
pipeline status are ephemeral and only go to dashboards, through /live/stream.
Only parts of the video that were not analysed yet are streamed: replaying is free.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import logging
import os
import shutil
import string
import subprocess
import sys
import time
from array import array
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
from dotenv import load_dotenv

from .sessions import DEFAULT, ROOT, VIDEO_DIR, SessionConfig, all_sessions

load_dotenv(ROOT / ".env")
PORT = int(os.getenv("DESPATCH_PORT", "8080"))
os.environ.setdefault("DESPATCH_HUB", f"http://127.0.0.1:{PORT}/hub")   # before importing the worker

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import JSONResponse, StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from mistralai.client import Mistral  # noqa: E402
from mistralai.client.models import AudioFormat  # noqa: E402

from despatch.analysis import TurnAnalyzer  # noqa: E402
from despatch.graph.reducer import apply_patch, as_sorted, empty  # noqa: E402
from despatch.hub.app import create_app  # noqa: E402
from despatch.hub.store import Hub, SessionState  # noqa: E402

from . import catalog  # noqa: E402
from .feeds import FloorEntry, ParliamentLiveLog, ParliamentNowFeed, key, utc  # noqa: E402
from .members import Members  # noqa: E402
from .reader import Reader  # noqa: E402
from .turns import Identity, Turn, TurnBuilder  # noqa: E402

log = logging.getLogger("despatch.live")
RATE = 16000
ASR_DELAY = 0.5           # Voxtral target_streaming_delay (0.48 s): a word was said ~0.5 s earlier
UA = {"User-Agent": "Marx/0.1 (hackathon prototype)"}
HUB_LOG = ROOT / f"_local/live/hub-{PORT}.jsonl"     # one log per server, so two servers never mix
EPHEMERAL = {"caption", "status"}


def ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import static_ffmpeg
    static_ffmpeg.add_paths()
    return shutil.which("ffmpeg") or "ffmpeg"


def voice_library(cfg: SessionConfig) -> dict[str, str]:
    """name -> base64 WAV, cut once from its recording and cached under _local/voices/."""
    out = {}
    if cfg.mic:
        for person in cfg.participants:
            wav = cfg.voice_dir / f"{key(person['name'])}.wav"
            if wav.exists():
                out[person["name"]] = base64.b64encode(wav.read_bytes()).decode()
        return out
    for name, (video, start, length) in cfg.voice_refs.items():
        folder = ROOT / "_local/voices" / Path(video).stem
        folder.mkdir(parents=True, exist_ok=True)
        wav = folder / f"{key(name)}.wav"
        source = VIDEO_DIR / video
        if not wav.exists() and source.exists():
            subprocess.run([ffmpeg(), "-loglevel", "error", "-y", "-ss", str(start), "-i", str(source),
                            "-t", str(length), "-vn", "-ac", "1", "-ar", str(RATE), str(wav)], check=True)
        if wav.exists():
            out[name] = base64.b64encode(wav.read_bytes()).decode()
    return out


def speech_only(wav_b64: str, keep_gap: float = 0.3, cap: float = 10.0) -> bytes:
    """16 kHz PCM of a voice sample with its silences squeezed out (at most `cap` seconds of speech)."""
    import io
    import wave
    try:
        with wave.open(io.BytesIO(base64.b64decode(wav_b64))) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
                return b""
            samples = array("h", w.readframes(w.getnframes()))
    except (wave.Error, EOFError, ValueError):
        return b""
    frame, out, quiet = RATE // 10, array("h"), 0
    for i in range(0, len(samples), frame):
        chunk = samples[i:i + frame]
        loud = bool(chunk) and sum(v * v for v in chunk[::4]) * 4 > len(chunk) * 180 ** 2
        quiet = 0 if loud else quiet + 1
        if loud or quiet <= keep_gap * 10:
            out.extend(chunk)
        if len(out) >= cap * RATE:
            break
    return out.tobytes()


# ------------------------------------------------------------------------------------ the sitting's state
def fold(events: list[dict]) -> dict:
    """Dashboard snapshot of one sitting from its hub events (everything after the last reset)."""
    st = {"turns": {}, "claims": {}, "checks": {}, "speakers": {}, "insights": {}, "points": {},
          "topics": {}, "divisions": {}, "floor": [], "graph": empty(), "briefing": None}
    for ev in events:
        kind = ev["type"]
        if kind == "session.reset":
            st = fold([])
        elif kind == "turn":
            st["turns"][ev["id"]] = ev
        elif kind == "claim":
            st["claims"][ev["id"]] = ev
        elif kind == "claim.retract":
            st["claims"].pop(ev["id"], None)
        elif kind == "check":
            st["checks"][ev["claim_id"]] = ev
        elif kind == "graph.patch":
            with contextlib.suppress(Exception):
                apply_patch(st["graph"], ev)
        elif kind == "briefing":
            st["briefing"] = ev
        elif kind in ("speaker", "insight", "division", "topic"):
            bucket = st[kind + "s"]
            bucket[ev["id"]] = {**bucket.get(ev["id"], {}), **ev}
        elif kind == "points":
            st["points"].setdefault(ev["turn_id"], {}).update(ev.get("points", {}))
        elif kind == "floor":
            st["floor"].append(ev)
    return st


def coverage_of(turns: list[dict]) -> list[list[float]]:
    spans = sorted([t["t_start"] - 2, t["t_end"] + 2] for t in turns)
    out: list[list[float]] = []
    for a, b in spans:
        if out and a <= out[-1][1] + 15:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


class Bus:
    """Ephemeral events (captions, status) for dashboards only."""

    def __init__(self):
        self.subs: set[tuple[str, asyncio.Queue]] = set()

    def send(self, event: dict):
        for session, queue in tuple(self.subs):
            if session == event["session"]:
                queue.put_nowait(event)


class Runtime:
    """Everything that belongs to one sitting: survives reconnects; rebuilt from the hub log on restart."""

    def __init__(self, cfg: SessionConfig, http: httpx.AsyncClient):
        self.cfg = cfg
        self.http = http
        self.feed: ParliamentLiveLog | None = None
        self.members = Members(http, cfg.date)
        self.analyzer = TurnAnalyzer(session=cfg.id, lang="English", briefing=cfg.briefing)
        if cfg.topics:
            self.analyzer.topics = dict(cfg.topics)
        self.reader = Reader(cfg.briefing, cfg.question, cfg.stance_labels)
        self.reader_lock = asyncio.Lock()
        self.graph = None
        self.turns: list[dict] = []
        self.count = 0
        self.revealed_until = float("-inf")
        self.profiled: set[str] = set()
        self.divisions_done: set[str] = set()
        self.jobs: set[asyncio.Task] = set()
        self.voices = voice_library(cfg)
        self.coverage: list[list[float]] = []
        self.topic_claims: dict[str, int] = {}
        self.topic_running: set[str] = set()
        self.topic_last: dict[str, float] = {}
        self.last_business = None
        self.business_at = float("-inf")
        self.refreshed_at = float("-inf")
        self.stats = {"asr_lag": None, "analysis_s": None, "insight_s": None, "profile_s": None,
                      "turns": 0, "claims": 0, "listening": False, "position": None}
        self.stream_task: asyncio.Task | None = None

    # -- plumbing ------------------------------------------------------------------
    def publish(self, event: dict):
        event.setdefault("session", self.cfg.id)
        if event["type"] in EPHEMERAL:
            bus.send(event)
            return
        try:
            hub.publish([event])
        except Exception as error:   # a bad event must never stop the live chain
            log.warning("rejected %s: %s", event.get("type"), error)

    def status(self):
        self.publish({"type": "status", **self.stats, "coverage": self.coverage})

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)
        return task

    def resume(self):
        """Pick up where a previous run of the server left this sitting."""
        st = fold([e for e in hub.events if e.get("session") == self.cfg.id])
        turns = sorted(st["turns"].values(), key=lambda t: t["t_start"])
        for t in turns:
            self.analyzer.observe(t)
        self.turns = turns
        self.count = max((int(t["id"].split("_")[-1]) for t in turns if t["id"].split("_")[-1].isdigit()), default=0)
        self.coverage = coverage_of(turns)
        self.profiled = set(st["speakers"])
        for profile in st["speakers"].values():
            photo = self.cfg.portraits.get(profile.get("name"))
            if photo and profile.get("photo") != photo:
                self.publish({**profile, "photo": photo})
        self.divisions_done = {d["id"] for d in st["divisions"].values() if d.get("status") == "result"}
        self.revealed_until = max((f.get("t", float("-inf")) for f in st["floor"]), default=float("-inf"))
        insights = [i for i in st["insights"].values() if i.get("now")]
        if insights:
            self.reader.summary = sorted(insights, key=lambda i: i["turn_id"])[-1]["now"]
        for i in st["insights"].values():
            name = st["turns"].get(i.get("turn_id"), {}).get("speaker")
            if name and i.get("position") not in (None, "unclear", "not_stated"):
                self.reader.positions[name] = i["position"]
        for c in st["claims"].values():
            self.topic_claims[c["topic_id"]] = self.topic_claims.get(c["topic_id"], 0)
        self.stats.update(turns=len(turns), claims=len(st["claims"]))

    async def recheck(self):
        """Claims whose fact-check was still running when the server stopped go back to the checker."""
        await asyncio.sleep(4)          # the in-process checker subscribes to the hub first
        st = fold([e for e in hub.events if e.get("session") == self.cfg.id])
        for c in st["claims"].values():
            k = st["checks"].get(c["id"])
            if c.get("checkable") and (k is None or k.get("final") is False or k.get("summary") == "Checking sources."):
                self.publish(dict(c))

    async def start(self):
        self.resume()
        self.spawn(self.recheck())
        if self.cfg.parliamentlive_event:
            try:
                self.feed = await ParliamentLiveLog(self.cfg.parliamentlive_event, self.cfg.clip_start_utc).load(self.http)
                log.info("%s: official log with %d entries", self.cfg.id, len(self.feed.entries))
            except httpx.HTTPError as error:
                log.warning("no official log (%s); identity from voices only", error)
        if os.getenv("DESPATCH_GRAPH", "0") == "1":     # block 3's graph: on for the team hub, off for demos
            try:
                from despatch.graph.engine import LiveGraph
                from despatch.graph.summarizers import MistralSummarizer
                self.graph = LiveGraph(summarizer=MistralSummarizer(), log=lambda m: log.debug("graph %s", m),
                                       on_patch=self.publish)
            except Exception as error:
                log.warning("graph disabled: %s", error)

    async def warm(self, until: float):
        """Look up everyone in the official log of this recording before they speak, so their card is
        instant. Only a cache: nothing is shown until they take the floor."""
        if not self.feed:
            return
        people = {}
        for e in self.feed.entries:
            if e.kind == "member" and -60 <= e.t <= until and e.name:
                people.setdefault(key(e.name), e)
        sem = asyncio.Semaphore(4)

        async def one(e):
            async with sem:
                with contextlib.suppress(Exception):
                    p = await self.members.profile(e.name, e.constituency, e.member_id)
                    if p and self.cfg.vote_keywords:
                        await self.members.recent_votes(p["member_id"], self.cfg.vote_keywords, self.cfg.vote_window_days)
        await asyncio.gather(*(one(e) for e in people.values()))
        log.info("%s: %d speaker profiles ready", self.cfg.id, len(people))

    def side_of(self, who: Identity) -> str:
        if self.cfg.mic:
            side = (self.cfg.participant(who.name) or {}).get("side")
            return {"for": "government", "against": "opposition", "neutral": "chair"}.get(side, "unknown")
        if who.kind == "chair":
            return "chair"
        if who.kind == "unknown" or not who.party:
            return "unknown"
        return "government" if who.party in self.cfg.government_parties else "opposition"

    def next_id(self) -> str:
        self.count += 1
        return f"t_{self.count:04d}"

    def cover(self, a: float, b: float):
        spans = sorted(self.coverage + [[a, b]])
        merged: list[list[float]] = []
        for x, y in spans:
            if merged and x <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], y)
            else:
                merged.append([x, y])
        self.coverage = merged

    # -- official feed -------------------------------------------------------------
    async def reveal(self, position: float):
        """Publish feed entries that a live Annunciator would have shown by `position`."""
        if not self.feed or position <= self.revealed_until:
            return
        if self.revealed_until == float("-inf"):   # first look: what is on screen now, not history
            current = self.feed.holder_at(position, position)
            if self.feed.in_division(position):
                current = next(e for e in reversed(self.feed.revealed(position)) if e.label == "Division")
            business = next((e for e in reversed(self.feed.revealed(position)) if e.kind == "item"), None)
            new = [e for e in (business, current) if e]
        else:
            new = self.feed.revealed(position, self.revealed_until)
        self.revealed_until = position
        for entry in new:
            self.publish(entry.event(self.cfg.id))
            if entry.kind in ("member", "chair"):
                self.spawn(self.ensure_profile(Identity.from_entry(entry)))
            elif entry.label.startswith("Division"):
                self.spawn(self.division(entry))

    async def business(self, position: float):
        """Current business from the Annunciator screens (Parliament Now), when it has that moment."""
        when = (utc(self.cfg.clip_start_utc) + timedelta(seconds=position)).strftime("%Y-%m-%dT%H:%M:%S")
        try:
            info = ParliamentNowFeed.parse(await ParliamentNowFeed().message(self.http, "current" if self.cfg.live else when))
        except (httpx.HTTPError, ValueError):
            return
        if info["business"] and info["business"] != self.last_business:
            self.last_business = info["business"]
            self.publish({"type": "floor", "kind": "business", "label": string.capwords(info["business"].lower()),
                          "t": position, "source": "parliament-now", "member": info["member"]})

    async def ensure_profile(self, who: Identity):
        if who.kind == "unknown" or who.key in self.profiled:
            return
        self.profiled.add(who.key)
        if self.cfg.mic:
            person = self.cfg.participant(who.name) or {}
            side = person.get("side", "neutral")
            label = {"for": self.cfg.stance_labels[0], "against": self.cfg.stance_labels[1]}.get(side, "Chair")
            self.publish({"type": "speaker", "id": who.key, "name": who.name, "kind": "member", "party": label,
                          "party_colour": {"for": "#2160a8", "against": "#c0531c"}.get(side, "#646d76"),
                          "role": f"Arguing {label}" if side in ("for", "against") else "Moderator",
                          "constituency": None, "source": "voice"})
            return
        started = time.perf_counter()
        name = self.cfg.chair if who.kind == "chair" else who.name
        profile = None
        if self.cfg.uk_commons and name and name != "Mr Speaker":
            profile = await self.members.profile(name, None if who.kind == "chair" else who.constituency, who.member_id)
        base = {"type": "speaker", "id": who.key, "name": who.name, "kind": who.kind, "role": who.role,
                "constituency": who.constituency, "party": who.party, "source": who.source}
        if who.name in self.cfg.portraits:
            base["photo"] = self.cfg.portraits[who.name]
        if profile:
            base.update({k: v for k, v in profile.items() if v not in (None, [], "")})
            base["name"] = who.name if who.kind == "chair" else profile.get("name", who.name)
            if who.kind == "chair":
                base["holder"] = self.cfg.chair
        self.stats["profile_s"] = round(time.perf_counter() - started, 1)
        self.publish(base)
        if profile and who.kind != "chair" and self.cfg.vote_keywords:
            try:
                votes = await self.members.recent_votes(profile["member_id"], self.cfg.vote_keywords,
                                                        self.cfg.vote_window_days)
                self.publish({"type": "speaker", "id": who.key, "recent_votes": votes})
            except httpx.HTTPError:
                pass

    async def division(self, entry: FloorEntry):
        if entry.label == "Division":
            number = sum(1 for e in self.feed.entries if e.label == "Division" and e.t <= entry.t)
            if f"div_{number}" not in self.divisions_done:
                self.publish({"type": "division", "id": f"div_{number}", "status": "voting", "t": entry.t, "utc": entry.utc})
            return
        results = [e for e in self.feed.entries if e.label == "Division result"]
        number = next((i + 1 for i, e in enumerate(results) if e.t == entry.t), len(results))
        if f"div_{number}" in self.divisions_done:
            return
        try:
            divisions = await self.members.divisions_on(self.cfg.date)
            d = divisions[number - 1]
            detail = await self.members.division(d["DivisionId"])
        except (httpx.HTTPError, IndexError, KeyError) as error:
            log.warning("division result unavailable: %s", error)
            return
        self.divisions_done.add(f"div_{number}")
        ayes = {m["MemberId"] for m in detail.get("Ayes", [])}
        noes = {m["MemberId"] for m in detail.get("Noes", [])}
        votes = {}
        for speaker in fold([e for e in hub.events if e.get("session") == self.cfg.id])["speakers"].values():
            mid = speaker.get("member_id")
            if mid and speaker.get("kind") != "chair":
                votes[speaker["id"]] = "Aye" if mid in ayes else "No" if mid in noes else "Did not vote"
        verdict = "approved" if d.get("AyeCount", 0) > d.get("NoCount", 0) else "rejected"
        self.reader.events.append(f"{entry.utc[11:16]} {d.get('Title')}: Ayes {d.get('AyeCount')}, Noes {d.get('NoCount')}, {verdict}.")
        self.reader.summary = f"The House {verdict} {d.get('Title')} by {d.get('AyeCount')} to {d.get('NoCount')}."
        self.publish({"type": "division", "id": f"div_{number}", "status": "result", "t": entry.t,
                      "utc": entry.utc, "title": d.get("Title"), "ayes": d.get("AyeCount"),
                      "noes": d.get("NoCount"), "number": d.get("Number"), "votes": votes, "verdict": verdict,
                      "source": f"https://votes.parliament.uk/Votes/Commons/Division/{d['DivisionId']}"})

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
        self.spawn(self.ensure_profile(turn.who))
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
        claims = []
        for ev in events:
            data = ev.model_dump()
            if data["type"] == "claim":
                data = {**data, "speaker_key": turn["speaker_key"], "side": turn["side"]}
                if self.cfg.mic:
                    from .debate_facts import match
                    verdict = match(data)
                    if verdict:      # researched beforehand: the open-web checker can skip it
                        data.update(checkable=False, prechecked=True)
                        self.spawn(self.precheck(data, verdict))
                claims.append(data)
            self.publish(data)
            if self.graph:
                with contextlib.suppress(Exception):
                    await self.graph.ingest(ev.model_dump())
        self.stats["claims"] += len(claims)
        if claims:
            self.stats["analysis_s"] = round(time.perf_counter() - started, 1)
        self.publish({"type": "insight", "id": turn["id"], "turn_id": turn["id"], "analysis": "done",
                      "claims": len(claims)})
        if claims:
            try:
                points = await self.reader.points(turn, claims)
                self.publish({"type": "points", "id": turn["id"], "turn_id": turn["id"], "points": points})
                for c in claims:
                    c["point"] = points.get(c["id"], {}).get("point")
            except Exception as error:
                log.warning("points failed for %s: %s", turn["id"], error)
            for topic in {c["topic_id"] for c in claims}:
                self.topic_claims[topic] = self.topic_claims.get(topic, 0) + sum(c["topic_id"] == topic for c in claims)
                self.spawn(self.brief(topic))

    async def precheck(self, claim: dict, verdict: dict):
        base = {"type": "check", "id": "k_" + claim["id"][2:], "claim_id": claim["id"], "t_audio": claim["t_audio"]}
        await asyncio.sleep(0.3)
        self.publish({**base, "status": "unverified", "summary": "Checking sources.", "sources": [], "final": False})
        await asyncio.sleep(4 + (hash(claim["id"]) % 5))
        self.publish({**base, **verdict, "final": True})

    async def brief(self, topic_id: str):
        """Refresh a topic card when it has new material (at most every 25 s per topic)."""
        if topic_id in self.topic_running:
            return
        self.topic_running.add(topic_id)
        try:
            wait = 25 - (time.monotonic() - self.topic_last.get(topic_id, -1e9))
            if wait > 0:
                await asyncio.sleep(wait)
            st = fold([e for e in hub.events if e.get("session") == self.cfg.id])
            claims = sorted((c for c in st["claims"].values() if c["topic_id"] == topic_id), key=lambda c: c["t_audio"])
            if len(claims) < 2:
                return
            for c in claims:
                c["point"] = st["points"].get(c["turn_id"], {}).get(c["id"], {}).get("point")
            card = await self.reader.brief(claims[-1]["topic"], claims)
            self.topic_last[topic_id] = time.monotonic()
            self.publish({"type": "topic", "id": topic_id, "label": claims[-1]["topic"], "claims": len(claims),
                          "t": claims[-1]["t_audio"], **card.model_dump()})
        except Exception as error:
            log.warning("topic card failed for %s: %s", topic_id, error)
        finally:
            self.topic_running.discard(topic_id)

    async def read(self, turn: dict):
        if turn["side"] == "chair" and len(turn["text"].split()) < 25:
            return
        async with self.reader_lock:     # in order, so the rolling summary stays coherent
            started = time.perf_counter()
            previous = [t for t in self.turns if t["id"] != turn["id"]][-4:]
            own = [t for t in self.turns if t["speaker_key"] == turn["speaker_key"] and t["id"] != turn["id"]]
            try:
                reading = await self.reader.read(turn, previous, own)
            except Exception as error:
                log.warning("reading failed for %s: %s", turn["id"], error)
                return
            self.stats["insight_s"] = round(time.perf_counter() - started, 1)
            self.publish({"type": "insight", "id": turn["id"], "turn_id": turn["id"],
                          "speaker_key": turn["speaker_key"], **reading.model_dump()})

    # -- pausing without cutting the speech ----------------------------------------------
    def park(self, builder: TurnBuilder, position: float):
        self.parked = (builder, position)
        if getattr(self, "park_timer", None):
            self.park_timer.cancel()

        async def expire():
            await asyncio.sleep(45)               # nobody resumed: close the open turn
            if self.parked and self.parked[0] is builder:
                self.parked = None
                await builder.flush(position, "paused")
        self.park_timer = self.spawn(expire())

    async def resume_builder(self, offset: float) -> TurnBuilder:
        parked, self.parked = getattr(self, "parked", None), None
        if getattr(self, "park_timer", None):
            self.park_timer.cancel()
        if parked:
            builder, where = parked
            if abs(offset - where) <= 3:          # resumed where it stopped: same turn goes on
                return builder
            await builder.flush(where, "stream stopped")   # jumped elsewhere: close what was open
        builder = TurnBuilder(self.cfg.id, self.feed, set(self.voices), self.next_id, self.side_of,
                           self.on_open, self.on_close, participant_parties=self.cfg.participant_parties,
                           moderator=None if self.cfg.uk_commons else self.cfg.chair, speaker_cues=self.cfg.speaker_cues)
        builder.script = list(self.cfg.script)
        return builder

    async def enrol(self, upstream, events: asyncio.Queue) -> dict[str, str]:
        """Our own debates: play every participant's voice sample into the stream before the live audio, one
        after the other with a pause between them. Voxtral's diarization keeps a voice's label for the whole
        stream, so the n-th new label is the n-th participant (measured: a sample-only reference matched the
        same speaker only on the sample itself; in-stream enrolment matched them 10 s later too).
        Do not flush between samples: Voxtral then gives every voice the same label."""
        people = [(name, pcm) for name, b64 in self.voices.items() if len(pcm := speech_only(b64)) >= 2 * RATE * 2]
        if not people:
            return {}
        started = time.perf_counter()
        gap, step = bytes(RATE * 2), RATE // 5 * 2           # 1 s of silence; 0.2 s chunks
        for _, pcm in people:
            for i in range(0, len(pcm), step):
                await upstream.send_audio(pcm[i:i + step])
            await upstream.send_audio(gap)
        await upstream.send_audio(gap + gap)
        order: list[str] = []
        deadline = time.monotonic() + 10 + 4 * len(people)
        while time.monotonic() < deadline:
            try:
                ev = await asyncio.wait_for(events.get(), 1.5 if len(order) >= len(people) else 5)
            except TimeoutError:
                break
            if isinstance(ev, Exception):
                raise ev
            kind = getattr(ev, "type", "")
            if "error" in kind:
                raise RuntimeError(f"Voxtral: {ev}")
            label = getattr(ev, "speaker_id", None)
            if kind == "transcription.segment" and ev.text and isinstance(label, str) and label not in order:
                order.append(label)
        took = time.perf_counter() - started
        if len(order) != len(people):
            log.warning("%s: voice enrolment heard %d voices for %d people (%s); guessing from turns instead",
                        self.cfg.id, len(order), len(people), order)
            return {}
        mapping = {label: key(name) for label, (name, _) in zip(order, people)}
        log.info("%s: voices learnt in %.1f s: %s", self.cfg.id, took,
                 ", ".join(f"{name}={label}" for label, (name, _) in zip(order, people)))
        return mapping

    # -- one audio stream ------------------------------------------------------------
    async def stream(self, ws: WebSocket, offset: float):
        client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        position = offset
        last_sound = offset
        builder = await self.resume_builder(offset)
        end_reason = "stream stopped"
        await self.reveal(position)
        # Our own debates learn the voices inside the stream (see enrol); Parliament uses the voice library.
        async with await client.audio.realtime.connect(
                model="voxtral-mini-transcribe-realtime-3", diarize=True, language=self.cfg.audio_language,
                speaker_references=None if self.cfg.mic else self.voices or None,
                context_bias=list(self.cfg.context_bias) or None,
                audio_format=AudioFormat(encoding="pcm_s16le", sample_rate=RATE),
                target_streaming_delay_ms=480) as upstream:
            events: asyncio.Queue = asyncio.Queue()

            async def pump():
                try:
                    async for ev in upstream:
                        await events.put(ev)
                        if getattr(ev, "type", "") == "transcription.done":
                            return
                except Exception as error:      # surfaces in words()
                    await events.put(error)

            pumping = asyncio.create_task(pump())
            if self.cfg.mic:
                if self.voices and not self.cfg.script:   # a rehearsed order already says who is who
                    await ws.send_json({"type": "enrolling", "people": len(self.voices)})
                    builder.voice_map = await self.enrol(upstream, events)
                await ws.send_json({"type": "ready"})

            async def send_audio():
                nonlocal position, last_sound, end_reason
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        raise WebSocketDisconnect()
                    data = msg.get("bytes")
                    if data is None and (msg.get("text") or "").startswith("{"):
                        with contextlib.suppress(ValueError, KeyError):
                            builder.force(json.loads(msg["text"])["speaker"], max(offset, position - ASR_DELAY))
                        continue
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
                    self.cover(offset, position)
                    if samples and sum(v * v for v in samples[::8]) * 8 > len(samples) * 180 ** 2:
                        last_sound = position
                    await upstream.send_audio(data)

            async def words():
                while True:
                    ev = await events.get()
                    if isinstance(ev, Exception):
                        raise ev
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
                    guess = builder.guess(voice, t)
                    active = builder.active
                    self.publish({"type": "caption", "t": round(t, 1), "text": ev.text,
                                  "speaker": guess.name, "speaker_key": guess.key, "side": self.side_of(guess),
                                  "turn_id": active.id if active and active.who.key == guess.key else None})
                    await builder.advance(position)

            async def ticker():
                while True:
                    await asyncio.sleep(0.5)
                    await self.reveal(position)
                    await builder.advance(position)
                    if builder.active and self.feed and self.feed.in_division(position):
                        await builder.flush(position, "division")
                    if self.cfg.live and self.feed and position - self.refreshed_at >= 10:
                        self.refreshed_at = position
                        self.spawn(self.feed.refresh(self.http))
                    if self.cfg.uk_commons and not self.cfg.mic and position - self.business_at >= 30:
                        self.business_at = position
                        self.spawn(self.business(position))
                    self.stats.update(listening=True, position=round(position, 1),
                                      silent_s=round(position - last_sound, 1))
                    self.status()

            tick = asyncio.create_task(ticker())
            try:
                async with asyncio.TaskGroup() as group:
                    group.create_task(send_audio())
                    group.create_task(words())
            finally:
                tick.cancel()
                pumping.cancel()
                if end_reason == "stream stopped":
                    self.park(builder, position)     # a pause: the turn continues if playback resumes here
                else:
                    await builder.flush(position, end_reason)
                self.stats["listening"] = False
                self.status()


# ------------------------------------------------------------------------------------ app
hub = Hub(HUB_LOG)
bus = Bus()
runtimes: dict[str, Runtime] = {}
http_client: httpx.AsyncClient | None = None
importer = catalog.Importer()
background: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app):
    global http_client
    http_client = httpx.AsyncClient(headers=UA, follow_redirects=True)
    if os.getenv("DESPATCH_FACTCHECK", "1") == "1":
        async def factcheck():
            await asyncio.sleep(1.0)        # let uvicorn start serving /hub first
            from despatch.factcheck import worker
            await worker.main()
        background.add(asyncio.create_task(factcheck()))
    yield
    for task in list(background) + [t for rt in runtimes.values() for t in rt.jobs]:
        task.cancel()
    await http_client.aclose()


api = FastAPI(title="Marx live", lifespan=lifespan)
api.mount("/hub", create_app(hub))


async def runtime(session: str) -> Runtime:
    if session not in runtimes:
        rt = Runtime(all_sessions()[session], http_client)
        runtimes[session] = rt
        await rt.start()
    return runtimes[session]


def known(session: str) -> bool:
    return session in all_sessions()


@api.get("/live/sessions")
async def list_sessions():
    sessions = all_sessions()
    return {"default": DEFAULT, "sessions": [s.public() for s in sessions.values()]}


@api.get("/live/state")
async def state(session: str = DEFAULT):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    st = fold([e for e in hub.events if e.get("session") == session])
    rt = runtimes.get(session)
    return {"session": session, "turns": sorted(st["turns"].values(), key=lambda t: t["t_start"]),
            "claims": list(st["claims"].values()), "checks": list(st["checks"].values()),
            "speakers": list(st["speakers"].values()), "insights": list(st["insights"].values()),
            "points": st["points"], "topics": list(st["topics"].values()),
            "divisions": list(st["divisions"].values()), "floor": st["floor"], "graph": as_sorted(st["graph"]),
            "briefing": st["briefing"],
            "coverage": rt.coverage if rt else coverage_of(list(st["turns"].values())),
            "status": rt.stats if rt else None}


@api.get("/live/stream")
async def stream(session: str = DEFAULT):
    """Everything a dashboard needs, live: hub events of this sitting plus captions and status."""
    queue: asyncio.Queue = asyncio.Queue()
    sub = hub.subscribe(None, session)
    entry = (session, queue)
    bus.subs.add(entry)

    async def pump():
        while True:
            _, event = await sub.queue.get()
            queue.put_nowait(event)

    pumping = asyncio.create_task(pump())

    async def events():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), 15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            pumping.cancel()
            hub.unsubscribe(sub)
            bus.subs.discard(entry)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@api.post("/live/reset")
async def reset(session: str = DEFAULT):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    old = runtimes.pop(session, None)
    if old:
        for task in list(old.jobs):
            task.cancel()
        if old.stream_task:
            old.stream_task.cancel()
    hub.publish([{"type": "session.reset", "session": session}])
    hub.sessions[session] = SessionState(session)     # the team's /hub/state starts clean too
    await runtime(session)
    return {"reset": session}


@api.post("/live/prepare")
async def prepare(session: str = DEFAULT):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = await runtime(session)
    if not rt.cfg.live and not rt.cfg.mic and not getattr(rt, "warming", None):
        rt.warming = asyncio.create_task(rt.warm(until=3600))
    return {"session": session, "voices": sorted(rt.voices), "feed": len(rt.feed.entries) if rt.feed else 0}


@api.post("/live/briefing")
async def briefing(session: str = DEFAULT):
    """End-of-sitting briefing from everything analysed so far (about 10-20 s)."""
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = await runtime(session)
    st = fold([e for e in hub.events if e.get("session") == session])
    turns = sorted(st["turns"].values(), key=lambda t: t["t_start"])
    if len([t for t in turns if t["side"] != "chair"]) < 2:
        return JSONResponse({"error": "Not enough has been said yet. Play more of the sitting first."}, status_code=400)
    from .reader import write_briefing
    start = utc(rt.cfg.clip_start_utc)
    hhmm = lambda t: (start + timedelta(seconds=t)).strftime("%H:%M")
    lines = []
    for t in turns:
        if t["side"] == "chair":
            continue
        ins = st["insights"].get(t["id"], {})
        pts = st["points"].get(t["id"], {})
        claims = [c for c in st["claims"].values() if c["turn_id"] == t["id"]]
        lines.append(f"[{hhmm(t['t_start'])}] {t['speaker']}{' (' + t['role'] + ')' if t.get('role') else ''}, {t.get('party') or ''}")
        if ins.get("headline"):
            lines.append(f"  headline: {ins['headline']}")
        if ins.get("answer") in ("partial", "not_addressed"):
            lines.append(f"  answer: {ins['answer']} ({ins.get('answer_note', '')})")
        if ins.get("position") not in (None, "unclear", "not_stated"):
            lines.append(f"  position: {ins['position']} ({ins.get('position_reason', '')})")
        for c in claims:
            k = st["checks"].get(c["id"])
            verdict = f" [fact-check: {k['status']}: {k.get('conclusion') or k.get('summary', '')}]" if k and k.get("final") is not False and k["status"] != "unverified" else ""
            lines.append(f"  - {pts.get(c['id'], {}).get('point') or c['argument']}{verdict}")
        lines.append(f"  speech: {t['text'][:900]}")
    for d in st["divisions"].values():
        if d.get("status") == "result":
            lines.append(f"[{d['utc'][11:16]}] Division: {d['title']}: Ayes {d['ayes']}, Noes {d['noes']}")
    started = time.perf_counter()
    try:
        out = await write_briefing(rt.reader, "\n".join(lines))
    except Exception as error:
        log.warning("briefing failed: %s", error)
        return JSONResponse({"error": "The briefing could not be written. Try again."}, status_code=502)
    event = {"type": "briefing", "id": "briefing", "session": session, "turns": len(turns),
             "until": round(turns[-1]["t_end"], 1), "seconds": round(time.perf_counter() - started, 1), **out.model_dump()}
    rt.publish(event)
    return event


@api.post("/live/mic")
async def create_mic_debate(request: Request):
    """Set up our own debate: motion, two sides, participants with a short voice sample each."""
    from datetime import datetime, timezone
    body = await request.json()
    people = [p for p in body.get("participants", []) if p.get("name", "").strip()]
    if not people:
        return JSONResponse({"error": "Add at least one participant."}, status_code=400)
    now = datetime.now(timezone.utc)
    labels = (body.get("for_label") or "For").strip(), (body.get("against_label") or "Against").strip()
    question = (body.get("question") or "").strip() or None
    sid = f"{now:%Y-%m-%d}-debate-{now:%H%M%S}"
    folder = ROOT / "_local/voices" / sid
    folder.mkdir(parents=True, exist_ok=True)
    participants = []
    for p in people:
        name = p["name"].strip()
        side = p.get("side") if p.get("side") in ("for", "against", "neutral") else "neutral"
        participants.append({"name": name, "side": side})
        if p.get("wav"):
            (folder / f"{key(name)}.wav").write_bytes(base64.b64decode(p["wav"]))
    who = "; ".join(f"{p['name']} argues {labels[0] if p['side'] == 'for' else labels[1] if p['side'] == 'against' else 'neither side (moderator)'}"
                    for p in participants)
    script = tuple(n.strip() for n in body.get("script") or [] if n.strip() in {p["name"] for p in participants})
    cfg = SessionConfig(
        script=script,
        id=sid, title=(body.get("title") or question or "Live debate").strip()[:80], house="Live debate",
        date=now.date().isoformat(), clip_start_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), video="",
        parliamentlive_event=None, chair="", government_parties=(labels[0],),
        briefing=f"A live debate recorded on {now:%d %B %Y}. Motion: {question or 'not set'}. Participants: {who}. "
                 "Facts should be checked against UK official sources as of today.",
        question=question, stance_labels=labels, mic=True, participants=tuple(participants), imported=True)
    cfg.save()
    return {"session": sid, "voices": sum(1 for p in people if p.get("wav"))}


# -- camera (mic debates only): where each speaker sits, zoom and profile photo (see camera.py) --------
FACES_DIR = ROOT / "_local/faces"
FACES_DIR.mkdir(parents=True, exist_ok=True)


async def is_mic_debate(session: str) -> bool:
    """The camera never touches recorded Parliament sittings: only debates from our own microphone."""
    return known(session) and (await runtime(session)).cfg.mic


@api.post("/live/camera/locate")
async def camera_locate(request: Request):
    """Frames of the webcam while a participant speaks -> their seat in the shot (Mistral vision)."""
    from . import camera
    body = await request.json()
    if not await is_mic_debate(body.get("session", "")):
        return JSONResponse({"error": "the camera is only for our own live debates"}, status_code=400)
    frames = [f for f in body.get("frames", []) if isinstance(f, str)][:4]
    if not frames:
        return JSONResponse({"error": "no frames"}, status_code=400)
    others = {str(k): [float(v[0]), float(v[1])] for k, v in (body.get("others") or {}).items() if len(v) >= 2}
    try:
        found = await camera.locate(frames, who=body.get("name"), others=others)
    except Exception as error:
        log.warning("camera locate failed: %s", error)
        return JSONResponse({"error": f"{type(error).__name__}: {error}"}, status_code=502)
    log.info("camera: %s -> %s (%.1f s)", body.get("name"), found["seat"], found["seconds"])
    return found


@api.post("/live/camera/photo")
async def camera_photo(request: Request):
    """Crop of a participant's face from the webcam -> the photo on their speaker card."""
    body = await request.json()
    session, speaker, jpeg = body.get("session", ""), key(body.get("speaker", "")), body.get("jpeg", "")
    if not await is_mic_debate(session) or not speaker or not jpeg.startswith("data:image/jpeg;base64,"):
        return JSONResponse({"error": "bad photo"}, status_code=400)
    sid = "".join(c for c in session if c.isalnum() or c == "-")
    folder = FACES_DIR / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{speaker}.jpg").write_bytes(base64.b64decode(jpeg.split(",", 1)[1]))
    rt = await runtime(session)
    photo = f"/faces/{sid}/{speaker}.jpg?v={int(time.time())}"
    rt.publish({"type": "speaker", "id": speaker, "photo": photo, "photo_source": "camera"})
    return {"photo": photo}


@api.get("/live/chapters")
async def chapters(session: str = DEFAULT):
    """Who spoke when, from the official log, for the player's timeline. A recorded sitting shows
    all of it (it is an index of the recording); a live one only what has been published."""
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = await runtime(session)
    if not rt.feed:
        return {"chapters": [{"t": start, "kind": "chair" if name == rt.cfg.chair else "member",
                              "name": name, "party": rt.cfg.participant_parties.get(name)}
                             for start, _, name in rt.cfg.speaker_cues]}
    limit = rt.revealed_until if rt.cfg.live else float("inf")
    return {"chapters": [{"t": e.t, "kind": e.kind, "name": e.name or e.label, "party": e.party, "role": e.role}
                         for e in rt.feed.entries if e.t >= -5 and e.t <= limit and e.kind in ("member", "chair", "procedure", "item")]}


# -- finding other sittings on parliamentlive.tv --------------------------------------------
@api.get("/live/catalog/recent")
async def catalog_recent():
    try:
        return {"events": await catalog.recent(http_client)}
    except httpx.HTTPError as error:
        return JSONResponse({"error": f"parliamentlive.tv did not answer ({type(error).__name__})"}, status_code=502)


@api.get("/live/catalog/search")
async def catalog_search(day: str, house: str = ""):
    try:
        return {"events": await catalog.search(http_client, day, house)}
    except (httpx.HTTPError, ValueError) as error:
        return JSONResponse({"error": f"Search failed ({type(error).__name__})"}, status_code=502)


@api.get("/live/catalog/agenda")
async def catalog_agenda(event: str):
    try:
        return await catalog.agenda(http_client, event)
    except Exception as error:
        return JSONResponse({"error": f"Could not read that event ({type(error).__name__})"}, status_code=502)


@api.post("/live/catalog/import")
async def catalog_import(request: Request):
    body = await request.json()
    try:
        job = importer.start(body["event"], body["title"], body.get("house", "House of Commons"),
                             body["video_start"], float(body["from_t"]), min(float(body.get("minutes", 20)), 60))
    except (KeyError, ValueError) as error:
        return JSONResponse({"error": f"Missing or invalid field: {error}"}, status_code=400)
    return job


@api.get("/live/catalog/job")
async def catalog_job(id: str):
    job = importer.status(id)
    return job or JSONResponse({"error": "no such import"}, status_code=404)


# -- audio in ------------------------------------------------------------------------------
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
        if not known(session) or not 0 <= offset <= 12 * 3600:
            await ws.close(code=1008)
            return
        rt = await runtime(session)
        if rt.stream_task and not rt.stream_task.done():
            rt.stream_task.cancel()                   # one audio source per sitting
        if not rt.cfg.mic:                            # mic debates say "ready" once the voices are learnt
            await ws.send_json({"type": "ready"})
        rt.stream_task = asyncio.current_task()
        await rt.stream(ws, offset)
        await ws.send_json({"type": "done"})
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception as error:
        log.exception("live stream ended")
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "message": f"The live connection stopped ({type(error).__name__}). Press play to reconnect."})
    finally:
        with contextlib.suppress(Exception):
            await ws.close()


api.mount("/media", StaticFiles(directory=VIDEO_DIR, check_dir=False), name="media")
api.mount("/faces", StaticFiles(directory=FACES_DIR), name="faces")
api.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if args.port != PORT:     # the port also names the hub URL and log, fixed at import: restart with it set
        os.environ["DESPATCH_PORT"] = str(args.port)
        os.environ["DESPATCH_HUB"] = f"http://127.0.0.1:{args.port}/hub"
        os.execv(sys.executable, [sys.executable, "-m", "despatch.live"])
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", stream=sys.stderr)
    for noisy in ("httpx", "httpx2", "mistralai", "mistralai.vibe"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if not os.getenv("MISTRAL_API_KEY"):
        raise SystemExit("MISTRAL_API_KEY is missing (.env)")
    uvicorn.run(api, host="127.0.0.1", port=args.port, log_level="warning", timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
