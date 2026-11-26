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
from fastapi.responses import JSONResponse, Response, StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from mistralai.client import Mistral  # noqa: E402
from mistralai.client.models import AudioFormat  # noqa: E402

from despatch.alerts.api import AlertService  # noqa: E402
from despatch.analysis import TurnAnalyzer  # noqa: E402
from despatch.analysis.analyst import OWN as ANALYST_OWN, SessionAnalyst  # noqa: E402
from despatch.analysis.house import house_context_for  # noqa: E402
from despatch.graph.reducer import apply_patch, as_sorted, empty  # noqa: E402
from despatch.hub.app import create_app  # noqa: E402
from despatch.hub.jobs import Runner, event_key, will_retry  # noqa: E402
from despatch.hub.store import Hub, SessionState  # noqa: E402
from despatch.memory.api import mount as memory_mount  # noqa: E402

from . import catalog, editor  # noqa: E402
from . import work as live_work  # noqa: E402
from .auto_briefing import AutoBriefer  # noqa: E402
from .briefing_export import BriefingStore, clip_url, docx_name, to_docx, uk_hhmm  # noqa: E402
from .ingest import FileSource, IngestManager, ParliamentSource, Source, WebSocketSource, event_info  # noqa: E402
from .feeds import FloorEntry, ParliamentLiveLog, ParliamentNowFeed, key, utc  # noqa: E402
from .members import Members, Roster  # noqa: E402
from .reader import Reader  # noqa: E402
from .turns import Identity, Turn, TurnBuilder, chair_title  # noqa: E402

log = logging.getLogger("despatch.live")
RATE = 16000
ASR_DELAY = 0.5           # Voxtral target_streaming_delay (0.48 s): a word was said ~0.5 s earlier
UA = {"User-Agent": "Marx/0.1 (hackathon prototype)"}
HUB_LOG = ROOT / f"_local/live/hub-{PORT}.sqlite3"   # one log per server, so two servers never mix
HUB_JSONL = ROOT / f"_local/live/hub-{PORT}.jsonl"   # the old log, imported once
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


# ------------------------------------------------------------------------------------ the sitting's state
def fold(events: list[dict]) -> dict:
    """Dashboard snapshot of one sitting from its hub events (everything after the last reset)."""
    st = {"turns": {}, "claims": {}, "checks": {}, "speakers": {}, "insights": {}, "points": {},
          "topics": {}, "divisions": {}, "floor": [], "graph": empty(), "briefing": None,
          "qas": {}, "commitments": {}, "chapters": {}, "interjections": {}, "hansard": None, "reviews": {}}
    for ev in events:
        kind = ev["type"]
        if kind == "session.reset":
            st = fold([])
        elif kind == "turn":
            st["turns"][ev["id"]] = ev
        elif kind == "turn.update":       # B4: Hansard's speaker and text alongside ours
            if ev["id"] in st["turns"]:
                st["turns"][ev["id"]] = {**st["turns"][ev["id"]], **{k: v for k, v in ev.items() if k != "type"}}
        elif kind == "hansard":
            st["hansard"] = ev
        elif kind == "check.review":      # E8: an editor confirmed or overrode a verdict
            st["reviews"][ev["claim_id"]] = ev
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
        elif kind in ("qa", "commitment", "chapter", "interjection"):
            st[kind + "s"][ev["id"]] = ev
        elif kind in ("qa.retract", "commitment.retract", "chapter.retract", "interjection.retract"):
            st[kind.split(".")[0] + "s"].pop(ev["id"], None)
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
        self.house = house_context_for(cfg)
        self.analyzer = TurnAnalyzer(session=cfg.id, briefing=cfg.briefing, house=self.house)
        if cfg.topics:
            self.analyzer.topics = dict(cfg.topics)
        self.reader = Reader(cfg.briefing, cfg.question, cfg.stance_labels,
                             lang=self.house.language, house=self.house.prompt_block())
        # Q→A with CLARITY ratings, commitments, interjections and chapters (D1, D4, D5, D7)
        self.analyst = SessionAnalyst(cfg.id, house=self.house, briefing=cfg.briefing)
        self.chapters_lock = asyncio.Lock()
        self.reader_lock = asyncio.Lock()
        self.graph = None
        self.turns: list[dict] = []
        self.used_ids: set[str] = set()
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
            hub.publish([event], [event_key(event)])   # inside a durable job: stored once however often it runs
        except Exception as error:   # a bad event must never stop the live chain
            log.warning("rejected %s: %s", event.get("type"), error)
            return
        if event["type"] not in ANALYST_OWN:      # rule-based follow-ups: interjections, chapter edges
            try:
                for ev in self.analyst.observe(event):
                    self.publish(ev)
            except Exception as error:   # noqa: BLE001
                log.warning("analyst could not observe %s: %s", event.get("type"), error)

    def status(self):
        self.publish({"type": "status", **self.stats, "coverage": self.coverage})

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)
        return task

    def resume(self):
        """Pick up where a previous run of the server left this sitting."""
        mine = [e for e in hub.events if e.get("session") == self.cfg.id]
        last_reset = max((i for i, e in enumerate(mine) if e["type"] == "session.reset"), default=-1)
        with contextlib.suppress(Exception):
            self.analyst.replay(mine[last_reset + 1:])
        st = fold(mine)
        turns = sorted(st["turns"].values(), key=lambda t: t["t_start"])
        for t in turns:
            self.analyzer.observe(t)
        self.turns = turns
        self.used_ids = {t["id"] for t in turns}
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
                self.cfg = catalog.refine_government(self.cfg, self.feed)   # who is in government, from the log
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

    def next_id(self, t: float) -> str:
        """A turn is named after the moment it starts (ms from second 0 of the sitting), so the
        same speech gets the same id after a reconnect, a restart or a re-run (A3)."""
        ms = max(0, round(t * 1000))
        while f"t_{ms:08d}" in self.used_ids:
            ms += 1
        self.used_ids.add(f"t_{ms:08d}")
        return f"t_{ms:08d}"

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
        if os.getenv("DESPATCH_IDENTITY_ONLY", "0") == "1":   # recording identity fixtures: no analysis calls
            return
        live_work.submit(work, "analyse", self.cfg.id, hub.seq, turn=event)   # durable jobs (A5)
        live_work.submit(work, "read", self.cfg.id, hub.seq, turn=event)
        self.spawn(self.analyse_more(event))

    async def analyse_more(self, turn: dict):
        """Q→A pairs and commitments for a closed turn, then chapter summaries that are due."""
        try:
            for ev in await self.analyst.analyse_turn(turn):
                self.publish(ev)
        except Exception as error:   # noqa: BLE001
            log.warning("Q→A / commitments failed for %s: %s", turn["id"], error)
        if self.chapters_lock.locked():
            return
        async with self.chapters_lock:
            try:
                for ev in await self.analyst.refresh_chapters():
                    self.publish(ev)
            except Exception as error:   # noqa: BLE001
                log.warning("chapter summaries failed: %s", error)

    async def analyse(self, turn: dict):
        started = time.perf_counter()
        try:
            events = await self.analyzer.analyse(turn)
        except Exception as error:
            if will_retry():         # a durable job with attempts left: try again later
                raise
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
                live_work.submit(work, "brief", self.cfg.id, hub.seq, topic=topic)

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
            if will_retry():
                raise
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
                if will_retry():
                    raise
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
                           moderator=None if self.cfg.uk_commons else self.cfg.chair, speaker_cues=self.cfg.speaker_cues,
                           roster=Roster(self.members), chair_name=self.cfg.chair or "Mr Speaker",
                           chair_title=chair_title(self.cfg.house))
        builder.script = list(self.cfg.script)
        return builder

    # -- one audio stream ------------------------------------------------------------
    async def stream(self, source: Source, offset: float, job: dict | None = None, record: bool = False) -> float:
        """Feed one audio source to Voxtral and the turn builder. Returns the position reached."""
        from despatch.eval.fixtures import Recorder
        client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        position = offset
        last_sound = offset
        builder = await self.resume_builder(offset)
        rec = Recorder.maybe(self.cfg, offset, source.kind, self.voices, self.feed, forced=record)
        await self.reveal(position)
        self.stats["source"] = source.kind
        async with await client.audio.realtime.connect(
                model="voxtral-mini-transcribe-realtime-3", diarize=True, language=self.cfg.audio_language,
                speaker_references=self.voices or None, context_bias=list(self.cfg.context_bias) or None,
                audio_format=AudioFormat(encoding="pcm_s16le", sample_rate=RATE),
                target_streaming_delay_ms=480) as upstream:

            async def send_audio():
                nonlocal position, last_sound
                async for data in source.frames():
                    if isinstance(data, dict):           # control: the operator names who is speaking
                        with contextlib.suppress(ValueError, KeyError):
                            builder.force(data["speaker"], max(offset, position - ASR_DELAY))
                        continue
                    samples = array("h", data)
                    position += len(samples) / RATE
                    if job is not None:
                        job["position"] = round(position, 1)
                    self.cover(offset, position)
                    if samples and sum(v * v for v in samples[::8]) * 8 > len(samples) * 180 ** 2:
                        last_sound = position
                    await upstream.send_audio(data)
                await upstream.flush_audio()
                await upstream.end_audio()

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
                    if voice != getattr(builder, "_last_label", None):      # who Voxtral thinks is talking
                        log.info("%s voice label %r at %.1f s: %r", self.cfg.id, voice, t, ev.text[:40])
                        builder._last_label = voice
                    builder.add(voice, ev.text, t)
                    if rec:
                        rec.segment(t, voice, ev.text, position)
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
                                      silent_s=round(position - last_sound, 1), heartbeat=round(time.time(), 1))
                    self.status()

            tick = asyncio.create_task(ticker())
            try:
                async with asyncio.TaskGroup() as group:
                    group.create_task(send_audio())
                    group.create_task(words())
            finally:
                tick.cancel()
                if source.end_reason == "stream stopped":
                    self.park(builder, position)     # a pause: the turn continues if the audio resumes here
                else:
                    await builder.flush(position, source.end_reason)
                if rec:
                    rec.close(position, source.end_reason, self.feed)
                self.stats["listening"] = False
                self.status()
        return position


# ------------------------------------------------------------------------------------ app
hub = Hub(HUB_LOG, import_jsonl=HUB_JSONL, database_url=os.getenv("DESPATCH_DATABASE_URL") or None)   # A4
work = Runner(hub.jobs, owner=f"live:{os.uname().nodename}:{PORT}")   # A5: durable jobs in the same store
bus = Bus()
runtimes: dict[str, Runtime] = {}
http_client: httpx.AsyncClient | None = None
importer = catalog.Importer()
ingest = IngestManager()
background: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app):
    global http_client
    http_client = httpx.AsyncClient(headers=UA, follow_redirects=True)
    live_work.install(work, runtime)
    background.add(asyncio.create_task(work.run()))   # resumes what a previous run left pending
    background.update(alerts.start(http_client, week_cache))   # F1–F6: one hub subscription, see despatch.alerts
    if os.getenv("DESPATCH_FACTCHECK", "1") == "1":
        async def factcheck():
            await asyncio.sleep(1.0)        # let uvicorn start serving /hub first
            from despatch.factcheck import worker
            await worker.main(runner=work)
        background.add(asyncio.create_task(factcheck()))
    if os.getenv("DESPATCH_HANSARD_POLL", "1800") not in ("", "0"):     # B4: correct recent sittings once Hansard is out
        background.add(asyncio.create_task(hansard_poller().run()))
    yield
    await work.stop()                       # running jobs go back to pending for the next start
    for session in list(ingest.jobs):
        await ingest.stop(session)
    for task in list(background) + [t for rt in runtimes.values() for t in rt.jobs]:
        task.cancel()
    await http_client.aclose()


api = FastAPI(title="Marx live", lifespan=lifespan)
api.mount("/hub", create_app(hub))
# Public API v1 with webhooks, and the MCP endpoint (H5-H6): /api/v1 (docs at /docs), /mcp
from despatch.api import install as install_public_api  # noqa: E402

install_public_api(api, hub, all_sessions, port=PORT)

# Memory across sittings (G1-G5, D6): search, chat with citations, profiles, consistency, evasion
memory_mount(api, hub, ROOT, PORT)
# Alerts (F1–F6, F8) keep their own store under _local/alerts/ and read every hub event once.
alerts = AlertService(hub, root=ROOT / "_local/alerts", sittings=all_sessions,
                      public_url=os.getenv("DESPATCH_PUBLIC_URL", f"http://127.0.0.1:{PORT}"),
                      followed=lambda: {rt.cfg.parliamentlive_event: s for s, rt in runtimes.items()
                                        if rt.cfg.live and rt.cfg.parliamentlive_event})
api.include_router(alerts.router)


def hansard_poller():
    from .hansard_pass import Poller

    async def get_state(session: str) -> dict:
        return await state(session)

    async def publish(events: list[dict]):
        hub.publish(events)

    return Poller(sessions=lambda: all_sessions().values(), get_state=get_state, publish=publish,
                  rebrief=compose_briefing, every_s=float(os.getenv("DESPATCH_HANSARD_POLL", "1800")))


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
            "claims": list(st["claims"].values()), "checks": editor.with_reviews(st["checks"], st["reviews"]),
            "editor_mode": editor.editor_mode(),
            "speakers": list(st["speakers"].values()), "insights": list(st["insights"].values()),
            "points": st["points"], "topics": list(st["topics"].values()),
            "divisions": list(st["divisions"].values()), "floor": st["floor"], "graph": as_sorted(st["graph"]),
            "briefing": st["briefing"], "hansard": st["hansard"],
            "qas": list(st["qas"].values()), "commitments": list(st["commitments"].values()),
            "chapters_live": sorted(st["chapters"].values(), key=lambda c: c.get("t_start") or 0),
            "interjections": list(st["interjections"].values()),
            "coverage": rt.coverage if rt else coverage_of(list(st["turns"].values())),
            "status": rt.stats if rt else None}


@api.get("/live/stream")
async def stream(request: Request, session: str = DEFAULT):
    """Everything a dashboard needs, live: hub events of this sitting plus captions and status.
    Durable events carry the hub seq as SSE `id:`, so a dropped connection resumes with
    `Last-Event-ID` (or `?since=`) and misses nothing."""
    queue: asyncio.Queue = asyncio.Queue()
    sub = hub.subscribe(None, session)
    entry = (session, queue)
    bus.subs.add(entry)
    resume = request.query_params.get("since") or request.headers.get("last-event-id")
    try:
        since = int(resume) if resume else None
    except ValueError:
        since = None
    backlog, last = hub.resume(since, sub)

    async def pump():
        while True:
            seq, event = await sub.queue.get()
            if seq > last:
                queue.put_nowait((seq, event))

    pumping = asyncio.create_task(pump())

    def frame(seq, event) -> str:
        head = f"id: {seq}\n" if seq else ""
        return f"{head}data: {json.dumps(event, ensure_ascii=False)}\n\n"

    async def events():
        try:
            yield f"retry: 2000\n: connected {last}\n\n"
            for seq, event in backlog:
                yield frame(seq, event)
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), 15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield frame(*item) if isinstance(item, tuple) else frame(None, item)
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
    live_work.drop(work, session)
    if old:
        for task in list(old.jobs):
            task.cancel()
        if old.stream_task:
            old.stream_task.cancel()
    hub.publish([{"type": "session.reset", "session": session}])
    hub.sessions[session] = SessionState(session)     # the team's /hub/state starts clean too
    await runtime(session)
    return {"reset": session}


@api.post("/live/restore")
async def restore(session: str = DEFAULT):
    """Put a sitting back exactly as it was prepared for the pitch (from _local/live/pitch-snapshot-<port>.jsonl):
    whatever was analysed live since is dropped, so the demo can be run again from the same point."""
    snap = ROOT / f"_local/live/pitch-snapshot-{PORT}.jsonl"
    if not known(session) or not snap.exists():
        return JSONResponse({"error": "no prepared snapshot for this sitting"}, status_code=404)
    events = [json.loads(line) for line in snap.read_text().splitlines() if line.strip()]
    mine = [e for e in events if e.get("session") == session]
    last = max([i for i, e in enumerate(mine) if e["type"] == "session.reset"], default=-1)
    mine = [e for e in mine[last + 1:] if e["type"] != "session.reset"]
    if not mine:
        return JSONResponse({"error": "the snapshot has nothing for this sitting"}, status_code=404)
    old = runtimes.pop(session, None)
    live_work.drop(work, session)
    if old:
        for task in list(old.jobs):
            task.cancel()
        if old.stream_task:
            old.stream_task.cancel()
    hub.publish([{"type": "session.reset", "session": session}])
    hub.sessions[session] = SessionState(session)
    hub.publish(mine)
    rt = await runtime(session)
    return {"restored": session, "events": len(mine), "coverage": rt.coverage}


@api.post("/live/prepare")
async def prepare(session: str = DEFAULT):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = await runtime(session)
    if not rt.cfg.live and not rt.cfg.mic and not getattr(rt, "warming", None):
        rt.warming = asyncio.create_task(rt.warm(until=3600))
    return {"session": session, "voices": sorted(rt.voices), "feed": len(rt.feed.entries) if rt.feed else 0}


# -- the briefing (H1: stored, shareable, exported; F7: written by itself when the sitting ends) ----
briefings = BriefingStore()


class BriefingError(Exception):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def last_speech_end(session: str) -> float | None:
    """End (s) of the last speech analysed in a sitting, None if nothing yet."""
    turns = fold([e for e in hub.events if e.get("session") == session])["turns"].values()
    return max((t["t_end"] for t in turns), default=None)


async def compose_briefing(session: str, auto: bool = False) -> dict:
    """Write the end-of-sitting briefing from everything analysed so far (about 10-20 s), keep it on
    disk (its share URL) and publish it as a `briefing` event."""
    rt = await runtime(session)
    cfg = rt.cfg
    st = fold([e for e in hub.events if e.get("session") == session])
    turns = sorted(st["turns"].values(), key=lambda t: t["t_start"])
    speaking = [t for t in turns if t["side"] != "chair"]
    if len(speaking) < 2:
        raise BriefingError("Not enough has been said yet. Play more of the sitting first.", 400)
    from .reader import write_briefing
    hhmm = lambda t: uk_hhmm(cfg.clip_start_utc, t)
    lines = []
    for t in speaking:
        ins = st["insights"].get(t["id"], {})
        pts = st["points"].get(t["id"], {})
        claims = [c for c in st["claims"].values() if c["turn_id"] == t["id"]]
        lines.append(f"[{hhmm(t['t_start'])} #{t['id']}] {t['speaker']}{' (' + t['role'] + ')' if t.get('role') else ''}, {t.get('party') or ''}")
        if ins.get("headline"):
            lines.append(f"  headline: {ins['headline']}")
        if ins.get("answer") in ("partial", "not_addressed"):
            lines.append(f"  answer: {ins['answer']} ({ins.get('answer_note', '')})")
        if ins.get("position") not in (None, "unclear", "not_stated"):
            lines.append(f"  position: {ins['position']} ({ins.get('position_reason', '')})")
        for c in claims:
            k = st["checks"].get(c["id"])
            status = editor.effective(k, st["reviews"].get(c["id"]))      # E8: in editor mode, reviewed verdicts only
            verdict = f" [fact-check: {status}: {k.get('conclusion') or k.get('summary', '')}]" if status and status != "unverified" else ""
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
        raise BriefingError("The briefing could not be written. Try again.", 502) from error
    data = out.model_dump()
    by_id, clips = {t["id"]: t for t in turns}, []
    for c in data.pop("clips", []):       # the model picks speeches; their times and links are ours
        t = by_id.get(c["turn_id"].lstrip("#"))
        if t and t["id"] not in {x["turn_id"] for x in clips}:
            clips.append({**c, "turn_id": t["id"], "time": hhmm(t["t_start"]), "t_start": t["t_start"], "t_end": t["t_end"],
                          "url": clip_url(cfg.parliamentlive_event, cfg.clip_start_utc, t["t_start"], t["t_end"])})
    event = {"type": "briefing", "id": "briefing", "session": session, "turns": len(turns),
             "until": round(turns[-1]["t_end"], 1), "from": round(speaking[0]["t_start"], 1),
             "from_hhmm": hhmm(speaking[0]["t_start"]), "until_hhmm": hhmm(turns[-1]["t_end"]),
             "seconds": round(time.perf_counter() - started, 1), "auto": auto,
             "title": cfg.title, "house": cfg.house, "date": cfg.date, "event": cfg.parliamentlive_event,
             "clip_start_utc": cfg.clip_start_utc, **data, "clips": clips[:6]}
    event = briefings.save(event)
    rt.publish(event)
    return event


@api.post("/live/review")
async def review(request: Request):
    """E8: an editor confirms or overrides a verdict: {session, claim_id, decision, status?, note?, reviewer?}."""
    body = await request.json()
    session = str(body.get("session") or "")
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    st = fold([e for e in hub.events if e.get("session") == session])
    try:
        event = editor.review_event(session, body, st["checks"].get(str(body.get("claim_id") or "")))
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    hub.publish([event])
    return event


@api.post("/live/briefing")
async def briefing(session: str = DEFAULT):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    try:
        return await compose_briefing(session)
    except BriefingError as error:
        return JSONResponse({"error": str(error)}, status_code=error.status)


@api.get("/live/briefing/{name}")
async def briefing_read(name: str, v: str | None = None):
    """The latest briefing of a sitting (`?v=` a given version): `<session>` as JSON, `<session>.docx` as Word."""
    docx = name.endswith(".docx")
    session = name[:-5] if docx else name
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    b = briefings.get(session, v)
    if b is None and v is None:      # written before briefings were kept on disk
        b = fold([e for e in hub.events if e.get("session") == session])["briefing"]
    if not b:
        return JSONResponse({"error": "No briefing has been written for this sitting yet."}, status_code=404)
    cfg = all_sessions()[session]
    b = {"title": cfg.title, "house": cfg.house, "date": cfg.date, "event": cfg.parliamentlive_event,
         "clip_start_utc": cfg.clip_start_utc, **b}
    if docx:
        return Response(to_docx(b), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": f'attachment; filename="{docx_name(b)}"'})
    return {**b, "versions": briefings.versions(session)}


autobrief = AutoBriefer(write=lambda session: compose_briefing(session, auto=True), coverage_end=last_speech_end,
                        latest_auto=briefings.latest_auto, event_info=lambda event: event_info(http_client, event))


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


week_cache = catalog.WeekCache()


@api.get("/live/catalog/week")
async def catalog_week(back: int = 3, ahead: int = 4, fresh: bool = False):
    """This week on parliamentlive.tv, by day, each event with its status (cached for two minutes)."""
    try:
        return await week_cache.get(http_client, min(max(back, 0), 7), min(max(ahead, 0), 7), fresh)
    except (httpx.HTTPError, ValueError) as error:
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


# -- server-side ingest (A1) ---------------------------------------------------------------
@api.post("/live/ingest/start")
async def ingest_start(request: Request):
    """Start listening on the server: {"session", "offset"?, "until"?, "source"?: "auto"|"file"|"parliamentlive",
    "speed"?}. Any number of dashboards can then watch; none of them sends audio."""
    body = await request.json()
    session = body.get("session") or DEFAULT
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    cfg = all_sessions()[session]
    if cfg.mic:
        return JSONResponse({"error": "microphone debates are captured by the browser"}, status_code=400)
    rt = await runtime(session)
    offset = float(body.get("offset", rt.coverage[-1][1] if rt.coverage and body.get("resume") else cfg.start_at))
    until = float(body["until"]) if body.get("until") is not None else None
    kind = body.get("source", "auto")
    if kind == "auto":
        kind = "file" if cfg.has_video else "parliamentlive"
    if kind == "parliamentlive" and not cfg.parliamentlive_event:
        return JSONResponse({"error": "this sitting has no parliamentlive.tv event"}, status_code=400)
    if kind == "file" and not cfg.has_video:
        return JSONResponse({"error": "the recording is not on disk"}, status_code=400)
    # Voxtral Realtime sends no word timestamps: a word is dated by how much audio has been sent. Faster
    # than real time, Voxtral falls behind, every word is dated late and speaker changes land in the
    # wrong place, so a recording plays at real time at most.
    speed = min(max(float(body.get("speed", 1.0)), 0.25), 1.0)
    record = bool(body.get("record"))     # keep a replayable identity fixture (despatch.eval.fixtures)

    async def make_source(position: float) -> Source:
        if kind == "file":
            return FileSource(ffmpeg(), str(cfg.video_path), position, until, speed)
        return await ParliamentSource.open(http_client, ffmpeg(), cfg.parliamentlive_event, cfg.clip_start_utc,
                                           position, until)

    async def run(source: Source, position: float, job: dict) -> float:
        if rt.stream_task and not rt.stream_task.done():
            rt.stream_task.cancel()                       # a browser that was sending audio stops
        rt.stream_task = asyncio.current_task()
        return await rt.stream(source, position, job, record=record)

    await ingest.stop(session)
    job = ingest.start(session, make_source, run, offset, until)
    autobrief.watch(session, ingest.jobs[session], cfg.parliamentlive_event, cfg.clip_start_utc,   # F7
                    live=cfg.live and kind == "parliamentlive")
    return job


@api.post("/live/ingest/stop")
async def ingest_stop(session: str = DEFAULT):
    await ingest.stop(session)
    return ingest.status(session)


@api.get("/live/ingest")
async def ingest_status(session: str | None = None):
    return ingest.status(session)


@api.post("/live/follow")
async def follow(request: Request):
    """Create a sitting from a parliamentlive.tv event (live or archived) with no download, and
    start listening to it on the server: {"event", "title"?, "house"?, "from_t"?}."""
    body = await request.json()
    try:
        cfg = await catalog.follow(http_client, body["event"], body.get("title"), body.get("house"))
    except KeyError:
        return JSONResponse({"error": "event is required"}, status_code=400)
    except Exception as error:   # noqa: BLE001
        return JSONResponse({"error": f"Could not open the event: {error}"}, status_code=502)
    rt = await runtime(cfg.id)

    async def make_source(position: float) -> Source:
        return await ParliamentSource.open(http_client, ffmpeg(), cfg.parliamentlive_event, cfg.clip_start_utc, position)

    async def run(source: Source, position: float, job: dict) -> float:
        rt.stream_task = asyncio.current_task()
        return await rt.stream(source, position, job)

    offset = float(body.get("from_t", 0))
    if cfg.live and "from_t" not in body:   # join a live sitting a little behind the edge
        from datetime import datetime, timezone
        offset = max(0.0, (datetime.now(timezone.utc) - utc(cfg.clip_start_utc)).total_seconds() - 30)
    await ingest.stop(cfg.id)
    job = ingest.start(cfg.id, make_source, run, offset)
    autobrief.watch(cfg.id, ingest.jobs[cfg.id], cfg.parliamentlive_event, cfg.clip_start_utc, live=cfg.live)   # F7
    return {"session": cfg.public(), "ingest": job}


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
        if ingest.running(session):     # the server owns the audio: the dashboard just watches
            await ws.send_json({"type": "server-ingest", "message": "The server is already listening to this sitting."})
            return
        if rt.stream_task and not rt.stream_task.done():
            rt.stream_task.cancel()                   # one audio source per sitting
        await ws.send_json({"type": "ready"})
        rt.stream_task = asyncio.current_task()
        await rt.stream(WebSocketSource(ws), offset)
        await ws.send_json({"type": "done"})
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except BaseExceptionGroup as group:     # the stream's task group wraps a closed tab as a group
        _, rest = group.split((WebSocketDisconnect, asyncio.CancelledError))
        if rest is not None:
            log.error("live stream ended", exc_info=rest)
            with contextlib.suppress(Exception):
                await ws.send_json({"type": "error", "message": "The live connection stopped. Press play to reconnect."})
    except Exception as error:
        log.exception("live stream ended")
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "message": f"The live connection stopped ({type(error).__name__}). Press play to reconnect."})
    finally:
        with contextlib.suppress(Exception):
            await ws.close()


api.mount("/media", StaticFiles(directory=VIDEO_DIR, check_dir=False), name="media")
api.mount("/faces", StaticFiles(directory=FACES_DIR), name="faces")
# The dashboard: the React build (ui/, `npm run build`). `npm run dev` serves it with hot reload instead.
UI_DIR = ROOT / "ui" / "dist"
if not (UI_DIR / "index.html").exists():
    log.warning("no dashboard build in %s: run `npm install && npm run build` in ui/", UI_DIR)
api.mount("/", StaticFiles(directory=UI_DIR, html=True, check_dir=False), name="web")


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
