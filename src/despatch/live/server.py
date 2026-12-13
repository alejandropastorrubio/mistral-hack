"""Arco live: follow a sitting as it happens and build the dashboard in real time.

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
import binascii
import contextlib
import dataclasses
import html as _html
import json
import logging
import os
import re
import shutil
import string
import subprocess
import sys
import time
from array import array
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from dotenv import load_dotenv

from .sessions import (
    COUNTRY_SOURCE_LABELS,  # noqa: F401  (re-exported: server.COUNTRY_SOURCE_LABELS)
    CONFIG_LOCK,
    COUNTRY_TIMEZONES,
    DEFAULT,
    FORMATS,
    LANGUAGE_COUNTRIES,
    ROOT,
    VIDEO_DIR,
    SessionConfig,
    all_sessions,
    fact_check_sources,
)
from . import sessions as _sessions
from .access import AccessGate, read_only
from .accounts import Accounts

load_dotenv(ROOT / ".env")
if (ROOT / "_local/.arco-purge-in-progress").exists():
    raise RuntimeError("Complete the interrupted pilot purge before startup")
PORT = int(os.getenv("DESPATCH_PORT", "8080"))
os.environ.setdefault("DESPATCH_HUB", f"http://127.0.0.1:{PORT}/hub")   # before importing the worker

import uvicorn  # noqa: E402
from fastapi import FastAPI, File, Form, Query, Request, UploadFile, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import JSONResponse, Response, StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from mistralai.client import Mistral  # noqa: E402
from mistralai.client.models import AudioFormat  # noqa: E402

from despatch.analysis import TurnAnalyzer  # noqa: E402
from despatch.factcheck import grounding  # noqa: E402
from despatch.factcheck.statute import intake as bill_intake, preload as bill_preload  # noqa: E402
from despatch.factcheck.statute.slots import run_parse  # noqa: E402
from despatch.factcheck.messages import check_message  # noqa: E402
from despatch.factcheck.prechecked import fingerprint as full_claim_fingerprint  # noqa: E402
from despatch.graph.reducer import apply_patch, as_sorted, empty  # noqa: E402
from despatch.hub.app import create_app  # noqa: E402
from despatch.hub.store import ClaimState, Hub, SessionState, validate as validate_event  # noqa: E402
from despatch.text import legacy_name_key, name_key, to_simplified, token_count  # noqa: E402
from despatch.translate import (  # noqa: E402
    CONTENT_TYPES,
    INSIGHT_TEXT_KEYS,
    RevisionTracker,
    TranslatorService,
    apply_translation_companion,
    content_id,
    has_translatable_content,
    normalize_lang,
    stamped_turn,
    translation_matches,
    turn_stamp,
)
from despatch.translate.export import FORMATS as EXPORT_FORMATS, MODES as EXPORT_MODES, format_transcript  # noqa: E402
from despatch.translate.service import LANG_NAMES  # noqa: E402

from despatch.analysis.llm import recoverable  # noqa: E402
from despatch.progress import check_stage, merge_spans, recording_progress, turn_spans  # noqa: E402

from . import hansard_identity
from . import catalog  # noqa: E402
from .batch import build_briefing_event, retry_failed_phases, run_batch_analysis  # noqa: E402
from . import briefing_freshness, provenance  # noqa: E402
from .briefing_export import render_briefing_docx, render_briefing_email, render_briefing_html  # noqa: E402
from .quotations import anchored_briefing, attributed_turns, claim_quote, quote_credit  # noqa: E402
from .jobs import JobManager  # noqa: E402
from .media_process import media_process  # noqa: E402
from .storage import THUMBS_DIR, ArchiveIndex, MediaStore  # noqa: E402
from .feeds import FloorEntry, ParliamentLiveLog, ParliamentNowFeed, utc  # noqa: E402
from .members import Members  # noqa: E402
from .reanalysis import Reanalysis  # noqa: E402
from .reader import Reader, TurnReading, verify_self_introduction  # noqa: E402
from .turns import Identity, Turn, TurnBuilder, is_unknown_speaker_key  # noqa: E402

log = logging.getLogger("despatch.live")
RATE = 16000
# Voxtral target_streaming_delay is 0.48 s; Phase 0 measured real ru/zh lag at 0.9-1.4 s.
ASR_DELAY = float(os.getenv("DESPATCH_ASR_DELAY", "0.5"))
UA = {"User-Agent": "Arco/0.1 (hackathon prototype)"}
HUB_LOG = ROOT / f"_local/live/hub-{PORT}.jsonl"     # one log per server, so two servers never mix
EPHEMERAL = {"caption", "status"}


def uses_uk_tax_preset(cfg: SessionConfig) -> bool:
    return cfg.mic and cfg.preset == "uk-tax" and cfg.country.lower() == "uk" and cfg.source_language.lower() == "en"


def _session_tz(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return dt_timezone.utc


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
            wav = cfg.voice_dir / f"{name_key(person['name'])}.wav"
            if not wav.exists():  # voices saved before Phase 1 used the ASCII-only key
                wav = cfg.voice_dir / f"{legacy_name_key(person['name'])}.wav"
            if wav.exists():
                out[person["name"]] = base64.b64encode(wav.read_bytes()).decode()
        return out
    for name, (video, start, length) in cfg.voice_refs.items():
        folder = ROOT / "_local/voices" / Path(video).stem
        folder.mkdir(parents=True, exist_ok=True)
        wav = folder / f"{name_key(name)}.wav"
        source = VIDEO_DIR / video
        if not wav.exists() and source.exists():
            subprocess.run([ffmpeg(), "-loglevel", "error", "-y", "-ss", str(start), "-i", str(source),
                            "-t", str(length), "-vn", "-ac", "1", "-ar", str(RATE), str(wav)], check=True)
        if wav.exists():
            out[name] = base64.b64encode(wav.read_bytes()).decode()
    return out


# ------------------------------------------------------------------------------------ the sitting's state
def _empty_state() -> dict:
    return {
        "turns": {}, "claims": {}, "checks": {}, "speakers": {}, "insights": {}, "points": {},
        "topics": {}, "divisions": {}, "floor": [], "graph": empty(), "briefing": None, "briefing_versions": [],
        "translations": {},
    }


def _fold_with_meta(events: list[dict]) -> tuple[dict, dict[str, dict], dict[str, dict]]:
    """Fold hub events into dashboard state plus internal metadata for points/point events.

    Applies monotonic revision guards on content updates and attaches translations ONLY when
    both `revision` and `source_hash` match the current active content exactly.
    """
    st = _empty_state()
    raw_tx: dict[tuple[str, str, str, int, str], dict] = {}
    evidence = ClaimState()
    points_meta: dict[str, dict] = {}
    point_items: dict[str, dict] = {}

    for ev in events:
        kind = ev["type"]
        if kind == "session.reset":
            st = _empty_state()
            raw_tx.clear()
            evidence.apply_evidence(ev)
            points_meta.clear()
            point_items.clear()
        elif kind == "evidence.cutoff":
            evidence.apply_evidence(ev)
            st["briefing"] = None
            raw_tx = {key: tx for key, tx in raw_tx.items() if key[0] not in ("check", "briefing")}
        elif kind == "turn":
            prev = st["turns"].get(ev["id"])
            t_rev = ev.get("revision")
            if prev is not None and isinstance(prev.get("revision"), int) and isinstance(t_rev, int) and t_rev < prev["revision"]:
                continue
            st["turns"][ev["id"]] = ev
        elif kind in ("claim", "claim.retract", "check"):
            if previous := evidence.apply_evidence(ev):
                st["points"].get(previous.get("turn_id"), {}).pop(ev["id"], None)
        elif kind == "graph.patch":
            with contextlib.suppress(Exception):
                apply_patch(st["graph"], ev)
        elif kind == "briefing":
            prev = st["briefing"]
            b_rev = ev.get("revision")
            if prev is not None and isinstance(prev.get("revision"), int) and isinstance(b_rev, int) and b_rev < prev["revision"]:
                continue
            st["briefing"] = ev
            if isinstance(ev.get("version_id"), str) and re.fullmatch(r"[0-9a-f]{32}", ev["version_id"]):
                st["briefing_versions"].append(ev["version_id"])
        elif kind == "topic":
            tid = ev["id"]
            prev = st["topics"].get(tid)
            t_rev = ev.get("revision")
            if prev is not None and isinstance(prev.get("revision"), int) and isinstance(t_rev, int) and t_rev < prev["revision"]:
                continue
            st["topics"][tid] = {**prev, **ev} if prev else dict(ev)
        elif kind == "insight":
            iid = ev["id"]
            prev = st["insights"].get(iid)
            i_rev = ev.get("revision")
            if isinstance(i_rev, int):
                if prev is not None and isinstance(prev.get("revision"), int) and i_rev < prev["revision"]:
                    st["insights"][iid] = {**ev, **prev}
                else:
                    st["insights"][iid] = {**(prev or {}), **ev}
            elif prev is not None and isinstance(prev.get("revision"), int) and not has_translatable_content(ev):
                merged = {**prev}
                for k, v in ev.items():
                    if k not in ("revision", "source_hash") and k not in INSIGHT_TEXT_KEYS:
                        merged[k] = v
                st["insights"][iid] = merged
            else:
                st["insights"][iid] = {**(prev or {}), **ev}
        elif kind in ("speaker", "division"):
            bucket = st[kind + "s"]
            bucket[ev["id"]] = {**bucket.get(ev["id"], {}), **ev}
        elif kind == "points":
            tid = content_id(ev)
            if not tid:
                continue
            prev_meta = points_meta.get(tid)
            p_rev = ev.get("revision")
            if prev_meta is not None and isinstance(prev_meta.get("revision"), int) and isinstance(p_rev, int) and p_rev < prev_meta["revision"]:
                continue
            st["points"].setdefault(tid, {}).update(ev.get("points", {}))
            if isinstance(p_rev, int) and ev.get("source_hash"):
                points_meta[tid] = {
                    "type": "points", "id": tid, "turn_id": tid,
                    "revision": p_rev, "source_hash": ev["source_hash"],
                    "source_lang": ev.get("source_lang"),
                    "points": st["points"][tid],
                }
        elif kind == "point":
            pid = ev.get("id")
            if not pid:
                continue
            prev_pt = point_items.get(pid)
            p_rev = ev.get("revision")
            if prev_pt is not None and isinstance(prev_pt.get("revision"), int) and isinstance(p_rev, int) and p_rev < prev_pt["revision"]:
                continue
            point_items[pid] = ev
        elif kind == "translation":
            ttype = ev.get("target_type")
            tid = ev.get("id")
            lang = ev.get("lang")
            rev = ev.get("revision")
            shash = ev.get("source_hash")
            if ttype and tid and lang and isinstance(rev, int) and shash:
                raw_tx[(ttype, tid, normalize_lang(lang), rev, shash)] = ev
        elif kind == "floor":
            st["floor"].append(ev)

    st["claims"], st["checks"] = evidence.claims, evidence.checks
    # Index active content items and resolve exact (revision, source_hash) translation matches.
    if raw_tx:
        active_items: list[tuple[str, str, dict]] = []
        for cid, item in st["claims"].items():
            active_items.append(("claim", cid, item))
        for kid, item in st["checks"].items():
            active_items.append(("check", kid, item))
        for tid, item in st["topics"].items():
            active_items.append(("topic", tid, item))
        for iid, item in st["insights"].items():
            active_items.append(("insight", iid, item))
        for tid, item in points_meta.items():
            active_items.append(("points", tid, item))
        for pid, item in point_items.items():
            active_items.append(("point", pid, item))
        if st["briefing"] is not None:
            bid = content_id(st["briefing"]) or "briefing"
            active_items.append(("briefing", bid, st["briefing"]))
        if any(key[0] == "turn" for key in raw_tx):
            # A stamped view (never the turn itself): legacy unstamped turns match as revision 1.
            for tid, item in st["turns"].items():
                rev, shash, _ = turn_stamp(item, "en")
                active_items.append(("turn", tid, {"revision": rev, "source_hash": shash}))

        # Group raw_tx by (target_type, id) for O(1) lookup per active item.
        by_target: dict[tuple[str, str], list[dict]] = {}
        for (ttype, tid, _lang, _rev, _shash), tx in raw_tx.items():
            by_target.setdefault((ttype, tid), []).append(tx)

        for ttype, item_id, item in active_items:
            candidates = list(by_target.get((ttype, item_id), ()))
            if ttype == "check" and item.get("id") and item["id"] != item_id:
                candidates.extend(by_target.get(("check", item["id"]), ()))
            for tx in candidates:
                if translation_matches(item, tx):
                    lang = normalize_lang(tx["lang"])
                    st["translations"].setdefault(ttype, {}).setdefault(item_id, {})[lang] = tx

    return st, points_meta, point_items


def fold(events: list[dict]) -> dict:
    """Dashboard snapshot of one sitting from its hub events (everything after the last reset)."""
    st, _, _ = _fold_with_meta(events)
    return st


def coverage_of(turns: list[dict], state=None) -> list[list[float]]:
    return merge_spans([*getattr(state, "processed", []), *turn_spans(turns)])


class Bus:
    """Ephemeral events (captions, status) for dashboards only."""

    def __init__(self):
        self.subs: set[tuple[str, asyncio.Queue]] = set()

    def send(self, event: dict):
        for session, queue in tuple(self.subs):
            if session == event["session"]:
                queue.put_nowait((None, event))


class Runtime:
    """Everything that belongs to one sitting: survives reconnects; rebuilt from the hub log on restart."""

    def __init__(self, cfg: SessionConfig, http: httpx.AsyncClient, *, draft: Reanalysis | None = None):
        self.conversions = jobs.conversions
        self.draft = draft
        self.briefing_lock = asyncio.Lock()
        self.retired = False
        self.cfg = cfg
        self.http = http
        self.feed: ParliamentLiveLog | None = None
        self.members = Members(http, cfg.date)
        self.analyzer = TurnAnalyzer(
            session=cfg.id,
            lang=cfg.source_language,
            briefing=cfg.briefing,
            graph_projection=os.getenv("DESPATCH_GRAPH", "0") == "1",
        )
        if cfg.topics:
            self.analyzer.topics = dict(cfg.topics)
        self.reader = Reader(cfg.briefing, cfg.question, cfg.stance_labels, lang=cfg.source_language)
        self.reader_lock = asyncio.Lock()
        self.graph = None
        self.turns: list[dict] = []
        self.count = 0
        self.revealed_until = float("-inf")
        self.profiled: set[str] = set()
        self.speaker_profiles: dict[str, dict] = {}     # speaker key -> profile as published (for naming)
        self.divisions_done: set[str] = set()
        self.jobs: set[asyncio.Task] = set()
        self.voices = voice_library(cfg)
        self.voice_numbers = {} if cfg.review_recorded_speakers else None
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
        self.identity_reviews: dict[str, tuple[dict, dict, str]] = {}
        self.bills_ready: asyncio.Task | None = None   # the pre-sitting Bill warm-up (never awaited on a claim)

    # -- plumbing ------------------------------------------------------------------
    @property
    def event_hub(self) -> Hub:
        return self.draft.hub if self.draft else hub

    def publish(self, event: dict):
        if self.retired:
            return
        event.setdefault("session", self.cfg.id)
        if event["type"] == "turn" and self.draft:
            self.draft.apply_review(event)
        if event["type"] == "turn" and self.cfg.review_recorded_speakers:
            state = self.event_hub.sessions.get(self.cfg.id)
            previous = state.turns.get(event["id"]) if state else None
            if previous and all(event.get(k) == previous.get(k) for k in ("t_start", "t_end", "text")):
                if previous.get("identity_review_id"):
                    for k in (*previous["identity_previous"], "identity_review_id", "identity_previous", "identity_evidence"):
                        event[k] = previous.get(k)
                if saved := previous.get("identity_suggestions"):
                    new = event.get("identity_suggestions") or []
                    event["identity_suggestions"] = (saved + [hint for hint in new if hint not in saved])[:12]
        if event["type"] == "claim":
            current = self.event_hub.sessions.get(self.cfg.id)
            turn = current.turns.get(event.get("turn_id")) if current else None
            if turn and turn.get("identity_review_id") and turn.get("identity_evidence"):
                event.update({k: turn.get(k) for k in ("speaker", "speaker_key", "member_id", "party", "side")})
        if event["type"] in EPHEMERAL:
            if not self.draft:
                bus.send(event)
            return
        tracker = self.draft.revisions if self.draft else revisions
        tracker.stamp(event, self.cfg.source_language)
        try:
            self.event_hub.publish([event])
        except Exception as error:   # a bad event must never stop the live chain
            if self.draft:
                self.draft.failed = True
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
        revisions.seed_from_events(hub.events, session=self.cfg.id)
        st = fold([e for e in self.event_hub.events if e.get("session") == self.cfg.id])
        turns = sorted(st["turns"].values(), key=lambda t: t["t_start"])
        for t in turns:
            self.analyzer.observe(t)
            if self.voice_numbers is not None:
                original = t.get("identity_previous") or t
                key = original.get("speaker_key") or ""
                number = re.fullmatch(r"Speaker (\d+)", original.get("speaker") or "")
                if key.startswith("cluster:") and number:
                    self.voice_numbers[key.removeprefix("cluster:")] = int(number[1])
        self.turns = turns
        self.count = max((int(t["id"].split("_")[-1]) for t in turns if t["id"].split("_")[-1].isdigit()), default=0)
        self.coverage = coverage_of(turns, self.event_hub.sessions.get(self.cfg.id))
        self.profiled = set(st["speakers"])
        self.speaker_profiles = {k: dict(v) for k, v in st["speakers"].items()}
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
            turn = st["turns"].get(i.get("turn_id"), {})
            if is_unknown_speaker_key(turn.get("speaker_key")):
                continue        # an unidentified voice has no position of its own
            name = turn.get("speaker")
            if name and i.get("position") not in (None, "unclear", "not_stated"):
                self.reader.positions[name] = i["position"]
        for c in st["claims"].values():
            self.topic_claims[c["topic_id"]] = self.topic_claims.get(c["topic_id"], 0)
        self.stats.update(turns=len(turns), claims=len(st["claims"]))

    async def recheck(self):
        """Claims whose fact-check was still running when the server stopped go back to the checker."""
        await asyncio.sleep(4)          # the in-process checker subscribes to the hub first
        st = fold([e for e in self.event_hub.events if e.get("session") == self.cfg.id])
        for c in st["claims"].values():
            k = st["checks"].get(c["id"])
            if c.get("checkable") and check_stage(k) in ("waiting", "provisional"):
                self.publish(dict(c))

    async def start(self, *, recheck=True):
        if not self.draft:
            self.resume()
            if recheck:
                self.spawn(self.recheck())
        if self.cfg.parliamentlive_event:
            try:
                self.feed = await ParliamentLiveLog(
                    self.cfg.parliamentlive_event, self.cfg.clip_start_utc, self.cfg.house
                ).load(self.http)
                log.info("%s: official log with %d entries", self.cfg.id, len(self.feed.entries))
            except httpx.HTTPError as error:
                log.warning("no official log (%s); identity from voices only", error)
        if bill_preload.ENABLED:
            # Non-blocking: live, replay, /live/prepare and batch all pass through here. Restart-safe (SQLite lease).
            self.bills_ready = self.spawn(bill_preload.preload_session(self.cfg, self.feed, self.http))
            if not self.draft and self.cfg.uk_commons and not self.cfg.mic and bill_preload.live_today(self.cfg):
                self.spawn(self.bill_business())   # today's Annunciator business line, for a live sitting only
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
                people.setdefault(name_key(e.name), e)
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
        if who.kind == "unknown":
            return "unknown"
        # a participant's configured side wins in every sitting, not only our own mic debates
        side = (self.cfg.participant(who.name) or {}).get("side")
        if side in ("for", "against", "neutral"):
            return {"for": "government", "against": "opposition", "neutral": "chair"}[side]
        if self.cfg.mic:
            return "unknown"
        if who.kind == "chair":
            return "chair"
        if not who.party:
            return "unknown"
        return "government" if who.party in self.cfg.government_parties else "opposition"

    def next_id(self) -> str:
        self.count += 1
        return f"t_{self.count:04d}"

    def record_audio(self, intervals):
        spans = merge_spans(intervals)
        if spans:
            self.coverage = merge_spans([*self.coverage, *spans])
            self.publish({"type": "audio.processed", "intervals": spans})

    def fail_phase(self, phase: str, error: Exception, turn_id: str = ""):
        if self.draft:
            self.draft.failed = True
        self.publish({"type": "analysis.failed", "phase": phase, "turn_id": turn_id,
                      "retryable": recoverable(error)})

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

    async def bill_business(self):
        """A live sitting: warm the Bill named by today's current Annunciator business (plan 2.1 source 4)."""
        if self.bills_ready is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(self.bills_ready)   # never two warm-ups of one sitting at once
        try:
            info = ParliamentNowFeed.parse(await ParliamentNowFeed().message(self.http, "current"))
        except (httpx.HTTPError, ValueError):
            return
        await bill_preload.follow_business(self.cfg, self.feed, self.http, info["business"])

    async def business(self, position: float):
        """Current business from the Annunciator screens (Parliament Now), when it has that moment."""
        when = (utc(self.cfg.clip_start_utc) + timedelta(seconds=position)).strftime("%Y-%m-%dT%H:%M:%S")
        try:
            info = ParliamentNowFeed.parse(await ParliamentNowFeed().message(self.http, "current" if self.cfg.live else when))
        except (httpx.HTTPError, ValueError):
            return
        if info["business"] and info["business"] != self.last_business:
            self.last_business = info["business"]
            if self.cfg.live and bill_preload.ENABLED:
                # A Bill announced mid-sitting is warmed too (live sittings happening today only: `follow_business`).
                self.spawn(bill_preload.follow_business(self.cfg, self.feed, self.http, info["business"]))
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
            event = {"type": "speaker", "id": who.key, "name": who.name, "kind": "member", "party": label,
                     "party_colour": {"for": "#2160a8", "against": "#c0531c"}.get(side, "#646d76"),
                     "role": f"Arguing {label}" if side in ("for", "against") else "Moderator",
                     "constituency": None, "source": "voice"}
            self.publish(event)
            self._remember_profile(who.key, event)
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
        self._remember_profile(who.key, base)
        if profile and who.kind != "chair" and self.cfg.vote_keywords:
            try:
                votes = await self.members.recent_votes(profile["member_id"], self.cfg.vote_keywords,
                                                        self.cfg.vote_window_days)
                self.publish({"type": "speaker", "id": who.key, "recent_votes": votes})
                self._remember_profile(who.key, {"recent_votes": votes})
            except httpx.HTTPError:
                pass

    def _remember_profile(self, key: str, fields: dict):
        self.speaker_profiles[key] = {**self.speaker_profiles.get(key, {}), **fields}

    def _known_name_keys(self) -> set[str]:
        """Everyone already known in this sitting: an unidentified voice may not take one of their names."""
        names = [*self.voices, self.cfg.chair, "Mr Speaker"]
        for p in self.cfg.participants:
            names += [p.get("name"), p.get("display_name")]
        keys = {name_key(n) for n in names if n}
        for key, profile in self.speaker_profiles.items():
            if not is_unknown_speaker_key(key):
                keys |= {key, name_key(profile.get("name"))}
        return keys - {""}

    def suggest_turn_identity(self, turn: dict, suggestion: dict) -> dict | None:
        """Keep evidence on the turn that produced it, including after a server restart."""
        state = self.event_hub.sessions.get(self.cfg.id)
        current = state.turns.get(turn["id"]) if state else None
        if not current or current.get("identity_review_id") or not is_unknown_speaker_key(current.get("speaker_key")):
            return None
        if any(current.get(k) != turn.get(k) for k in ("speaker_key", "text", "t_start", "t_end")):
            return None
        suggestions = current.get("identity_suggestions", [])
        if suggestion not in suggestions:
            if len(suggestions) >= 12:
                return None
            self.publish({**current, "identity_suggestions": [*suggestions, suggestion]})
            updated = state.turns[turn["id"]]
            if suggestion not in updated.get("identity_suggestions", []):
                return None
            self.turns = [updated if t["id"] == turn["id"] else t for t in self.turns]
        return suggestion

    def _maybe_publish_self_intro(self, speaker_key: str | None, reading: TurnReading, turn: dict,
                                  previous: list[dict]) -> dict | None:
        """Save a verified introduction as a turn hint on an open recording or a profile on another source."""
        def drop():
            reading.introduced_name = reading.introduced_org = reading.introduced_quote = None

        if not ((isinstance(speaker_key, str) and speaker_key.startswith("cluster:"))
                or (self.cfg.review_recorded_speakers and is_unknown_speaker_key(speaker_key))):
            drop()
            return None
        name, org = verify_self_introduction(reading, turn, previous)
        if not name:
            drop()
            return None
        if self.cfg.review_recorded_speakers:
            hint = {"source": "self_intro", "name": name, "quote": reading.introduced_quote}
            drop()
            return self.suggest_turn_identity(turn, hint)
        existing = self.speaker_profiles.get(speaker_key) or {}
        if existing.get("name") or existing.get("source") in ("annunciator", "voice", "voice_paired", "broadcast_cue", "script"):
            return None
        if name_key(name) in self._known_name_keys():
            drop()
            return None
        event = {"type": "speaker", "id": speaker_key, "name": name, "kind": "member", "source": "self_intro",
                 **({"party": org} if org else {})}
        self.publish(event)
        self._remember_profile(speaker_key, event)
        self.profiled.add(speaker_key)
        reading.introduced_name, reading.introduced_org = name, org
        return event

    def _maybe_publish_chyron(self, speaker_key: str | None, chyron: dict | None, *,
                              turn: dict | None = None, at: float | None = None) -> dict | None:
        """Attach a confident lower third to its recorded turn or name a cluster on other sources."""
        from . import camera
        if not ((isinstance(speaker_key, str) and speaker_key.startswith("cluster:"))
                or (self.cfg.review_recorded_speakers and is_unknown_speaker_key(speaker_key))):
            return None
        cleaned = camera.clean_chyron(chyron)
        if not cleaned or cleaned["confidence"] < camera.CHYRON_MIN_CONFIDENCE:
            return None
        name, role, org = cleaned["name"], cleaned["role"], cleaned["org"]
        if self.cfg.review_recorded_speakers:
            if turn is None or at is None or not turn["t_start"] <= at < turn["t_end"]:
                return None
            return self.suggest_turn_identity(turn, {"source": "chyron", "name": name, "at": at,
                                                     "role": role, "org": org})
        existing = self.speaker_profiles.get(speaker_key) or {}
        if existing.get("name") or existing.get("source") in ("annunciator", "voice", "voice_paired", "broadcast_cue",
                                                                "script", "self_intro"):
            return None
        if name_key(name) in self._known_name_keys():
            return None
        event = {"type": "speaker", "id": speaker_key, "name": name, "kind": "member", "source": "chyron",
                 **({"role": role} if role else {}), **({"party": org} if org else {})}
        self.publish(event)
        self._remember_profile(speaker_key, event)
        self.profiled.add(speaker_key)
        return event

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
        for speaker in fold([e for e in self.event_hub.events if e.get("session") == self.cfg.id])["speakers"].values():
            mid = speaker.get("member_id")
            if mid and speaker.get("kind") != "chair":
                votes[speaker["id"]] = "aye" if mid in ayes else "no" if mid in noes else "absent"
        verdict = "approved" if d.get("AyeCount", 0) > d.get("NoCount", 0) else "rejected"
        self.reader.events.append(f"{entry.utc[11:16]} {d.get('Title')}: Ayes {d.get('AyeCount')}, Noes {d.get('NoCount')}, {verdict}.")
        self.reader.summary = f"The House {verdict} {d.get('Title')} by {d.get('AyeCount')} to {d.get('NoCount')}."
        self.publish({"type": "division", "id": f"div_{number}", "status": "result", "t": entry.t,
                      "utc": entry.utc, "title": d.get("Title"), "ayes": d.get("AyeCount"),
                      "noes": d.get("NoCount"), "number": d.get("Number"), "votes": votes, "verdict": verdict,
                      "is_main": "main motion" in (d.get("Title") or "").lower(),
                      "source": f"https://votes.parliament.uk/Votes/Commons/Division/{d['DivisionId']}"})

    # -- turns ---------------------------------------------------------------------
    async def on_open(self, turn: Turn):
        self.spawn(self.ensure_profile(turn.who))
        if not self.cfg.uk_commons and not self.feed:
            self.publish({"type": "floor", "kind": turn.who.kind, "name": turn.who.name,
                          "role": turn.who.role, "party": turn.who.party, "t": turn.t_start, "source": turn.who.source})

    async def on_close(self, event: dict, turn: Turn):
        self.turns.append(event)
        self.coverage = merge_spans([*self.coverage, *turn_spans([event])])
        self.stats["turns"] = len(self.turns)
        self.publish(event)
        if _can_translate_live():     # side-by-side transcript viewers get each turn as it closes
            for lang in translator.active_turn_target_langs(self.cfg.id, self.cfg.source_language):
                with contextlib.suppress(RuntimeError):
                    translator.schedule(event, lang)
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
            self.fail_phase("claims", error, turn["id"])
            self.publish({"type": "insight", "id": turn["id"], "turn_id": turn["id"], "analysis": "failed"})
            return
        claims = []
        for ev in events:
            data = ev.model_dump()
            if data["type"] == "claim":
                data = {**data, "speaker_key": turn["speaker_key"], "side": turn["side"]}
                if uses_uk_tax_preset(self.cfg):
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
            await self.write_points(turn, claims)
            for topic in {c["topic_id"] for c in claims}:
                self.topic_claims[topic] = self.topic_claims.get(topic, 0) + sum(c["topic_id"] == topic for c in claims)
                self.spawn(self.brief(topic))

    async def write_points(self, turn: dict, claims: list[dict]):
        try:
            points = await self.reader.points(turn, claims)
            self.publish({"type": "points", "id": turn["id"], "turn_id": turn["id"], "points": points})
        except Exception as error:
            self.fail_phase("points", error, turn["id"])
            log.warning("points failed for %s: %s", turn["id"], error)

    async def precheck(self, claim: dict, verdict: dict):
        base = {"type": "check", "id": "k_" + claim["id"][2:], "claim_id": claim["id"],
                "claim_fp": full_claim_fingerprint(claim)[:16], "t_audio": claim["t_audio"]}
        await asyncio.sleep(0.3)
        summary = check_message("checking", normalize_lang(self.cfg.source_language))
        self.publish({**base, "status": "checking", "summary": summary, "sources": [], "final": False})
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
            st = fold([e for e in self.event_hub.events if e.get("session") == self.cfg.id])
            claims = sorted((c for c in st["claims"].values() if c["topic_id"] == topic_id), key=lambda c: c["t_audio"])
            if len(claims) < 2:
                return
            # fold shares claim objects with the hub. Only the reader needs this projection.
            material = [
                {**c, "point": st["points"].get(c["turn_id"], {}).get(c["id"], {}).get("point")}
                for c in claims
            ]
            card = await self.reader.brief(claims[-1]["topic"], material)
            self.topic_last[topic_id] = time.monotonic()
            self.publish({"type": "topic", "id": topic_id, "label": claims[-1]["topic"], "claims": len(claims),
                          "t": claims[-1]["t_audio"], **card.model_dump()})
        except Exception as error:
            log.warning("topic card failed for %s: %s", topic_id, error)
        finally:
            self.topic_running.discard(topic_id)

    async def read(self, turn: dict, *, retry=False):
        if turn["side"] == "chair" and token_count(turn["text"]) < 25:
            return
        async with self.reader_lock:     # in order, so the rolling summary stays coherent
            started = time.perf_counter()
            # only what was said before this turn: a later turn may have closed while this one waited for the lock
            idx = next((i for i, t in enumerate(self.turns) if t["id"] == turn["id"]), None)
            prior = self.turns[:idx] if idx is not None else [t for t in self.turns if t["id"] != turn["id"]]
            reader = self.reader
            if retry:
                # A retry must neither see future speeches nor rewind the live reader's summary.
                reader = Reader(self.cfg.briefing, self.cfg.question, self.cfg.stance_labels, lang=self.cfg.source_language)
                insights = self.event_hub.sessions[self.cfg.id].insights
                for earlier in prior:
                    insight = insights.get(earlier["id"], {})
                    if insight.get("now"):
                        reader.summary = insight["now"]
                    if insight.get("position") and not is_unknown_speaker_key(earlier.get("speaker_key")):
                        reader.positions[earlier["speaker"]] = insight["position"]
            previous = prior[-4:]
            speaker_key = turn.get("speaker_key")
            unknown = is_unknown_speaker_key(speaker_key)
            # unidentified voices are not one person: never borrow their history
            own = [] if unknown else [t for t in prior if t["speaker_key"] == speaker_key]
            existing = self.speaker_profiles.get(speaker_key or "")
            already_named = bool(existing and existing.get("name")) and not self.cfg.review_recorded_speakers
            try:
                if unknown and already_named:
                    # a voice that introduced itself earlier: its name in the headline, its key left as it is
                    named = {**turn, "speaker": existing["name"], "party": existing.get("party") or turn.get("party")}
                    reading = await reader.read(named, previous, own, extract_intro=False)
                else:
                    reading = await reader.read(turn, previous, own, extract_intro=unknown)
            except Exception as error:
                self.fail_phase("reading", error, turn["id"])
                log.warning("reading failed for %s: %s", turn["id"], error)
                return
            if unknown and not already_named:
                self._maybe_publish_self_intro(speaker_key, reading, turn, previous)
            elif unknown:
                reading.introduced_name = reading.introduced_org = reading.introduced_quote = None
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
                           voice_policy=self.cfg.effective_voice_policy,
                           participant_roles={p["name"]: p["role"] for p in self.cfg.participants if p.get("role")},
                           unknown_label="Unidentified member" if self.cfg.uk_commons else "Unidentified speaker",
                           voice_numbers=self.voice_numbers)
        builder.script = list(self.cfg.script)
        return builder

    # -- one audio stream ------------------------------------------------------------
    async def stream(self, ws: WebSocket, offset: float):
        client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        position = offset
        last_sound = offset
        builder = await self.resume_builder(offset)
        end_reason = "stream stopped"
        await self.reveal(position)
        log.info("%s: stream offset=%.1f voices=%s", self.cfg.id, offset, sorted(self.voices))
        async with await client.audio.realtime.connect(
                model="voxtral-mini-transcribe-realtime-3", diarize=True, language=self.cfg.source_language,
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
                    if samples and sum(v * v for v in samples[::8]) * 8 > len(samples) * 180 ** 2:
                        last_sound = position
                    await upstream.send_audio(data)

            async def words():
                async for ev in upstream:
                    kind = getattr(ev, "type", "")
                    if kind == "transcription.done":
                        self.record_audio([[offset, position]])
                        break
                    if "error" in kind:
                        raise RuntimeError(f"Voxtral: {ev}")
                    if kind != "transcription.segment" or not ev.text:
                        continue
                    seg_text = to_simplified(ev.text) if self.cfg.audio_language.startswith("zh") else ev.text
                    t = max(offset, position - ASR_DELAY)
                    voice = ev.speaker_id if isinstance(ev.speaker_id, str) else None
                    if voice != getattr(builder, "_last_label", None):      # who Voxtral thinks is talking
                        log.info("%s voice label %r at %.1f s: %r", self.cfg.id, voice, t, seg_text[:40])
                        builder._last_label = voice
                    builder.add(voice, seg_text, t)
                    self.stats["asr_lag"] = round(position - t, 1)
                    guess = builder.guess(voice, t)
                    active = builder.active
                    self.publish({"type": "caption", "t": round(t, 1), "text": seg_text,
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
                if end_reason == "stream stopped":
                    self.park(builder, position)     # a pause: the turn continues if playback resumes here
                else:
                    await builder.flush(position, end_reason)
                self.stats["listening"] = False
                self.status()


# ------------------------------------------------------------------------------------ app
hub = Hub(HUB_LOG)
revisions = RevisionTracker()
revisions.seed_from_events(hub.events)
translator = TranslatorService(publish_fn=lambda ev: hub.publish([ev]))
bus = Bus()
runtimes: dict[str, Runtime] = {}
http_client: httpx.AsyncClient | None = None
media_store = MediaStore()          # reads sessions.VIDEO_DIR / IMPORTED at call time
archive = ArchiveIndex(ROOT / f"_local/live/archive-{PORT}.db")
jobs = JobManager()
background: set[asyncio.Task] = set()


def _parse_context_bias(raw: str | list | tuple | None) -> tuple[str, ...]:
    """Context-bias terms from a JSON list, a comma/newline separated string or a list: trimmed, distinct, 40 at most."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        text = raw.strip()
        items: list = []
        if text.startswith("["):
            try:
                loaded = json.loads(text)
            except ValueError:
                loaded = None
            if isinstance(loaded, list):
                items = loaded
            else:
                items = re.split(r"[,\n]", text.strip("[]"))
        else:
            items = re.split(r"[,\n]", text)
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return ()
    out: list[str] = []
    for item in items:
        if not isinstance(item, (str, int, float)) or isinstance(item, bool):
            continue
        term = str(item).strip()
        if term and term not in out:
            out.append(term)
    return tuple(out[:40])


async def _media_meta(cfg: SessionConfig) -> tuple[float | None, str | None]:
    """Best effort: the recording's length and a poster frame, saved to the archive. Never raises."""
    duration_s = thumb = None
    if cfg.video and not cfg.mic and not cfg.tab_audio:
        try:
            duration_s = await media_store.probe_duration(cfg.video_path)
        except Exception as error:
            log.debug("duration probe failed for %s: %s", cfg.id, error)
        try:
            async with jobs.conversions:
                thumb = await media_store.extract_thumbnail(cfg.video_path, cfg.id)
        except Exception as error:
            log.debug("thumbnail failed for %s: %s", cfg.id, error)
    try:
        archive.set_media_meta(cfg.id, duration_s=duration_s, thumbnail=thumb, workspace_id=cfg.workspace_id)
    except Exception as error:
        log.debug("archive media meta failed for %s: %s", cfg.id, error)
    return duration_s, thumb


async def _reanalyse(cfg: SessionConfig, **options) -> dict:
    """Run privately until the replacement can be published without an intervening await."""
    draft = Reanalysis(hub.sessions[cfg.id])
    if draft.base.evidence_cutoff:
        draft.hub.publish([_cutoff_event(cfg)])
    rt = Runtime(cfg, http_client, draft=draft)
    try:
        await rt.start()
        result = await run_batch_analysis(rt, **options)
        if all_sessions().get(cfg.id) != cfg:
            raise RuntimeError("Session settings changed. The previous analysis was kept.")
        draft.commit(hub, result, options["auto_briefing"], FACES_DIR)
    except BaseException:
        rt.retired = True
        tasks = list(rt.jobs)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    _stop_runtime(cfg.id)
    translator.clear_session(cfg.id)
    revisions.clear_session(cfg.id)
    revisions.seed_from_events(draft.hub.events, session=cfg.id)
    rt.draft = None
    runtimes[cfg.id] = rt
    rt.status()
    return result


def _references_ready(cfg: SessionConfig, ids: list[str] | None) -> bool:
    if not isinstance(ids, list) or len(ids) != cfg.pending_references:
        return False
    active = {doc["id"] for doc in grounding.list_documents(cfg.id)}
    return all(isinstance(doc_id, str) and doc_id in active for doc_id in ids) and len(set(ids)) == len(ids)


def _submit_batch_job(cfg: SessionConfig, *, portraits: bool = True, auto_briefing: bool = True,
                      replace: bool = False, retry_failed: bool = False, reference_ids: list[str] | None = None,
                      continue_without_references: bool = False) -> dict:
    """Analyse a whole local recording now (batch.run_batch_analysis), as a background job."""
    session_id = cfg.id

    async def work(update):
        update(stage="preparing", message="Preparing the analysis")
        job_cfg = cfg
        if cfg.pending_references:
            # Queued work can outlive an attachment. Cancellation in the queue must leave the hold in place.
            if not continue_without_references and not _references_ready(cfg, reference_ids):
                raise RuntimeError("A reference is no longer available. Review the saved documents before starting.")
            job_cfg = _sessions.update_config(
                session_id, lambda current: dataclasses.replace(current, pending_references=0)
            )
            if job_cfg is None:
                raise RuntimeError("The sitting no longer exists.")
            if rt := runtimes.get(session_id):
                rt.cfg = job_cfg

        def on_progress(stage: str, progress: float, message: str) -> None:
            if not replace or stage != "done":
                update(stage=stage, progress=progress, message=message)

        options = dict(on_progress=on_progress, portraits=portraits, auto_briefing=auto_briefing)
        if retry_failed:
            result = await retry_failed_phases(await runtime(session_id, recheck=False), on_progress)
        elif replace:
            result = await _reanalyse(job_cfg, **options)
        else:
            result = await run_batch_analysis(await runtime(session_id), **options)
        with contextlib.suppress(Exception):
            archive.sync_from_hub(hub, all_sessions())
        message = (f"Retried {result['retried']} steps" if retry_failed
                   else f"Analysed {result.get('turns', 0)} turns")
        partial = False
        if snapshot := hub.sessions.get(session_id):
            duration = (archive.get_media_meta(session_id) or {}).get("duration_s")
            progress = recording_progress(snapshot, duration)
            pending = progress["checks_pending"]
            failed = progress["failed_phases"]
            partial = bool(pending or failed or (duration and progress["status"] == "partial"))
            if pending:
                message += f" · Pending checks · {pending}"
            if failed:
                message += f" · Failed steps · {sum(failed.values())}"
            result = {**result, "pending_checks": pending, "failed_phases": failed,
                      "retryable_phases": progress["retryable_phases"]}
        update(state="partial" if partial else "ready", stage="partial" if partial else "ready",
               progress=1.0, message=message, result=result)

    return jobs.submit("batch_analyse", title=f"Analyse: {cfg.title}", session=session_id, coro_factory=work)


async def _on_imported_session(cfg: SessionConfig, mode: str, job: dict) -> None:
    """An imported recording was saved: note its length and poster frame, and start a batch run if asked."""
    await _media_meta(cfg)
    if mode == "batch":
        batch_job = _submit_batch_job(cfg)
        job["batch_job_id"] = batch_job["id"]


importer = catalog.Importer(job_manager=jobs, on_session_ready=_on_imported_session)


async def _backfill_media_meta() -> None:
    """Probe durations and extract poster frames once on startup for available sittings missing them."""
    for cfg in list(all_sessions().values()):
        if cfg.mic or cfg.tab_audio or not cfg.video:
            continue
        try:
            if not cfg.video_path.is_file():
                continue
        except OSError:
            continue
        meta = archive.get_media_meta(cfg.id) or {}
        existing_duration = meta.get("duration_s")
        existing_thumb = meta.get("thumbnail") or media_store.resolve_thumb_url(cfg.id)
        if existing_duration and existing_thumb:
            continue
        duration_s = None
        thumb = None
        if not existing_duration:
            with contextlib.suppress(Exception):
                duration_s = await media_store.probe_duration(cfg.video_path)
        if not existing_thumb:
            async with jobs.conversions:
                with contextlib.suppress(Exception):
                    thumb = await media_store.extract_thumbnail(
                        cfg.video_path, cfg.id, seek_s=max(2.0, float(cfg.start_at or 0.0)),
                    )
        if duration_s is not None or thumb is not None:
            with contextlib.suppress(Exception):
                archive.set_media_meta(
                    cfg.id, duration_s=duration_s, thumbnail=thumb, workspace_id=cfg.workspace_id,
                )


@asynccontextmanager
async def lifespan(app):
    global http_client
    http_client = httpx.AsyncClient(headers=UA, follow_redirects=True)
    if os.getenv("DESPATCH_BACKFILL_MEDIA", "1") == "1":
        backfill_task = asyncio.create_task(_backfill_media_meta())
        background.add(backfill_task)
        backfill_task.add_done_callback(background.discard)
    if os.getenv("DESPATCH_FACTCHECK", "1") == "1":
        async def factcheck():
            await asyncio.sleep(1.0)        # let uvicorn start serving /hub first
            from despatch.factcheck import worker
            await worker.main()
        background.add(asyncio.create_task(factcheck()))
    if _can_translate_live():
        async def run_translator():
            await asyncio.sleep(1.0)        # let uvicorn start serving /hub first
            await translator.run()
        background.add(asyncio.create_task(run_translator()))
    try:
        yield
    finally:
        await jobs.shutdown()
        for task in list(background) + [t for rt in runtimes.values() for t in rt.jobs]:
            task.cancel()
        await http_client.aclose()


api = FastAPI(title="Arco live", lifespan=lifespan)
api.mount("/hub", create_app(hub))
INDIVIDUAL = os.getenv("DESPATCH_INDIVIDUAL_ACCESS", "0")
if INDIVIDUAL not in {"0", "1"}:
    raise RuntimeError("DESPATCH_INDIVIDUAL_ACCESS must be 0 or 1")
if INDIVIDUAL == "1":
    accounts = Accounts(ROOT / "_local", os.getenv("ARCO_CLIENT", ""))
    api.add_middleware(AccessGate, accounts=accounts)
elif os.getenv("DESPATCH_ACCESS_KEY"):
    api.add_middleware(AccessGate, key=os.environ["DESPATCH_ACCESS_KEY"])


async def runtime(session: str, *, recheck=True) -> Runtime:
    if session not in runtimes:
        rt = Runtime(all_sessions()[session], http_client)
        runtimes[session] = rt
        await rt.start(recheck=recheck)
    return runtimes[session]


def known(session: str) -> bool:
    return session in all_sessions()


def _can_translate_live() -> bool:
    return os.getenv("DESPATCH_TRANSLATE", "1") == "1" and (
        translator._mistral is not None or bool(os.getenv("MISTRAL_API_KEY"))
    )


def _schedule_missing_translations(session: str, st: dict, points_meta: dict[str, dict], target_lang: str, source_lang: str) -> None:
    if target_lang == source_lang or not _can_translate_live():
        return
    tx_tree = st.get("translations") or {}
    items: list[tuple[str, str, dict]] = []
    for cid, c in st["claims"].items():
        items.append(("claim", cid, c))
    for kid, k in st["checks"].items():
        items.append(("check", kid, k))
    for tid, t in st["topics"].items():
        items.append(("topic", tid, t))
    for iid, i in st["insights"].items():
        items.append(("insight", iid, i))
    for tid, meta in points_meta.items():
        items.append(("points", tid, meta))
    if st["briefing"] is not None:
        bid = content_id(st["briefing"]) or "briefing"
        items.append(("briefing", bid, st["briefing"]))
    for kind, eid, item in items:
        tx = tx_tree.get(kind, {}).get(eid, {}).get(target_lang)
        if not translation_matches(item, tx, target_lang):
            with contextlib.suppress(RuntimeError):
                translator.schedule(item, target_lang)


def _summary(cfg: SessionConfig) -> dict | None:
    """The library card numbers of a sitting (status, coverage, verdicts, thumbnail), or None if unreadable."""
    try:
        active = jobs.active_for_session(cfg.id)
        rt = runtimes.get(cfg.id)
        is_listening = bool(rt and rt.stats.get("listening"))
        return archive.summary_for(cfg, hub, active_job_id=active["id"] if active else None,
                                   is_listening=is_listening, media_store=media_store)
    except Exception as error:
        log.warning("archive summary failed for %s: %s", cfg.id, error)
        return None


@api.get("/live/sessions")
async def list_sessions(request: Request = None):
    sessions = all_sessions()
    try:
        archive.sync_from_hub(hub, sessions)
    except Exception as error:
        log.warning("archive sync failed: %s", error)
    return {"default": DEFAULT, "access": request.scope.get("arco_user") if request else None,
            "sessions": [{**s.public(), "summary": _summary(s)} for s in sessions.values()]}


@api.get("/live/sessions/{session_id}/highlights")
async def session_highlights(session_id: str):
    from .highlights import video_highlights

    cfg = all_sessions().get(session_id)
    if not cfg:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    return {"moments": video_highlights(hub.sessions.get(session_id)) if cfg.video and not (cfg.mic or cfg.tab_audio) else []}


def _briefing_view(st: dict, cfg: SessionConfig, *, historical: bool = False) -> dict | None:
    event = st["briefing"]
    if not event:
        return None
    if event.get("quotes"):
        event = anchored_briefing(event, attributed_turns(st, cfg), cfg.source_language)
    if historical:
        return {**event, "historical": True, "pending_checks": briefing_freshness.pending_checks(st)}
    return {**event, "historical": False, **briefing_freshness.status(st, cfg)}


def _dashboard_claim(claim: dict, turn: dict | None, language: str) -> dict:
    # Hash the original event, before adding language or display metadata.
    return {**claim, "evidence_fp": full_claim_fingerprint(claim)[:16],
            "quote_verified": bool(claim_quote(claim, turn, language))}


@api.get("/live/state")
async def state(session: str = DEFAULT, lang: str | None = None, request: Request = None):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    seq = hub.seq
    st, points_meta, _ = _fold_with_meta([e for e in hub.events if e.get("session") == session])
    rt = runtimes.get(session)
    if st["briefing"]:
        st["briefing"] = _briefing_view(st, all_sessions()[session])
    if not lang:
        return {"session": session, "turns": sorted(st["turns"].values(), key=lambda t: t["t_start"]),
                "claims": list(st["claims"].values()), "checks": [_dashboard_check(k) for k in st["checks"].values()],
                "speakers": list(st["speakers"].values()), "insights": list(st["insights"].values()),
                "points": st["points"], "topics": list(st["topics"].values()),
                "divisions": list(st["divisions"].values()), "floor": st["floor"], "graph": as_sorted(st["graph"]),
                "briefing": st["briefing"],
                "coverage": rt.coverage if rt else coverage_of(list(st["turns"].values()), hub.sessions.get(session)),
                "status": rt.stats if rt else None}

    target_lang = normalize_lang(lang)
    source_lang = normalize_lang(all_sessions()[session].source_language)
    tx_tree = st["translations"]

    claims = [
        apply_translation_companion(_dashboard_claim(c, st["turns"].get(c.get("turn_id")), source_lang),
                                    tx_tree.get("claim", {}).get(cid, {}).get(target_lang),
                                    lang=target_lang, source_lang=source_lang)
        for cid, c in st["claims"].items()
    ]
    checks = [
        apply_translation_companion(_dashboard_check(k), tx_tree.get("check", {}).get(kid, {}).get(target_lang),
                                    lang=target_lang, source_lang=source_lang)
        for kid, k in st["checks"].items()
    ]
    topics = [
        apply_translation_companion(t, tx_tree.get("topic", {}).get(tid, {}).get(target_lang), lang=target_lang, source_lang=source_lang)
        for tid, t in st["topics"].items()
    ]
    insights = [
        apply_translation_companion(i, tx_tree.get("insight", {}).get(iid, {}).get(target_lang), lang=target_lang, source_lang=source_lang)
        for iid, i in st["insights"].items()
    ]
    points_out: dict[str, dict] = {}
    for tid, pts_map in st["points"].items():
        meta = points_meta.get(tid)
        tx = tx_tree.get("points", {}).get(tid, {}).get(target_lang)
        matched = translation_matches(meta, tx, target_lang)
        failed = matched and tx.get("status") == "failed"
        tx_pts = (tx.get("fields") or {}).get("points", {}) if matched else {}
        item_src = normalize_lang((meta or {}).get("source_lang") or source_lang)
        meta_fields = {}
        if meta:
            if meta.get("revision") is not None:
                meta_fields["revision"] = meta["revision"]
            if meta.get("source_hash"):
                meta_fields["source_hash"] = meta["source_hash"]
            if meta.get("source_lang"):
                meta_fields["source_lang"] = meta["source_lang"]
        out_map = {}
        for cid, entry in pts_map.items():
            if not isinstance(entry, dict):
                out_map[cid] = entry
                continue
            if tx and cid in tx_pts:
                out_map[cid] = {
                    **entry,
                    **meta_fields,
                    "translation": {
                        "lang": tx["lang"],
                        "revision": tx["revision"],
                        "source_hash": tx["source_hash"],
                        "model": tx.get("model"),
                        "fields": tx_pts[cid] if isinstance(tx_pts[cid], dict) else {"point": tx_pts[cid]},
                    },
                    "translation_pending": False,
                    "translation_failed": False,
                }
            else:
                out_map[cid] = {
                    **entry,
                    **meta_fields,
                    "translation": None,
                    "translation_pending": not failed and target_lang != item_src and bool(entry.get("point")),
                    "translation_failed": failed,
                }
        points_out[tid] = out_map

    briefing_out = None
    if st["briefing"] is not None:
        bid = content_id(st["briefing"]) or "briefing"
        briefing_out = apply_translation_companion(
            st["briefing"],
            tx_tree.get("briefing", {}).get(bid, {}).get(target_lang),
            lang=target_lang,
            source_lang=source_lang,
        )

    # Readers may use cached translations without commissioning new ones.
    if not read_only(request):
        _schedule_missing_translations(session, st, points_meta, target_lang, source_lang)

    return {"session": session, "lang": target_lang, "seq": seq,
            "turns": sorted(st["turns"].values(), key=lambda t: t["t_start"]),
            "claims": claims, "checks": checks,
            "speakers": list(st["speakers"].values()), "insights": insights,
            "points": points_out, "topics": topics,
            "divisions": [_display_fields(d) for d in st["divisions"].values()],
            "floor": [_display_fields(f) for f in st["floor"]], "graph": as_sorted(st["graph"]),
            "briefing": briefing_out,
            "coverage": rt.coverage if rt else coverage_of(list(st["turns"].values()), hub.sessions.get(session)),
            "status": rt.stats if rt else None}


def _dashboard_check(check: dict) -> dict:
    return {**check, "check_failed": True} if check_stage(check) == "failed" else check


def _display_fields(event: dict) -> dict:
    """Give older snapshots the presentation fields now supplied by the Parliament feed."""
    if event["type"] == "floor" and event.get("kind") in ("item", "business") and "display_label" not in event:
        return {**event, "display_label": (event.get("label") or "").removeprefix("Debate - ")}
    if event["type"] == "division" and event.get("status") == "result" and "is_main" not in event:
        return {**event, "is_main": "main motion" in (event.get("title") or "").lower()}
    return event


@api.get("/live/stream")
async def stream(session: str = DEFAULT, lang: str | None = None, since: int | None = None, request: Request = None,
                 turn_lang: str | None = None):
    """Everything a dashboard needs, live: hub events of this sitting plus captions and status.

    `turn_lang` (side-by-side transcript) translates each turn into that language as it closes
    and forwards those turn translations; without it nothing about turns changes.
    """
    target_lang = normalize_lang(lang) if lang else None
    cfg = all_sessions().get(session)
    source_lang = normalize_lang(cfg.source_language if cfg else "en")
    turn_target = normalize_lang(turn_lang) if turn_lang else None
    if turn_target not in LANG_NAMES or turn_target == source_lang:
        turn_target = None

    # A language change reads a new snapshot before opening the stream. Resume at its
    # cursor so events written during the request still reach the dashboard.
    last_event_id = request.headers.get("last-event-id") if request is not None else None
    if last_event_id:
        try:
            since = int(last_event_id)
        except ValueError:
            return JSONResponse({"error": "Invalid Last-Event-ID"}, status_code=400)
    queue: asyncio.Queue = asyncio.Queue()
    sub = hub.subscribe(None, session)
    backlog, _ = hub.resume(since, sub)
    for seq, event in backlog:
        queue.put_nowait((seq, event))
    entry = (session, queue)
    bus.subs.add(entry)

    translate = not read_only(request)
    if translate and turn_target:
        translator.turn_viewer_joined(session, turn_target)
    if translate and target_lang:
        count = translator.viewer_joined(session, target_lang)
        if count == 1 and target_lang != source_lang and translator._client is None:
            st, points_meta, _ = _fold_with_meta([e for e in hub.events if e.get("session") == session])
            _schedule_missing_translations(session, st, points_meta, target_lang, source_lang)

    async def pump():
        while True:
            queue.put_nowait(await sub.queue.get())

    pumping = asyncio.create_task(pump())

    def _decorate_for_lang(event: dict) -> dict | None:
        etype = event.get("type")
        if target_lang and etype == "claim":
            hs = hub.sessions.get(session)
            event = _dashboard_claim(event, hs.turns.get(event.get("turn_id")) if hs else None, source_lang)
        elif etype == "briefing":
            st = fold([e for e in hub.events if e.get("session") == session])
            if event != st["briefing"] or not (current_cfg := all_sessions().get(session)):
                return None
            event = _briefing_view(st, current_cfg)
        elif etype == "check":
            # Raw history includes superseded results. Only stream the accepted version to readers.
            hs = hub.sessions.get(session)
            cid = event["claim_id"]
            if not hs or hs.checks.get(cid) != event:
                return None
            event = _dashboard_check(event)
            if target_lang and cid in hs.claims:
                event = {**event, "evidence_fp": full_claim_fingerprint(hs.claims[cid])[:16]}
        if turn_target and etype == "turn":
            view = stamped_turn(event, source_lang)
            hs = hub.sessions.get(session)
            tx = hs.translations.get("turn", {}).get(event.get("id"), {}).get(turn_target) if hs else None
            pending = (view["source_lang"] != turn_target and bool(str(event.get("text") or "").strip())
                       and not translation_matches(view, tx, turn_target))
            event = {**event, "translation_pending": pending}
        if not target_lang:
            return event
        if etype == "translation":
            if event.get("target_type") == "turn":
                return event if normalize_lang(event.get("lang")) == (turn_target or target_lang) else None
            return event if normalize_lang(event.get("lang")) == target_lang else None
        if etype in CONTENT_TYPES:
            hs = hub.sessions.get(session)
            eid = content_id(event)
            tx = hs.translations.get(etype, {}).get(eid, {}).get(target_lang) if hs and eid else None
            return apply_translation_companion(event, tx, lang=target_lang, source_lang=source_lang)
        return _display_fields(event)

    async def events():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    seq, event = await asyncio.wait_for(queue.get(), 15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                out = _decorate_for_lang(event)
                if out is not None:
                    cursor = f"id: {seq}\n" if seq is not None else ""
                    yield f"{cursor}data: {json.dumps(out, ensure_ascii=False)}\n\n"
        finally:
            pumping.cancel()
            hub.unsubscribe(sub)
            bus.subs.discard(entry)
            if translate and turn_target:
                translator.turn_viewer_left(session, turn_target)
            if translate and target_lang:
                translator.viewer_left(session, target_lang)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@api.post("/live/reset")
async def reset(session: str = DEFAULT):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    _reset_session_state(session)
    await runtime(session)
    return {"reset": session}


def _with_claim_fps(events: list[dict]) -> list[dict]:
    """Stamp legacy snapshot checks with `claim_fp` from their claim, so the fact-check worker recognises the
    restored final verdicts and does not overwrite them with "checking" when the claims replay."""
    state = ClaimState()
    out = []
    for ev in events:
        if ev.get("type") == "check" and not ev.get("claim_fp"):
            claim = state.claims.get(ev.get("claim_id"))
            if claim and state.accepts_check(ev):
                ev = {**ev, "claim_fp": full_claim_fingerprint(claim)[:16]}
        elif ev.get("type") in ("claim", "claim.retract", "session.reset", "evidence.cutoff"):
            state.apply_evidence(ev)
        out.append(ev)
    return out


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
    mine = _with_claim_fps(mine)
    _reset_session_state(session)
    hub.publish(mine)
    revisions.seed_from_events(mine, session=session)
    rt = await runtime(session)
    return {"restored": session, "events": len(mine), "coverage": rt.coverage}


@api.post("/live/prepare")
async def prepare(session: str = DEFAULT):
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = await runtime(session)
    if not rt.cfg.live and not rt.cfg.mic and not getattr(rt, "warming", None):
        rt.warming = asyncio.create_task(rt.warm(until=3600))
    bills = await asyncio.to_thread(bill_preload.status, rt.cfg)   # read from SQLite; never awaits the warm-up
    return {"session": session, "voices": sorted(rt.voices), "feed": len(rt.feed.entries) if rt.feed else 0,
            "bills": bills}


@api.get("/live/briefing/status")
async def briefing_status(session: str = DEFAULT):
    """Read freshness after a burst of live changes without starting a writer or translator."""
    cfg = all_sessions().get(session)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    st = fold(_current_events(session))
    if not st["briefing"]:
        return Response(status_code=204)
    return {"version_id": st["briefing"].get("version_id"), **briefing_freshness.status(st, cfg)}


@api.post("/live/briefing")
async def briefing(session: str = DEFAULT, lang: str | None = None, force: bool = False, existing_only: bool = False):
    """End-of-sitting briefing from everything analysed so far (about 10-20 s).

    Generation stays in the session's native language. When `?lang=` is provided, the
    translated variant is cached per language and per briefing revision. `existing_only`
    serves the last saved briefing even if more turns have arrived.
    """
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = await runtime(session)
    # Serialize writes per sitting. A second caller reads the first result after acquiring the lock.
    if existing_only:
        return await _serve_briefing(rt, lang, force=False, existing_only=True)
    async with rt.briefing_lock:
        return await _serve_briefing(rt, lang, force=force, existing_only=False)


async def _serve_briefing(rt, lang: str | None, *, force: bool, existing_only: bool):
    if rt.retired:
        return JSONResponse({"error": "Sitting changed while waiting for the briefing."}, status_code=409)
    session = rt.cfg.id
    st = fold(_current_events(session))
    existing = _briefing_view(st, rt.cfg)
    if existing_only and existing is None:
        return Response(status_code=204)
    if not existing_only and sum(t["side"] != "chair" for t in st["turns"].values()) < 2:
        return JSONResponse({"error": "Not enough has been said yet. Play more of the sitting first."}, status_code=400)

    target_lang = normalize_lang(lang) if lang else None
    source_lang = normalize_lang(rt.cfg.source_language)
    if existing_only or (existing and not force and not existing["stale"]):
        event = existing
    else:
        try:
            event = await build_briefing_event(rt, st)
        except Exception as error:
            log.warning("briefing failed: %s", error)
            return JSONResponse({"error": "The briefing could not be written. Try again."}, status_code=502)
        # A correction, cutoff or late check can land during the model call. Keep the previous version.
        st = fold(_current_events(session))
        if rt.retired or event["input_hash"] != briefing_freshness.input_hash(st, rt.cfg):
            return JSONResponse({"error": "Sitting changed while preparing the briefing."}, status_code=409)
        rt.publish(event)
        event = {**event, "stale": False, "previous_versions": st["briefing_versions"]}

    if not target_lang:
        return event

    if target_lang == source_lang:
        return apply_translation_companion(event, None, lang=target_lang, source_lang=source_lang)

    bid = content_id(event) or "briefing"
    cached_tx = st["translations"].get("briefing", {}).get(bid, {}).get(target_lang)
    if translation_matches(event, cached_tx, target_lang):
        return apply_translation_companion(event, cached_tx, lang=target_lang, source_lang=source_lang)

    tx = None
    if _can_translate_live():
        tx = await translator.translate_event(event, target_lang, publish=True)
        current = fold(_current_events(session))
        if rt.retired or not current["briefing"] or current["briefing"].get("version_id") != event.get("version_id"):
            return JSONResponse({"error": "Sitting changed while translating the briefing."}, status_code=409)
        event = _briefing_view(current, rt.cfg)
    return apply_translation_companion(event, tx, lang=target_lang, source_lang=source_lang)


# -- transcript: side-by-side translation and download ---------------------------------------
def _transcript_turns(session: str) -> tuple[SessionConfig, dict, list[dict]]:
    cfg = all_sessions()[session]
    st, _, _ = _fold_with_meta([e for e in hub.events if e.get("session") == session])
    turns = sorted(st["turns"].values(), key=lambda t: (t.get("t_start") or 0, t["id"]))
    return cfg, st, turns


def _turn_translation_status(st: dict, turns: list[dict], source_lang: str, lang: str) -> tuple[dict, list[str]]:
    """Exact cached translations into `lang` (turn_id -> translation event) and the turns still missing one."""
    by_turn = st["translations"].get("turn", {})
    cached: dict[str, dict] = {}
    missing: list[str] = []
    for t in turns:
        if not str(t.get("text") or "").strip() or turn_stamp(t, source_lang)[2] == lang:
            continue
        tx = by_turn.get(t["id"], {}).get(lang)
        if tx is not None:
            cached[t["id"]] = tx
        else:
            missing.append(t["id"])
    return cached, missing


def _target_lang(lang: str | None) -> str | None:
    code = normalize_lang(lang, "") if lang else ""
    return code if code in LANG_NAMES else None


async def _translate_transcript(session: str, turns: list[dict], cached: dict, missing: list[str],
                                lang: str) -> dict | JSONResponse:
    if not missing:
        return {"translations": cached, "translated": 0, "cached": len(cached),
                "failed": [tid for tid, tx in cached.items() if tx.get("status") == "failed"]}
    if not _can_translate_live():
        return JSONResponse({"error": "Translation service is not available."}, status_code=503)
    return await translator.translate_turns(session, turns, lang, existing_translations=cached)


@api.get("/live/transcript/translations")
async def transcript_translations(session: str = DEFAULT, lang: str | None = None):
    """Cached turn translations into `lang` (read-only, no model calls)."""
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    target = _target_lang(lang)
    if target is None:
        return JSONResponse({"error": f"Unsupported language: {lang}"}, status_code=400)
    cfg, st, turns = _transcript_turns(session)
    source_lang = normalize_lang(cfg.source_language)
    cached, missing = _turn_translation_status(st, turns, source_lang, target)
    return {"session": session, "source_lang": source_lang, "lang": target, "translations": cached, "missing": missing}


@api.post("/live/transcript/translate")
async def transcript_translate(request: Request, session: str = DEFAULT, lang: str | None = None):
    """Translate the transcript (or `{"turn_ids": [...]}`) into `lang`, reusing every cached turn."""
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    target = _target_lang(lang)
    if target is None:
        return JSONResponse({"error": f"Unsupported language: {lang}"}, status_code=400)
    cfg, st, turns = _transcript_turns(session)
    source_lang = normalize_lang(cfg.source_language)
    base = {"session": session, "source_lang": source_lang, "lang": target}
    if target == source_lang:
        return {**base, "translations": {}, "translated": 0, "cached": 0, "failed": []}
    try:
        body = await request.json()
    except ValueError:
        body = None
    wanted = body.get("turn_ids") if isinstance(body, dict) else None
    if isinstance(wanted, list):
        ids = {str(i) for i in wanted}
        turns = [t for t in turns if t["id"] in ids]
    cached, missing = _turn_translation_status(st, turns, source_lang, target)
    result = await _translate_transcript(session, turns, cached, missing, target)
    if isinstance(result, JSONResponse):
        return result
    return {**base, **result}


@api.get("/live/transcript/export")
async def transcript_export(session: str = DEFAULT, fmt: str = Query("txt", alias="format"), mode: str = "original",
                            lang: str | None = None, request: Request = None):
    """Download the transcript as .txt, .md or .srt: original (no model calls), translated or bilingual."""
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    if fmt not in EXPORT_FORMATS:
        return JSONResponse({"error": f"Unsupported format: {fmt}"}, status_code=400)
    if mode not in EXPORT_MODES:
        return JSONResponse({"error": f"Unsupported mode: {mode}"}, status_code=400)
    cfg, st, turns = _transcript_turns(session)
    source_lang = normalize_lang(cfg.source_language)
    target = _target_lang(lang) if lang else source_lang
    if target is None:
        return JSONResponse({"error": f"Unsupported language: {lang}"}, status_code=400)
    translations: dict = {}
    if mode != "original" and target != source_lang:
        cached, missing = _turn_translation_status(st, turns, source_lang, target)
        if missing and read_only(request):
            return JSONResponse({"error": "An editor must generate the missing translations first."}, status_code=403)
        result = await _translate_transcript(session, turns, cached, missing, target)
        if isinstance(result, JSONResponse):
            return result
        translations = result["translations"]
    body, media_type, filename = format_transcript(cfg, turns, st["speakers"], translations,
                                                   fmt=fmt, mode=mode, target_lang=target)
    return Response(content=body.encode("utf-8"), media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@api.post("/live/mic")
async def create_mic_debate(request: Request):
    """Set up our own debate: motion, two sides, participants with a short voice sample each."""
    from datetime import datetime, timezone
    body = await request.json()
    people = [p for p in body.get("participants", []) if p.get("name", "").strip()]
    if not people:
        return JSONResponse({"error": "Add at least one participant."}, status_code=400)
    source_language = (body.get("source_language") or body.get("language") or "en").strip().lower()
    if source_language not in LANGUAGE_COUNTRIES:
        return JSONResponse({"error": f"Unsupported language: {source_language}"}, status_code=400)
    country = (body.get("country") or LANGUAGE_COUNTRIES[source_language]).strip().lower()
    if country not in COUNTRY_TIMEZONES:
        return JSONResponse({"error": f"Unsupported country: {country}"}, status_code=400)
    tz = (body.get("timezone") or COUNTRY_TIMEZONES[country]).strip()
    output_languages = tuple(body["output_languages"]) if body.get("output_languages") else ()
    preset = (body.get("preset") or "").strip() or None
    if preset == "uk-tax" and not (country == "uk" and source_language == "en"):
        preset = None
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
        entry = {"name": name, "side": side}
        if p.get("display_name"):
            entry["display_name"] = str(p["display_name"]).strip()
        if p.get("surname"):
            entry["surname"] = str(p["surname"]).strip()
        participants.append(entry)
        if p.get("wav"):
            (folder / f"{name_key(name)}.wav").write_bytes(base64.b64decode(p["wav"]))
    who = "; ".join(f"{p['name']} argues {labels[0] if p['side'] == 'for' else labels[1] if p['side'] == 'against' else 'neither side (moderator)'}"
                    for p in participants)
    script = tuple(n.strip() for n in body.get("script") or [] if n.strip() in {p["name"] for p in participants})
    cfg = SessionConfig(
        script=script,
        id=sid, title=(body.get("title") or question or "Live debate").strip()[:80], house="Live debate",
        date=now.date().isoformat(), clip_start_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), video="",
        parliamentlive_event=None, chair="", government_parties=(labels[0],),
        source_language=source_language, output_languages=output_languages, country=country, timezone=tz,
        uk_commons=False, preset=preset,
        briefing=f"A live debate recorded on {now:%d %B %Y}. Motion: {question or 'not set'}. Participants: {who}. "
                 f"Facts should be checked against {fact_check_sources(country)} as of today.",
        question=question, stance_labels=labels, mic=True, participants=tuple(participants), imported=True)
    cfg.save()
    return {"session": sid, "voices": sum(1 for p in people if p.get("wav")),
            "source_language": source_language, "country": country, "timezone": tz}


def _stance_labels(stance_for, stance_against) -> tuple[str, str] | None:
    """("For", "Against") with either side renamed, or None when neither was given."""
    a = str(stance_for or "").strip()[:60]
    b = str(stance_against or "").strip()[:60]
    if not a and not b:
        return None
    return a or "For", b or "Against"


def _language_and_country(language: str | None, country: str | None) -> tuple[str, str] | JSONResponse:
    source_language = (language or "en").strip().lower()
    if source_language not in LANGUAGE_COUNTRIES:
        return JSONResponse({"error": f"Unsupported language: {source_language}"}, status_code=400)
    country = (country or LANGUAGE_COUNTRIES[source_language]).strip().lower()
    if country not in COUNTRY_TIMEZONES:
        return JSONResponse({"error": f"Unsupported country: {country}"}, status_code=400)
    return source_language, country


@api.post("/live/tab")
async def create_tab_session(request: Request):
    """A sitting fed live from a browser tab: the page captures the tab's audio (getDisplayMedia) and streams
    it to /live/audio like the microphone. Nobody is enrolled, so every voice stays open-set."""
    from datetime import datetime, timezone
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "Send a JSON object."}, status_code=400)
    picked = _language_and_country(body.get("source_language") or body.get("language"), body.get("country"))
    if isinstance(picked, JSONResponse):
        return picked
    source_language, country = picked
    layout = str(body.get("layout") or "single").strip().lower()
    if layout not in ("single", "split"):
        return JSONResponse({"error": f"Unsupported layout: {layout}"}, status_code=400)
    fmt = str(body.get("format") or ("briefing" if layout == "single" else "debate")).strip().lower()
    if not fmt or fmt not in FORMATS:
        return JSONResponse({"error": f"Unsupported format: {fmt}"}, status_code=400)
    labels = _stance_labels(body.get("stance_for"), body.get("stance_against"))
    custom_briefing = str(body.get("briefing") or "").strip()
    bias = _parse_context_bias(body.get("context_bias"))
    now = datetime.now(timezone.utc)
    sid = catalog.unique_session_id(f"{now:%Y-%m-%d}-tab-{now:%H%M%S}")
    title = (str(body.get("title") or "").strip() or "Live browser tab")[:80]
    question = str(body.get("question") or "").strip() or None
    extra = {}
    if labels:
        extra["stance_labels"] = labels
    if bias:
        extra["context_bias"] = bias
    if custom_briefing:
        extra["briefing"] = custom_briefing
    cfg = SessionConfig(
        id=sid, title=title, house="Browser tab", date=now.date().isoformat(),
        clip_start_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), video="", parliamentlive_event=None, chair="",
        government_parties=(), source_language=source_language, country=country, timezone=COUNTRY_TIMEZONES[country],
        uk_commons=False, mic=False, tab_audio=True, imported=True, voice_policy="open", format=fmt, layout=layout,
        question=question,
        **{"briefing": f"Live audio from a browser tab, recorded on {now:%d %B %Y}: {title}. Nothing is known about "
                       f"the speakers in advance: they are identified from what they say. Facts should be checked "
                       f"against {fact_check_sources(country)} as of today.", **extra})
    cfg.save()
    return {"session": cfg.id, "title": cfg.title, "source_language": source_language, "country": country,
            "timezone": cfg.timezone, "voice_policy": "open"}


# -- uploading a local audio or video file -----------------------------------------------------
NATIVE_MEDIA_EXTS = {".mp4", ".webm", ".mp3", ".wav", ".m4a", ".ogg", ".opus"}     # the browser plays these as they are
CONVERT_MEDIA_EXTS = {".mkv", ".mov", ".m4v", ".flac", ".aac"}                    # remuxed or re-encoded to .mp4
AUDIO_ONLY_EXTS = {".flac", ".aac"}
UPLOAD_CHUNK = 1024 * 1024
MULTIPART_SLACK = 1024 * 1024        # form fields and boundaries around the file in the request body


def max_upload_bytes() -> int:
    """DESPATCH_MAX_UPLOAD_MB (default 250), read on every call."""
    return catalog.max_upload_mb() * 1024 * 1024


async def _ffmpeg_to_mp4(source: Path, target: Path, audio_only: bool) -> bool:
    """Make `source` playable in the browser as .mp4: a stream copy when the codecs allow it, else a light re-encode."""
    base = [ffmpeg(), "-nostdin", "-loglevel", "error", "-y", "-i", str(source)]
    attempts = ([["-vn", "-c:a", "aac", "-b:a", "128k"]] if audio_only else
                [["-c", "copy"], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-threads", "2",
                                  "-c:a", "aac", "-b:a", "128k"]])
    for options in attempts:
        async with media_process(*base, *options, "-movflags", "+faststart", str(target),
                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE) as proc:
            _, err = await proc.communicate()
        if proc.returncode == 0 and target.exists() and target.stat().st_size > 0:
            return True
        log.info("ffmpeg could not convert %s with %s: %s", source.name, options, err.decode(errors="ignore")[-300:])
        with contextlib.suppress(OSError):
            target.unlink()
    return False


@api.post("/live/upload")
async def upload_media(request: Request, file: UploadFile = File(...), title: str = Form(""),
                       source_language: str = Form("en"), country: str = Form(""), layout: str = Form("single"),
                       format: str = Form(""), question: str = Form(""), stance_for: str = Form(""),
                       stance_against: str = Form(""), briefing: str = Form(""), context_bias: str = Form(""),
                       mode: str = Form("live"), as_of: str = Form(""), evidence_mode: str | None = Form(None),
                       pending_references: int = Form(0, ge=0)):
    """A local audio or video file becomes a sitting. Streamed to disk in 1 MB chunks, never held in memory.
    Batch mode queues analysis unless the client declared pending reference documents."""
    from datetime import datetime, timezone
    try:
        dates = _sessions.recording_dates(as_of, evidence_mode)
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    picked = _language_and_country(source_language, country)
    if isinstance(picked, JSONResponse):
        return picked
    source_language, country = picked
    layout = (layout or "single").strip().lower()
    if layout not in ("single", "split"):
        return JSONResponse({"error": f"Unsupported layout: {layout}"}, status_code=400)
    mode = (mode or "live").strip().lower()
    if mode not in ("live", "batch"):
        return JSONResponse({"error": f"Unsupported mode: {mode}"}, status_code=400)
    fmt = (format or "").strip().lower() or ("debate" if layout == "split" else "briefing")
    if fmt not in FORMATS:
        return JSONResponse({"error": f"Unsupported format: {fmt}"}, status_code=400)
    clean_question = (question or "").strip() or None
    labels = _stance_labels(stance_for, stance_against)
    custom_briefing = (briefing or "").strip()
    bias = _parse_context_bias(context_bias)
    original = Path(file.filename or "")
    ext = original.suffix.lower()
    if ext not in NATIVE_MEDIA_EXTS | CONVERT_MEDIA_EXTS:
        allowed = ", ".join(sorted(NATIVE_MEDIA_EXTS | CONVERT_MEDIA_EXTS))
        return JSONResponse({"error": f"Unsupported file type {ext or '(none)'}. Use one of: {allowed}."}, status_code=400)
    limit = max_upload_bytes()
    with contextlib.suppress(TypeError, ValueError):
        if int(request.headers.get("content-length") or 0) > limit + MULTIPART_SLACK:
            return JSONResponse({"error": "File is too large."}, status_code=413)

    now = datetime.now(timezone.utc)
    clean_title = re.sub(r"\s+", " ", (title or "").strip()) or re.sub(r"[_\s]+", " ", original.stem).strip() or "Uploaded media"
    clean_title = clean_title[:80]
    sid = catalog.media_id(f"{now:%Y-%m-%d}-upload-{catalog.slug(clean_title) or 'media'}-{now:%H%M%S}")
    with catalog.media_workspace(sid) as workdir:
        temp = workdir / f"source{ext}"
        written = 0
        try:
            with temp.open("xb") as out:
                while chunk := await file.read(UPLOAD_CHUNK):
                    written += len(chunk)
                    if written > limit:
                        return JSONResponse({"error": "File is too large."}, status_code=413)
                    await asyncio.to_thread(out.write, chunk)
        finally:
            await file.close()
        if written == 0:
            return JSONResponse({"error": "Uploaded file is empty."}, status_code=400)

        staged = temp
        final = f"upload_{sid}{ext}"
        if ext in CONVERT_MEDIA_EXTS:
            final = f"upload_{sid}.mp4"
            staged = workdir / final
            async with jobs.conversions:
                converted = await _ffmpeg_to_mp4(temp, staged, audio_only=ext in AUDIO_ONLY_EXTS)
            if not converted:
                return JSONResponse({"error": f"Could not convert the {ext} file into a playable format. "
                                              "Try an .mp4, .webm, .mp3 or .wav file."}, status_code=400)

        extra = {}
        if clean_question:
            extra["question"] = clean_question
        if labels:
            extra["stance_labels"] = labels
        if bias:
            extra["context_bias"] = bias
        cfg = SessionConfig(
            id=sid, title=clean_title, house="Uploaded media", date=now.date().isoformat(), **dates,
            pending_references=pending_references,
            clip_start_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), video=final, parliamentlive_event=None, chair="",
            government_parties=(), source_language=source_language, country=country, timezone=COUNTRY_TIMEZONES[country],
            uk_commons=False, mic=False, tab_audio=False, imported=True, voice_policy="open",
            format=fmt, layout=layout,
            briefing=custom_briefing or (
                f"An uploaded recording, {clean_title}, added on {now:%d %B %Y}. Nothing is known about the "
                f"speakers in advance: they are identified from what they say. Facts should be checked against "
                f"{fact_check_sources(country)} using the selected evidence cutoff."),
            **extra)
        catalog.publish_media(cfg, staged)
    duration_s, thumb = await _media_meta(cfg)
    job_id = None
    if mode == "batch" and not pending_references:
        job_id = _submit_batch_job(cfg)["id"]
    return {"session": cfg.id, "title": cfg.title, "video": f"/media/{final}", "bytes": written,
            "source_language": source_language, "country": country, "timezone": cfg.timezone, "voice_policy": "open",
            "as_of": cfg.as_of, "evidence_mode": cfg.evidence_mode, "evidence_cutoff": cfg.evidence_cutoff,
            "mode": mode, "job_id": job_id, "duration_s": duration_s, "thumbnail": thumb}


# -- camera: where each speaker sits, zoom and profile photo (see camera.py) ---------------------------
# Mic debates: the webcam. Recorded sittings: frames of the video being played (/live/video/locate).
FACES_DIR = ROOT / "_local/faces"
FACES_DIR.mkdir(parents=True, exist_ok=True)
MAX_FACE_BYTES = 512 * 1024


async def is_mic_debate(session: str) -> bool:
    """The webcam zoom never touches recorded sittings: only debates from our own microphone."""
    return known(session) and (await runtime(session)).cfg.mic


def _speaker_photo_id(raw) -> str:
    """The speaker a photo belongs to: an anonymous voice keeps its exact "cluster:<label>" key (name_key would
    turn "cluster:speaker_2" into "clusterspeaker"); a name or key goes through name_key. Never bare "unknown"."""
    raw = str(raw or "").strip()
    if raw.startswith("cluster:"):
        slug = re.sub(r"[^A-Za-z0-9._-]", "", raw[len("cluster:"):])
        return f"cluster:{slug}" if slug.strip(".") else ""
    key = name_key(raw)
    return "" if key == "unknown" else key


def _face_filename(speaker_id: str) -> str:
    """One safe path segment for a speaker's photo: no colons, slashes or dot-dot ("cluster:speaker_1" ->
    "cluster_speaker_1"); Unicode names stay as they are."""
    return re.sub(r"[^\w.-]+", "_", speaker_id).strip("._") or "speaker"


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
    """Crop of a speaker's face (webcam in a mic debate, the recording otherwise) -> the photo on their card.
    An official portrait (Members API, configured portraits) is never replaced by a video crop."""
    body = await request.json()
    session = str(body.get("session") or "")
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    speaker_id = _speaker_photo_id(body.get("speaker"))
    jpeg = body.get("jpeg")
    prefix = "data:image/jpeg;base64,"
    if not speaker_id or not isinstance(jpeg, str) or not jpeg.startswith(prefix):
        return JSONResponse({"error": "bad photo"}, status_code=400)
    try:
        data = base64.b64decode(jpeg[len(prefix):], validate=True)
    except (binascii.Error, ValueError):
        return JSONResponse({"error": "bad photo"}, status_code=400)
    if not data or len(data) > MAX_FACE_BYTES:
        return JSONResponse({"error": "bad photo"}, status_code=400)
    rt = await runtime(session)
    if not rt.cfg.mic:
        existing = rt.speaker_profiles.get(speaker_id) or {}
        portrait = next((url for name, url in rt.cfg.portraits.items()
                         if name == existing.get("name") or name_key(name) == speaker_id), None)
        official = bool(existing.get("photo")) and (existing.get("photo_source") not in (None, "video", "camera")
                                                    or bool(existing.get("member_id")))
        if official or portrait:
            return {"photo": existing.get("photo") or portrait, "speaker": speaker_id, "kept_existing": True}
    sid = "".join(c for c in session if c.isalnum() or c == "-")
    filename = _face_filename(speaker_id)
    folder = FACES_DIR / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{filename}.jpg").write_bytes(data)
    photo = f"/faces/{sid}/{quote(filename, safe='')}.jpg?v={int(time.time() * 1000)}"
    photo_source = "camera" if rt.cfg.mic else "video"
    rt.publish({"type": "speaker", "id": speaker_id, "photo": photo, "photo_source": photo_source})
    rt._remember_profile(speaker_id, {"photo": photo, "photo_source": photo_source})
    return {"photo": photo, "speaker": speaker_id}


def _read_face(path: Path) -> bytes | None:
    try:
        data = path.read_bytes() if path.is_file() else b""
    except OSError:
        return None
    return data if 0 < len(data) <= MAX_FACE_BYTES else None


def _local_portrait(url: str | None) -> Path | None:
    """A configured portrait served from web/ ("/portraits/x.jpg"), never a path outside it."""
    if not isinstance(url, str) or not url.startswith("/") or url.startswith("//"):
        return None
    web = (ROOT / "web").resolve()
    path = (web / urlsplit(url).path.lstrip("/")).resolve()
    return path if path.is_relative_to(web) else None


def _other_speaker_faces(rt: Runtime, speaker_id: str, limit: int = 4) -> list[tuple[str, bytes]]:
    """Photos of up to `limit` OTHER speakers of this sitting, as (name, JPEG bytes): the vision model is shown
    who is NOT speaking now, so a host listening at the podium is not photographed as the off-camera journalist.
    Named speakers come first (an enrolled host is always shown), then anonymous voice clusters."""
    sid = "".join(c for c in rt.cfg.id if c.isalnum() or c == "-")
    folder = FACES_DIR / sid
    own = _face_filename(speaker_id) if speaker_id else ""
    candidates: dict[str, str] = {}                  # speaker id -> label
    for other_id, profile in rt.speaker_profiles.items():
        candidates.setdefault(other_id, (profile or {}).get("name") or other_id)
    for name in rt.cfg.portraits:
        candidates.setdefault(name_key(name), name)
    known_files = {_face_filename(k) for k in candidates}
    with contextlib.suppress(OSError):
        for path in sorted(folder.glob("*.jpg")) if folder.is_dir() else []:
            if path.stem not in known_files:
                other_id = "cluster:" + path.stem[len("cluster_"):] if path.stem.startswith("cluster_") else path.stem
                candidates.setdefault(other_id, other_id)
    ordered = sorted((k for k in candidates if k and k != "unknown" and k != speaker_id and _face_filename(k) != own),
                     key=lambda k: is_unknown_speaker_key(k))       # stable: named speakers first
    out: list[tuple[str, bytes]] = []
    for other_id in ordered:
        if len(out) >= limit:
            break
        label = candidates[other_id]
        filename = f"{_face_filename(other_id)}.jpg"
        if rt.draft:
            data = rt.draft.faces.get(filename)
        else:
            photo = (rt.speaker_profiles.get(other_id) or {}).get("photo") or ""
            version = re.fullmatch(rf"/faces/{re.escape(sid)}/([0-9a-f]{{32}})/[^/]+", str(photo))
            data = _read_face((folder / version[1] if version else folder) / filename)
        if data is None:
            names = {label, (rt.speaker_profiles.get(other_id) or {}).get("name")}
            url = next((u for n, u in rt.cfg.portraits.items() if n in names or name_key(n) == other_id), None)
            path = _local_portrait(url)
            data = _read_face(path) if path else None
        if data is not None and all(data != seen for _, seen in out):     # one person under two keys: once
            out.append((label, data))
    return out


@api.post("/live/video/locate")
async def video_locate(request: Request):
    """Recorded sittings: 1-3 frames of the video while someone without a photo speaks -> whether they are on
    screen, where their face is (the browser crops it) and any chyron naming them (Mistral vision)."""
    from . import camera
    body = await request.json()
    session = str(body.get("session") or "")
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = await runtime(session)
    speaker_id = _speaker_photo_id(body.get("speaker"))
    frames = [f for f in body.get("frames") or [] if isinstance(f, str) and f.startswith("data:image/")][:3]
    if rt.cfg.mic or not speaker_id or not frames:
        return JSONResponse({"error": "bad request"}, status_code=400)
    if os.getenv("DESPATCH_VIDEO_VISION", "1") == "0" or (camera._client is None and not os.getenv("MISTRAL_API_KEY")):
        return JSONResponse({"error": "video vision is off"}, status_code=503)
    name = body.get("name")
    who = None if is_unknown_speaker_key(speaker_id) or not isinstance(name, str) else name.strip()[:120] or None
    exclude = [] if rt.cfg.review_recorded_speakers else _other_speaker_faces(rt, speaker_id)
    try:
        found = await camera.locate_video(frames, who=who, **({"exclude": exclude} if exclude else {}))
    except Exception as error:
        log.warning("video locate failed: %s", error)
        return JSONResponse({"error": f"{type(error).__name__}: {error}"}, status_code=502)
    if is_unknown_speaker_key(speaker_id) and found.get("chyron"):
        # a chyron naming someone already known proves the camera shows them, not this anonymous voice
        cleaned = camera.clean_chyron(found["chyron"])
        if (cleaned and cleaned["confidence"] >= camera.CHYRON_MIN_CONFIDENCE
                and name_key(cleaned["name"]) in rt._known_name_keys()):
            found = {**found, "speaking_visible": False, "seat": None, "best_frame": None}
    applied = None
    if len(frames) >= 2 and found.get("speaking_visible") and found.get("chyron"):
        applied = rt._maybe_publish_chyron(speaker_id, found["chyron"])
    log.info("video: %s -> %s excl=%d match=%s mouth=%s q=%.2f chyron=%s (%.1f s)", speaker_id, found["seat"],
             len(exclude), found.get("matches_excluded"), found.get("mouth_moving"),
             found.get("photo_quality") or 0.0, bool(applied), found["seconds"])
    return {**found, "speaker": speaker_id, "chyron_applied": bool(applied)}


@api.get("/live/chapters")
async def chapters(session: str = DEFAULT, request: Request = None):
    """Who spoke when, from the official log, for the player's timeline. A recorded sitting shows
    all of it (it is an index of the recording); a live one only what has been published."""
    if not known(session):
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    # Creating a runtime also schedules analysis and Bill preloading.
    rt = runtimes.get(session) if read_only(request) else await runtime(session)
    if not rt or not rt.feed:
        cfg = rt.cfg if rt else all_sessions()[session]
        return {"chapters": [{"t": start, "kind": "chair" if name == cfg.chair else "member",
                              "name": name, "party": cfg.participant_parties.get(name)}
                             for start, _, name in cfg.speaker_cues]}
    limit = rt.revealed_until if rt.cfg.live else float("inf")
    return {"chapters": [{"t": e.t, "kind": e.kind, "name": e.name or e.label, "party": e.party, "role": e.role}
                         for e in rt.feed.entries if e.t >= -5 and e.t <= limit and e.kind in ("member", "chair", "procedure", "item")]}


# -- finding other sittings on parliamentlive.tv --------------------------------------------
@api.post("/live/sessions/{session_id}/turns/{turn_id}/identity")
async def review_turn_identity(session_id: str, turn_id: str, request: Request):
    """Review a recorded turn using its media, local hints or a UK parliamentary contribution."""
    from datetime import date
    from uuid import uuid4

    cfg = all_sessions().get(session_id)
    if not cfg or not cfg.video or (cfg.country != "uk" and not cfg.review_recorded_speakers):
        return JSONResponse({"error": "Recording or turn unavailable"}, status_code=404)
    rt = await runtime(session_id)
    body = await _json_body(request)
    if not body:
        return JSONResponse({"error": "Invalid request"}, status_code=400)
    state = hub.sessions.get(session_id)
    turn = state.turns.get(turn_id) if state else None
    if not turn:
        return JSONResponse({"error": "Recording or turn unavailable"}, status_code=404)
    action = body.get("action")
    reviewed = turn.get("identity_evidence")
    undo = action == "undo" and turn.get("identity_review_id") and reviewed
    if action == "undo" and not undo:
        return JSONResponse({"error": "No review to undo"}, status_code=409)
    key = turn.get("speaker_key")
    anonymous = is_unknown_speaker_key(key) and not turn.get("member_id") and (
        key or (turn.get("name_source") == "unknown" or not turn.get("speaker")))
    profile = rt.speaker_profiles.get(key, {})
    authoritative = profile.get("name") and profile.get("source") not in ("self_intro", "chyron")
    legacy_voice = cfg.review_recorded_speakers and turn.get("name_source") in ("voice_reference", "voice_paired")
    if not undo and (reviewed or not (anonymous or legacy_voice) or (authoritative and not legacy_voice)):
        return JSONResponse({"error": "Speaker already identified"}, status_code=409)
    if action == "read_caption" and cfg.review_recorded_speakers:
        from tempfile import TemporaryDirectory
        from . import batch, camera

        at = body.get("at")
        start, end = turn["t_start"], turn["t_end"]
        if type(at) not in (int, float) or not start <= at < end:
            return JSONResponse({"error": "Select a frame inside the turn"}, status_code=400)
        if os.getenv("DESPATCH_VIDEO_VISION", "1") == "0" or not (camera._client or os.getenv("MISTRAL_API_KEY")):
            return JSONResponse({"error": "Video reading unavailable"}, status_code=503)
        span = min(0.8, (end - start) * .8)
        first = max(start, min(at - span / 2, end - span - (end - start) * .01))
        with TemporaryDirectory() as folder:
            frames = []
            for i in range(3):
                frame = await batch._frame(cfg.video_path, first + span * i / 2, Path(folder) / f"{i}.jpg")
                if frame:
                    frames.append(frame)
        if len(frames) < 2:
            return {"suggestion": None}
        try:
            found = await asyncio.wait_for(camera.locate_video(frames, who=None), timeout=20)
        except Exception as error:
            log.warning("recording caption unavailable: %s", type(error).__name__)
            return JSONResponse({"error": "Video reading unavailable"}, status_code=502)
        if hub.sessions.get(session_id) is not state or state.turns.get(turn_id) is not turn:
            return JSONResponse({"error": "Turn changed"}, status_code=409)
        hint = rt._maybe_publish_chyron(key, found.get("chyron"), turn=turn, at=at) if found.get("speaking_visible") else None
        return {"suggestion": hint, "turn": state.turns[turn_id]}
    if action in ("confirm", "undo", "recording"):
        if undo:
            if body.get("token") != turn.get("identity_review_id"):
                return JSONResponse({"error": "Turn changed"}, status_code=409)
            speaker = turn["identity_previous"]
            updated = {k: v for k, v in turn.items() if k not in ("identity_review_id", "identity_evidence", "identity_previous")}
            updated.update(speaker)
        else:
            if action == "recording":
                if not cfg.review_recorded_speakers:
                    return JSONResponse({"error": "Not an open recording"}, status_code=400)
                expected = {k: turn.get(k) for k in ("speaker_key", "text", "t_start", "t_end", "revision")}
                if body.get("expected") != expected:
                    return JSONResponse({"error": "Turn changed"}, status_code=409)
                name = body.get("name")
                if name is not None and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 100
                                         or not name.strip().isprintable()):
                    return JSONResponse({"error": "Invalid speaker name"}, status_code=400)
                if "name" not in body:
                    return JSONResponse({"error": "Missing decision"}, status_code=400)
                token = uuid4().hex
                name = name.strip() if name else None
                found = {"source": "recording", "name": name, "t_start": turn["t_start"], "t_end": turn["t_end"]}
                speaker = {"speaker": name or (turn["speaker"] if anonymous else "Unidentified speaker"),
                           "name_source": "operator" if name else "unknown", "member_id": None,
                           "speaker_key": f"operator-{token}" if name else key if anonymous else "unknown"}
                if legacy_voice:
                    speaker.update(party=None, role=None, constituency=None, side="unknown")
            else:
                stored = rt.identity_reviews.get(turn_id)
                if not stored or stored[0] is not turn or stored[2] != body.get("token"):
                    return JSONResponse({"error": "Review this turn again"}, status_code=409)
                _, found, token = stored
                speaker = {"speaker": found["name"], "member_id": found["member_id"], "name_source": "operator",
                           "speaker_key": f"uk-member-{found['member_id']}"}
            updated = {**turn, **speaker, "identity_evidence": found, "identity_review_id": token,
                       "identity_previous": {k: turn.get(k) for k in speaker}}
        attribution = {k: updated.get(k) for k in ("speaker", "speaker_key", "member_id", "party", "side")}
        events = [updated, *({**c, **attribution} for c in state.claims.values() if c.get("turn_id") == turn_id)]
        for event in events:
            revisions.stamp(event, cfg.source_language)
        hub.publish(events)
        rt.turns = [updated if t["id"] == turn_id else t for t in rt.turns]
        rt.analyzer.observe(updated)
        rt.identity_reviews.pop(turn_id, None)
        return {"confirmed": None if undo else updated["speaker"], "turn": updated}

    if cfg.country != "uk" or body.get("action") != "lookup" or body.get("house") not in hansard_identity.HOUSES:
        return JSONResponse({"error": "Select the parliamentary chamber"}, status_code=400)
    try:
        day = date.fromisoformat(body.get("date", ""))
        if day > date.today():
            raise ValueError
    except (ValueError, TypeError):
        return JSONResponse({"error": "Invalid sitting date"}, status_code=400)
    try:
        name = body.get("name", "")
        if not isinstance(name, str) or len(name) > 100:
            return JSONResponse({"error": "Invalid member name"}, status_code=400)
        if name.strip():
            found = await hansard_identity.directory_candidate(rt.http, name.strip(), day, body["house"])
        else:
            found = await hansard_identity.candidate(rt.http, turn["text"], day, body["house"])
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return JSONResponse({"error": "Parliamentary source unavailable"}, status_code=502)
    if found is None:
        return {"candidate": None}
    if hub.sessions.get(session_id) is not state or state.turns.get(turn_id) is not turn:
        return JSONResponse({"error": "Turn changed"}, status_code=409)
    token = uuid4().hex
    if len(rt.identity_reviews) >= 64:
        rt.identity_reviews.pop(next(iter(rt.identity_reviews)))
    rt.identity_reviews[turn_id] = turn, found, token
    return {"candidate": found, "token": token}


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


def _pending_references(body: dict) -> int:
    count = body.get("pending_references", 0)
    if type(count) is not int or count < 0:
        raise ValueError("Expected a non-negative reference count.")
    return count


@api.post("/live/catalog/import")
async def catalog_import(request: Request):
    body = await request.json()
    try:
        job = importer.start(body["event"], body["title"], body.get("house", "House of Commons"),
                             body["video_start"], float(body["from_t"]), min(float(body.get("minutes", 20)), 60),
                             pending_references=_pending_references(body))
    except (KeyError, ValueError) as error:
        return JSONResponse({"error": f"Missing or invalid field: {error}"}, status_code=400)
    return job


@api.post("/live/catalog/import-url")
async def catalog_import_url(request: Request):
    """Any public video or audio page yt-dlp understands (polled through /live/catalog/job). A site that blocks
    server downloads fails with error_code "blocked" and a hint pointing to tab capture or a file upload."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "Send a JSON object."}, status_code=400)
    try:
        job = importer.start_url(str(body.get("url") or ""), title=str(body.get("title") or ""),
                                 source_language=str(body.get("source_language") or "en"),
                                 country=str(body.get("country") or ""), layout=str(body.get("layout") or "single"),
                                 minutes=body.get("minutes", 30.0), start_minute=body.get("start_minute", 0.0),
                                 format=str(body.get("format") or "") or None,
                                 question=str(body.get("question") or ""),
                                 stance_for=str(body.get("stance_for") or ""),
                                 stance_against=str(body.get("stance_against") or ""),
                                 briefing=str(body.get("briefing") or ""),
                                 context_bias=_parse_context_bias(body.get("context_bias")),
                                 as_of=body.get("as_of"), evidence_mode=body.get("evidence_mode"),
                                 mode=str(body.get("mode") or "live"),
                                 pending_references=_pending_references(body))
    except (KeyError, ValueError) as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    return job


@api.get("/live/catalog/job")
async def catalog_job(id: str):
    job = importer.status(id)
    return job or JSONResponse({"error": "no such import"}, status_code=404)


# -- the archive: analyse, edit, delete, search, export and import sittings ---------------------
async def _json_body(request: Request) -> dict | None:
    """The request's JSON object; {} for an empty body, None when it is not a JSON object."""
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _flag(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)


def _stop_runtime(session_id: str) -> None:
    old = runtimes.pop(session_id, None)
    if old is None:
        return
    old.retired = True
    for task in list(old.jobs):
        task.cancel()
    if old.stream_task:
        old.stream_task.cancel()
    warming = getattr(old, "warming", None)
    if warming is not None:
        warming.cancel()


def _cancel_session_jobs(session_id: str) -> None:
    while (active := jobs.active_for_session(session_id)) is not None:
        if jobs.cancel(active["id"]) is None or jobs.active_for_session(session_id) == active:
            break


def _cutoff_event(cfg: SessionConfig) -> dict:
    return {"type": "evidence.cutoff", "session": cfg.id, "evidence_cutoff": cfg.evidence_cutoff,
            "event_date": cfg.event_date, "evidence_mode": cfg.evidence_mode}


def _reset_session_state(session_id: str) -> None:
    _cancel_session_jobs(session_id)
    _stop_runtime(session_id)
    revisions.clear_session(session_id)
    translator.clear_session(session_id)
    previous = hub.sessions.get(session_id)
    cutoff = previous.evidence_cutoff if previous else None
    hub.publish([{"type": "session.reset", "session": session_id}])
    hub.sessions[session_id] = SessionState(session_id)  # invalidate any private reanalysis in flight
    if cutoff:
        hub.publish([_cutoff_event(all_sessions()[session_id])])


@api.post("/live/sessions/{session_id}/analyse")
async def analyse_session(session_id: str, request: Request):
    """Analyse a recording. For existing results, confirm with replace=true (legacy force=true).

    The previous analysis remains active until the replacement succeeds with its speaker reviews intact.
    """
    body = await _json_body(request)
    if body is None:
        return JSONResponse({"error": "Send a JSON object."}, status_code=400)
    cfg = all_sessions().get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    if cfg.mic or cfg.tab_audio or not cfg.video or not cfg.video_path.exists():
        return JSONResponse({"error": "Only a sitting with a recording on this server can be analysed at once."},
                            status_code=400)
    active = jobs.active_for_session(session_id)
    if active:
        return JSONResponse({"error": "This sitting is already being analysed.", "job_id": active["id"]},
                            status_code=409)
    rt = runtimes.get(session_id)
    if rt and rt.stats.get("listening"):
        return JSONResponse({"error": "This sitting is being followed live. Stop playback first."}, status_code=409)
    existing = hub.sessions.get(session_id)
    retry_failed = body.get("retry_failed") is True
    if retry_failed:
        if body.get("replace") or body.get("force"):
            return JSONResponse({"error": "Retry and replacement are mutually exclusive."}, status_code=400)
        if not existing or not any(existing.failures.values()):
            return JSONResponse({"error": "No recoverable failures remain."}, status_code=409)
    replace = bool(not retry_failed and existing and (existing.turns or existing.claims or existing.briefing))
    if replace and body.get("replace") is not True and body.get("force") is not True:
        return JSONResponse({"code": "analysis_exists", "error": "Confirm replacement with replace=true."},
                            status_code=409)
    ids = body.get("reference_ids")
    skip = body.get("continue_without_references") is True
    if cfg.pending_references and not skip and not _references_ready(cfg, ids):
        return JSONResponse({"code": "references_pending",
                             "error": "Attach the pending documents or explicitly continue without them."},
                            status_code=409)
    job = _submit_batch_job(cfg, portraits=_flag(body.get("portraits"), True),
                            auto_briefing=_flag(body.get("auto_briefing"), True), replace=replace,
                            retry_failed=retry_failed, reference_ids=ids, continue_without_references=skip)
    return {"job_id": job["id"], "job": dict(job)}


@api.patch("/live/sessions/{session_id}")
async def update_session(session_id: str, request: Request):
    """Edit an imported sitting: title, layout, format, question, sides, briefing, context terms, language, country."""
    cfg = all_sessions().get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    if not cfg.imported:
        return JSONResponse({"error": "Built-in sittings cannot be modified."}, status_code=403)
    body = await _json_body(request)
    if body is None:
        return JSONResponse({"error": "Send a JSON object."}, status_code=400)

    def bad(message: str) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=400)

    changes: dict = {}
    if "as_of" in body or "evidence_mode" in body:
        if cfg.source_kind not in ("upload", "url"):
            return bad("Only uploaded or linked recordings have an editable event date.")
        try:
            dates = _sessions.recording_dates(body.get("as_of", cfg.as_of), body.get("evidence_mode"))
        except ValueError as error:
            return bad(str(error))
        if (cfg.as_of, cfg.evaluated_on) != (dates["as_of"], dates["evaluated_on"]):
            rt = runtimes.get(session_id)
            if jobs.active_for_session(session_id) or (rt and rt.stats.get("listening")):
                return JSONResponse({"error": "Stop analysis before changing the event date."}, status_code=409)
            changes.update(dates)
    if "title" in body:
        title = re.sub(r"\s+", " ", str(body["title"] or "")).strip() if isinstance(body["title"], (str, type(None))) else ""
        if not title or len(title) > 80:
            return bad("The title must be 1 to 80 characters.")
        changes["title"] = title
    if "layout" in body:
        layout = str(body["layout"] or "").strip().lower()
        if layout not in ("single", "split"):
            return bad(f"Unsupported layout: {layout}")
        changes["layout"] = layout
    if "format" in body:
        raw_fmt = body["format"]
        if raw_fmt is not None and not isinstance(raw_fmt, str):
            return bad("format must be a string.")
        fmt = (raw_fmt or "").strip().lower() or None
        if fmt not in FORMATS:
            return bad(f"Unsupported format: {fmt}")
        changes["format"] = fmt
    if "question" in body:
        if body["question"] is not None and not isinstance(body["question"], str):
            return bad("question must be a string or null.")
        changes["question"] = (body["question"] or "").strip() or None
    if "stance_labels" in body:
        labels = body["stance_labels"]
        if (not isinstance(labels, (list, tuple)) or len(labels) != 2
                or not all(isinstance(x, str) and x.strip() for x in labels)):
            return bad("stance_labels must be two non-empty strings.")
        changes["stance_labels"] = (labels[0].strip()[:60], labels[1].strip()[:60])
    if "briefing" in body:
        if not isinstance(body["briefing"], str):
            return bad("briefing must be a string.")
        if len(body["briefing"]) > 20_000:
            return bad("The briefing is too long (20,000 characters at most).")
        changes["briefing"] = body["briefing"].strip()
    if "context_bias" in body:
        if body["context_bias"] is not None and not isinstance(body["context_bias"], (str, list, tuple)):
            return bad("context_bias must be a list or a comma-separated string.")
        changes["context_bias"] = _parse_context_bias(body["context_bias"])
    if "source_language" in body or "country" in body:
        language = str(body.get("source_language") or cfg.source_language).strip().lower()
        if language not in LANGUAGE_COUNTRIES:
            return bad(f"Unsupported language: {language}")
        country = str(body.get("country") or cfg.country).strip().lower()
        if country not in COUNTRY_TIMEZONES:
            return bad(f"Unsupported country: {country}")
        if language != cfg.source_language:
            rt = runtimes.get(session_id)
            if jobs.active_for_session(session_id) or (rt and rt.stats.get("listening")):
                return JSONResponse({"error": "Stop the analysis before changing the language."}, status_code=409)
            changes["source_language"] = language
            default_outputs = tuple(dict.fromkeys(("en", cfg.source_language)))
            if cfg.output_languages == default_outputs:
                changes["output_languages"] = ()          # recomputed from the new language
            else:
                changes["output_languages"] = tuple(dict.fromkeys(
                    language if lang == cfg.source_language else lang for lang in cfg.output_languages))
        if country != cfg.country:
            changes["country"] = country
            changes["timezone"] = COUNTRY_TIMEZONES[country]
    if not changes:
        return {**cfg.public(), "summary": _summary(cfg)}
    try:
        with CONFIG_LOCK:   # applied to the config as saved now: a concurrent Bill binding is never lost
            current = all_sessions().get(session_id) or cfg
            new_cfg = dataclasses.replace(current, **changes)
            new_cfg.save()
            if new_cfg.evidence_cutoff != current.evidence_cutoff:
                # One durable boundary preserves turns, points and reviews without resubmitting every claim.
                try:
                    hub.publish_cutoff(_cutoff_event(new_cfg))
                except OSError:
                    current.save()
                    return JSONResponse({"error": "Could not record the evidence cutoff."}, status_code=500)
    except (ValueError, TypeError) as error:
        return bad(str(error))
    rt = runtimes.get(session_id)
    if rt is not None:
        if new_cfg.source_language != cfg.source_language or new_cfg.evidence_cutoff != cfg.evidence_cutoff:
            _stop_runtime(session_id)                  # rebuilt with the new language on next use
        else:
            rt.cfg = new_cfg
            rt.analyzer.briefing = new_cfg.briefing
            rt.reader.briefing = new_cfg.briefing
            rt.reader.question = new_cfg.question
            rt.reader.labels = new_cfg.stance_labels
    try:
        archive.sync_from_hub(hub, all_sessions())
    except Exception as error:
        log.warning("archive sync failed: %s", error)
    bus.send({"type": "briefing.inputs", "session": session_id})
    return {**new_cfg.public(), "summary": _summary(new_cfg)}


def _session_removal(session_id: str) -> tuple[SessionConfig, list[SessionConfig], dict] | JSONResponse:
    """Preview and execution use the same eligibility rules and media ownership check."""
    cfgs = all_sessions()
    cfg = cfgs.get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    if not cfg.imported:
        return JSONResponse({"error": "Built-in sittings cannot be deleted."}, status_code=403)
    others = [c for c in cfgs.values() if c.id != session_id]
    return cfg, others, {
        "scope": "archive", "purge": False,
        "recording": media_store.recording_scope(cfg, others),
        "listed_reference_documents": len(grounding.list_documents(cfg.id, include_history=True)),
        "retained": ["reference_files", "event_history", "backups"],
    }


@api.get("/live/sessions/{session_id}/removal")
async def preview_session_removal(session_id: str):
    """Preview archive removal. Delete individual references via /docs/{doc_id} before removing the sitting.

    Shared recordings, reference files, prior events and backups remain. Counts reflect the current document index.
    """
    preview = _session_removal(session_id)
    if isinstance(preview, JSONResponse):
        return preview
    _, _, scope = preview
    return scope


@api.delete("/live/sessions/{session_id}")
async def delete_session(session_id: str):
    """Remove an imported sitting from the archive and search. Preview with GET /live/sessions/{session_id}/removal.

    Attempts cleanup of unshared media. Reference files, prior events and backups remain.
    Document management requires an active sitting, so remove references separately first.
    """
    preview = _session_removal(session_id)
    if isinstance(preview, JSONResponse):
        return preview
    cfg, others, removal = preview
    try:
        media_store.delete_session_files(cfg, others)
    except OSError:
        return JSONResponse({"error": "Could not remove the sitting from the archive."}, status_code=500)
    _cancel_session_jobs(session_id)
    _stop_runtime(session_id)
    voices_root = (ROOT / "_local/voices").resolve()
    with contextlib.suppress(OSError, RuntimeError):
        voices = cfg.voice_dir.resolve()
        if cfg.mic and voices_root in voices.parents:
            shutil.rmtree(voices, ignore_errors=True)
    revisions.clear_session(session_id)
    translator.clear_session(session_id)
    with contextlib.suppress(Exception):
        await asyncio.to_thread(bill_intake.forget_session, session_id)   # its Bill prints, bindings and lease
    if any(e.get("session") == session_id for e in hub.events):
        hub.publish([{"type": "session.reset", "session": session_id}])
    hub.sessions.pop(session_id, None)
    archive.delete_session(session_id)
    return {"deleted": session_id, "removal": removal}


@api.get("/live/search")
async def search_archive(q: str = "", verdict: str | None = None, lang: str | None = None,
                         limit: int = Query(30, ge=1, le=100)):
    """Search every sitting: titles and briefings, fact-checked claims (by verdict) and what was said."""
    return archive.search(q, hub, all_sessions(), verdict=verdict or None, lang=lang or None, limit=limit)


def _current_events(session_id: str) -> list[dict]:
    """The sitting's hub events since its last reset (what the dashboard shows), as copies."""
    mine = [e for e in hub.events if e.get("session") == session_id]
    last = max((i for i, e in enumerate(mine) if e.get("type") == "session.reset"), default=-1)
    return [dict(e) for e in mine[last + 1:]]


def _dossier(cfg: SessionConfig, *, history: list[dict] | None = None) -> dict:
    events = _current_events(cfg.id) if history is None else history
    st = fold(events)
    turns = sorted(st["turns"].values(), key=lambda t: (t.get("t_start") or 0, t["id"]))
    return {
        "schema": "despatch.dossier.v1",
        "provenance": provenance.record(provenance.ANALYTICAL_DOSSIER),   # import ignores it; old dossiers lack it
        "exported_at": datetime.now(dt_timezone.utc).isoformat(),
        "session": asdict(cfg),
        "summary": _summary(cfg) if history is None else {},
        "state": {
            "turns": turns,
            "claims": list(st["claims"].values()),
            "checks": list(st["checks"].values()),
            "speakers": list(st["speakers"].values()),
            "insights": list(st["insights"].values()),
            "points": st["points"],
            "topics": list(st["topics"].values()),
            "divisions": list(st["divisions"].values()),
            "floor": st["floor"],
            "briefing": _briefing_view(st, cfg, historical=history is not None),
        },
        "events": events,
    }


def _safe_http_url(url) -> str | None:
    """An http(s) URL with a host, or None: nothing else (javascript:, data:...) ever becomes a link."""
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url or len(url) > 2048 or any(c.isspace() or ord(c) < 0x20 or c in "<>\"'\\" for c in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    return url


def _safe_local_or_http_url(url) -> str | None:
    """An http(s) URL or a safe local path under `/` (never `//`, `/\\`, `..`, whitespace or angle brackets)."""
    if not isinstance(url, str):
        return None
    s = url.strip()
    if not s or len(s) > 2048 or any(c.isspace() or ord(c) < 0x20 or c in "<>\"'\\" for c in s):
        return None
    if s.startswith("/"):
        if s.startswith("//") or ".." in s.split("?", 1)[0].split("/"):
            return None
        return s
    return _safe_http_url(s)


def _same_origin_ok(headers) -> bool:
    """Reject cross-site requests with a mismatched Origin header while allowing same-host and loopback."""
    origin = (headers.get("origin") or "").strip()
    if not origin:
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    host = headers.get("host") or ""
    if host and parts.netloc == host:
        return True
    return parts.scheme in ("http", "https") and parts.hostname in ("127.0.0.1", "localhost")


def _safe_filename(cfg: SessionConfig, ext: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", cfg.id).strip("-.")[:80] or "sitting"
    return f"{stem}-dossier.{ext}"


def _report(dossier: dict, cfg: SessionConfig) -> dict:
    """What the Markdown and HTML reports show, in display order, as plain (unescaped) text."""
    state = dossier["state"]
    speakers = {s.get("id"): s for s in state["speakers"] if isinstance(s, dict)}
    try:
        start = utc(cfg.clip_start_utc)
    except Exception:
        start = None
    tz = _session_tz(cfg.timezone)

    def stamp(t) -> str:
        try:
            t = float(t or 0.0)
        except (TypeError, ValueError):
            t = 0.0
        clock = catalog.hms(max(0.0, t))
        if start is not None:
            with contextlib.suppress(Exception):
                return f"{clock} ({(start + timedelta(seconds=t)).astimezone(tz):%H:%M})"
        return clock

    def who(item: dict) -> str:
        name = str(item.get("speaker") or "")
        key = item.get("speaker_key") or ""
        named = speakers.get(key) if is_unknown_speaker_key(key) else None
        if named and named.get("name") and not cfg.review_recorded_speakers:
            name = str(named["name"])
        return name or "Unidentified speaker"

    turns = state["turns"]
    turn_by_id = {t["id"]: t for t in turns}
    checks = {k.get("claim_id") or k.get("id"): k for k in state["checks"]}
    verdicts: dict[str, int] = {}
    claims = []
    for c in sorted(state["claims"], key=lambda c: (turn_by_id.get(c.get("turn_id"), {}).get("t_start") or 0,
                                                     str(c.get("id")))):
        k = checks.get(c.get("id"))
        status = None
        if check_stage(k) == "done":
            status = str(k.get("status") or "") or None
        if status:
            verdicts[status] = verdicts.get(status, 0) + 1
        turn = turn_by_id.get(c.get("turn_id")) or {}
        sources = []
        for src in (k or {}).get("sources") or []:
            if isinstance(src, dict):
                sources.append({"label": str(src.get("label") or src.get("publisher") or src.get("url") or "Source"),
                                "url": _safe_http_url(src.get("url"))})
        claims.append({"speaker": who({**turn, **c}) if (c.get("speaker") or turn) else "Unidentified speaker",
                       "when": stamp(turn.get("t_start")) if turn else "",
                       "quote": claim_quote(c, turn, cfg.source_language), "argument": str(c.get("argument") or ""),
                       "topic": str(c.get("topic") or ""), "verdict": status,
                       "conclusion": str((k or {}).get("conclusion") or (k or {}).get("summary") or ""),
                       "sources": sources})
    transcript = [{"when": stamp(t.get("t_start")), "speaker": who(t), "party": str(t.get("party") or ""),
                   "chair": t.get("side") == "chair", "text": str(t.get("text") or "")} for t in turns]
    summary = dossier.get("summary") or {}
    return {"briefing": state.get("briefing") or None, "claims": claims, "transcript": transcript,
            "verdicts": verdicts, "headline": str(summary.get("headline") or ""),
            "duration_s": summary.get("duration_s")}


def _briefing_sections(briefing: dict) -> list[tuple[str, list[str]]]:
    """(heading, lines) for each part of a briefing event that has content."""
    def rows(key: str, fmt) -> list[str]:
        out = []
        for item in briefing.get(key) or []:
            with contextlib.suppress(Exception):
                text = fmt(item) if isinstance(item, dict) else str(item)
                if text.strip():
                    out.append(text)
        return out
    return [(title, lines) for title, lines in (
        ("Key moments", rows("key_moments", lambda m: f"{m.get('time', '')} {m.get('speaker', '')}: {m.get('what', '')}")),
        ("Each side's case", rows("sides", lambda s: f"{s.get('side', '')}: {s.get('case', '')} "
                                                     f"Strongest: {s.get('strongest', '')} Weakest: {s.get('weakest', '')}")),
        ("Not answered", rows("unanswered", lambda u: f"{u.get('asked_by', '')} to {u.get('asked_to', '')}: "
                                                      f"{u.get('question', '')}")),
        ("Flagged by the fact-check", rows("flagged", lambda f: f"{f.get('speaker', '')}: {f.get('claim', '')} "
                                                                 f"({f.get('verdict', '')}: {f.get('why', '')})")),
        ("Commitments", rows("commitments", lambda c: f"{c.get('speaker', '')}: {c.get('commitment', '')}")),
        ("Quotes", rows("quotes", lambda q: f"{quote_credit(q)}: “{q.get('quote', '')}”")),
        ("Watch next", rows("watch_next", str)),
    ) if lines]


def _md_text(text) -> str:
    """One line of user or model text, safe inside Markdown (no stray headings, links or HTML)."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return re.sub(r"([\\`*_{}\[\]<>#|!])", r"\\\1", text)


def _markdown_report(dossier: dict, cfg: SessionConfig) -> str:
    r = _report(dossier, cfg)
    out = [f"# {_md_text(cfg.title)}", ""]
    meta = [("House", cfg.house), ("Date", cfg.report_date), ("Language", LANG_NAMES.get(cfg.source_language, cfg.source_language)),
            ("Country", cfg.country.upper()), ("Question", cfg.question or ""),
            ("Sides", " / ".join(cfg.stance_labels) if cfg.question else ""), ("Exported", dossier["exported_at"])]
    out += [f"- **{k}:** {_md_text(v)}" for k, v in meta if v]
    out.append("")
    briefing = r["briefing"]
    if briefing:
        out += ["## Briefing", ""]
        if notice := briefing_freshness.notice(briefing):
            out += [f"**{_md_text(notice)}**", ""]
        if briefing.get("headline"):
            out += [f"**{_md_text(briefing['headline'])}**", ""]
        if briefing.get("summary"):
            out += [_md_text(briefing["summary"]), ""]
        for title, lines in _briefing_sections(briefing):
            out += [f"### {title}", ""] + [f"- {_md_text(line)}" for line in lines] + [""]
    elif r["headline"]:
        out += ["## Summary", "", _md_text(r["headline"]), ""]
    if r["verdicts"]:
        out += ["## Fact-check verdicts", ""]
        out += [f"- {_md_text(k)}: {v}" for k, v in sorted(r["verdicts"].items(), key=lambda kv: -kv[1])] + [""]
    if r["claims"]:
        out += ["## Claims", ""]
        for i, c in enumerate(r["claims"], 1):
            head = f"{i}. **{_md_text(c['speaker'])}**"
            if c["when"]:
                head += f" at {c['when']}"
            if c["verdict"]:
                head += f": *{_md_text(c['verdict'])}*"
            out.append(head)
            if c["quote"]:
                out.append(f"   > {_md_text(c['quote'])}")
            if c["argument"]:
                out.append(f"   - Claim: {_md_text(c['argument'])}")
            if c["conclusion"]:
                out.append(f"   - Fact-check: {_md_text(c['conclusion'])}")
            for src in c["sources"]:
                label = _md_text(src["label"])
                out.append(f"   - Source: [{label}](<{src['url']}>)" if src["url"] else f"   - Source: {label}")
        out.append("")
    if r["transcript"]:
        out += ["## Transcript", ""]
        for t in r["transcript"]:
            who = _md_text(t["speaker"]) + (f" ({_md_text(t['party'])})" if t["party"] else "")
            out += [f"**[{t['when']}] {who}:** {_md_text(t['text'])}", ""]
    out.append(provenance.markdown_comment(provenance.ANALYTICAL_DOSSIER))
    return "\n".join(out).rstrip() + "\n"


_REPORT_CSS = """
:root { color-scheme: light; --ink: #1d1b18; --muted: #6b655c; --rule: #d9d3c7; --paper: #fbfaf7; --accent: #8a2c1d; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 16px/1.6 Georgia, "Iowan Old Style", "Times New Roman", serif; }
main { max-width: 46rem; margin: 0 auto; padding: 2.5rem 1.25rem 4rem; }
h1 { font-size: 2rem; line-height: 1.2; margin: 0 0 .75rem; }
h2 { font: 600 .8rem/1.4 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; letter-spacing: .08em;
  text-transform: uppercase; color: var(--accent); border-top: 1px solid var(--rule); padding-top: 1rem; margin: 2.25rem 0 .75rem; }
h3 { font-size: 1rem; margin: 1.25rem 0 .25rem; }
.meta { font: .85rem/1.5 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; color: var(--muted); margin: 0; padding: 0; list-style: none; }
.meta b { color: var(--ink); font-weight: 600; }
.lede { font-size: 1.2rem; font-weight: 600; }
.counts { display: flex; flex-wrap: wrap; gap: .5rem; padding: 0; list-style: none;
  font: .85rem/1.4 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; }
.counts li { border: 1px solid var(--rule); border-radius: 999px; padding: .15rem .65rem; }
.claim { border-left: 3px solid var(--rule); padding: .25rem 0 .25rem 1rem; margin: 1.25rem 0; break-inside: avoid; }
.claim .who { font: 600 .85rem/1.4 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; }
.verdict { text-transform: uppercase; letter-spacing: .05em; color: var(--accent); margin-left: .35rem; }
blockquote { margin: .4rem 0; font-style: italic; }
.small { font: .85rem/1.5 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; color: var(--muted); }
.turn { margin: .9rem 0; break-inside: avoid; }
.turn .who { font: 600 .8rem/1.4 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; color: var(--muted); }
.turn.chair { color: var(--muted); }
a { color: var(--accent); word-break: break-word; }
@media print { body { background: #fff; } main { padding: 0; } a { color: inherit; } }
"""


def _html_report(dossier: dict, cfg: SessionConfig) -> str:
    esc = lambda value: _html.escape(str(value or ""), quote=True)  # noqa: E731
    r = _report(dossier, cfg)
    parts = ["<!doctype html>", f'<html lang="{esc(cfg.source_language)}">', "<head>", '<meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             provenance.html_meta(provenance.ANALYTICAL_DOSSIER),
             f"<title>{esc(cfg.title)}</title>", f"<style>{_REPORT_CSS}</style>", "</head>", "<body><main>",
             f"<h1>{esc(cfg.title)}</h1>", '<ul class="meta">']
    meta = [("House", cfg.house), ("Date", cfg.report_date), ("Language", LANG_NAMES.get(cfg.source_language, cfg.source_language)),
            ("Country", cfg.country.upper()), ("Question", cfg.question or ""),
            ("Sides", " / ".join(cfg.stance_labels) if cfg.question else ""), ("Exported", dossier["exported_at"])]
    parts += [f"<li><b>{esc(k)}:</b> {esc(v)}</li>" for k, v in meta if v]
    parts.append("</ul>")
    briefing = r["briefing"]
    if briefing:
        parts.append("<h2>Briefing</h2>")
        if notice := briefing_freshness.notice(briefing):
            parts.append(f"<p><strong>{esc(notice)}</strong></p>")
        if briefing.get("headline"):
            parts.append(f'<p class="lede">{esc(briefing["headline"])}</p>')
        if briefing.get("summary"):
            parts.append(f"<p>{esc(briefing['summary'])}</p>")
        for title, lines in _briefing_sections(briefing):
            parts.append(f"<h3>{esc(title)}</h3><ul>" + "".join(f"<li>{esc(line)}</li>" for line in lines) + "</ul>")
    elif r["headline"]:
        parts += ["<h2>Summary</h2>", f'<p class="lede">{esc(r["headline"])}</p>']
    if r["verdicts"]:
        parts.append('<h2>Fact-check verdicts</h2><ul class="counts">')
        parts += [f"<li>{esc(k)}: {int(v)}</li>" for k, v in sorted(r["verdicts"].items(), key=lambda kv: -kv[1])]
        parts.append("</ul>")
    if r["claims"]:
        parts.append("<h2>Claims</h2>")
        for c in r["claims"]:
            head = esc(c["speaker"]) + (f' <span class="small">{esc(c["when"])}</span>' if c["when"] else "")
            if c["verdict"]:
                head += f'<span class="verdict">{esc(c["verdict"])}</span>'
            block = [f'<div class="claim"><div class="who">{head}</div>']
            if c["quote"]:
                block.append(f"<blockquote>“{esc(c['quote'])}”</blockquote>")
            if c["argument"]:
                block.append(f"<p>{esc(c['argument'])}</p>")
            if c["conclusion"]:
                block.append(f'<p class="small"><b>Fact-check:</b> {esc(c["conclusion"])}</p>')
            if c["sources"]:
                links = []
                for src in c["sources"]:
                    if src["url"]:
                        links.append(f'<a href="{esc(src["url"])}" rel="noopener noreferrer nofollow" '
                                     f'target="_blank">{esc(src["label"])}</a>')
                    else:
                        links.append(esc(src["label"]))
                block.append(f'<p class="small">Sources: {" · ".join(links)}</p>')
            block.append("</div>")
            parts.append("".join(block))
    if r["transcript"]:
        parts.append("<h2>Transcript</h2>")
        for t in r["transcript"]:
            who = esc(t["speaker"]) + (f" ({esc(t['party'])})" if t["party"] else "")
            cls = "turn chair" if t["chair"] else "turn"
            parts.append(f'<div class="{cls}"><div class="who">{esc(t["when"])} · {who}</div>'
                         f"<div>{esc(t['text'])}</div></div>")
    parts += ["</main></body>", "</html>"]
    return "\n".join(parts) + "\n"


def _report_source(request: Request, session_id: str, source):
    if not isinstance(source, dict):
        return source
    doc_id = grounding.cited_document_id(session_id, source)
    if not doc_id:
        return source
    href = request.url_for("reference_text", session_id=session_id, doc_id=doc_id)
    return {**source, "url": str(href)}


@api.get("/live/sessions/{session_id}/export")
async def export_session(
    session_id: str,
    request: Request,
    fmt: str = Query("json", alias="format"),
    prepared_for: str = Query(""),
    prepared_by: str = Query("Arco Intelligence"),
    version: str | None = None,
):
    """Export a sitting as a portable dossier (json), full report (md, html), or client briefing (docx, briefing_html, email)."""
    cfg = all_sessions().get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    fmt = (fmt or "json").strip().lower()
    if fmt not in ("json", "md", "html", "docx", "briefing_html", "email"):
        return JSONResponse(
            {"error": f"Unsupported format: {fmt}. Use json, md, html, docx, briefing_html or email."},
            status_code=400,
        )
    history = None
    if version is not None:
        if fmt not in ("docx", "briefing_html", "email"):
            return JSONResponse({"error": "Only briefing exports support saved versions."}, status_code=400)
        events = _current_events(session_id)
        matches = [i for i, e in enumerate(events) if e.get("type") == "briefing" and e.get("version_id") == version]
        if len(matches) != 1 or not re.fullmatch(r"[0-9a-f]{32}", version):
            return JSONResponse({"error": "Unknown briefing version."}, status_code=404)
        history = events[:matches[0] + 1]
        try:
            cfg = briefing_freshness.historical_config(cfg, history[-1])
        except ValueError:
            return JSONResponse({"error": "Invalid version metadata."}, status_code=409)
    dossier = _dossier(cfg, history=history)
    if history is not None and (dossier["state"]["briefing"] or {}).get("version_id") != version:
        return JSONResponse({"error": "Unavailable briefing version."}, status_code=409)
    if fmt != "json":
        # The JSON dossier retains its original events. Only rendered reports need navigable links.
        dossier["state"]["checks"] = [
            {**check, "sources": [_report_source(request, session_id, src) for src in check.get("sources") or []]}
            for check in dossier["state"]["checks"]
        ]
    if fmt == "json":
        raw = json.dumps(dossier, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        media_type, ext = "application/json", "json"
    elif fmt == "md":
        raw, media_type, ext = _markdown_report(dossier, cfg).encode("utf-8"), "text/markdown; charset=utf-8", "md"
    elif fmt == "html":
        raw, media_type, ext = _html_report(dossier, cfg).encode("utf-8"), "text/html; charset=utf-8", "html"
    elif fmt == "docx":
        raw = render_briefing_docx(_report(dossier, cfg), cfg, prepared_for=prepared_for, prepared_by=prepared_by)
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ext = "docx"
    elif fmt == "briefing_html":
        raw = render_briefing_html(_report(dossier, cfg), cfg, prepared_for=prepared_for, prepared_by=prepared_by).encode("utf-8")
        media_type, ext = "text/html; charset=utf-8", "html"
    else:
        raw = render_briefing_email(_report(dossier, cfg), cfg, prepared_for=prepared_for, prepared_by=prepared_by).encode("utf-8")
        media_type, ext = "text/plain; charset=utf-8", "txt"
    disposition = "inline" if fmt == "briefing_html" else "attachment"
    return Response(
        content=raw,
        media_type=media_type,
        headers={"Content-Disposition": f'{disposition}; filename="{_safe_filename(cfg, ext)}"'},
    )


@api.get("/live/briefing/export")
async def export_briefing(
    request: Request,
    session: str = DEFAULT,
    fmt: str = Query("docx", alias="format"),
    prepared_for: str = Query(""),
    prepared_by: str = Query("Arco Intelligence"),
    version: str | None = None,
):
    """Download or open a standalone executive briefing memo (docx, html, email)."""
    mapped = {"docx": "docx", "html": "briefing_html", "briefing_html": "briefing_html", "email": "email", "txt": "email"}.get(
        (fmt or "docx").strip().lower()
    )
    if not mapped:
        return JSONResponse({"error": f"Unsupported briefing format: {fmt}. Use docx, html or email."}, status_code=400)
    return await export_session(session, request, fmt=mapped, prepared_for=prepared_for, prepared_by=prepared_by,
                                version=version)


@api.post("/live/claims/{claim_id}/verify")
async def verify_claim_on_demand(claim_id: str, session: str = DEFAULT):
    """Trigger immediate verification for a specific claim, bypassing automatic search caps."""
    cfg = all_sessions().get(session)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    state = hub.state(session)
    claim = next((c for c in state.get("claims", []) if c.get("id") == claim_id), None)
    if claim is None:
        return JSONResponse({"error": "unknown claim"}, status_code=404)
    hub.publish([{"type": "verify.request", "session": session, "claim_id": claim_id}])
    return {"ok": True, "session": session, "claim_id": claim_id, "status": "queued"}


@api.get("/live/sessions/{session_id}/docs")
async def list_reference_docs(session_id: str):
    """List uploaded BYO ground-truth reference documents for a sitting."""
    if all_sessions().get(session_id) is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    versions = grounding.list_documents(session_id, include_history=True)
    return {"session": session_id, "docs": [r for r in versions if not r.get("superseded")],
            "history": [r for r in versions if r.get("superseded")]}


@api.get("/live/sessions/{session_id}/docs/{doc_id}")
async def reference_text(session_id: str, doc_id: str):
    """Open the exact extracted version in the current sitting, never a newer document with the same title."""
    if not known(session_id) or not grounding.DOCUMENT_ID.fullmatch(doc_id):
        return JSONResponse({"error": "Unknown reference version."}, status_code=404)
    try:
        view = await asyncio.to_thread(grounding.read_document_text, session_id, doc_id)
    except grounding.DocumentMismatch as error:
        return JSONResponse({"error": str(error)}, status_code=409)
    if view is None:
        return JSONResponse({"error": "Unknown reference version."}, status_code=404)
    return Response(view[1], media_type="text/plain", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    })


def _apply_bill_config(session_id: str, new_cfg: SessionConfig | None) -> None:
    rt = runtimes.get(session_id)
    if rt is not None and new_cfg is not None:
        rt.cfg = new_cfg


async def _bill_upload(cfg: SessionConfig, form) -> JSONResponse:
    """The one Bill intake behind `/bill-text` and a Reference Documents upload marked as a Bill."""
    try:
        record, new_cfg = await bill_intake.accept(cfg, bill_intake.form_fields(form), form.get("file"))
    except bill_intake.IntakeError as error:
        return JSONResponse({"error": error.message}, status_code=error.status)
    _apply_bill_config(cfg.id, new_cfg)
    bills = await asyncio.to_thread(bill_preload.status, new_cfg or cfg)
    bus.send({"type": "briefing.inputs", "session": cfg.id})
    return JSONResponse({"ok": True, "doc": record, "bills": bills}, status_code=201)


@api.get("/live/sessions/{session_id}/bills")
async def session_bills(session_id: str):
    """The sitting's Bills as the claim path sees them at its cutoff: resolved prints, the prints to upload (with the
    observed publications the operator can bind an upload to) and the unresolved ones. Never Bill text."""
    cfg = all_sessions().get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    rt = runtimes.get(session_id)
    return {"session": session_id, "bills": await asyncio.to_thread(bill_preload.status, rt.cfg if rt else cfg)}


def _bill_body_too_large(request: Request) -> bool:
    with contextlib.suppress(TypeError, ValueError):
        return int(request.headers.get("content-length") or 0) > bill_intake.MAX_BYTES + MULTIPART_SLACK
    return False


@api.post("/live/sessions/{session_id}/bill-text")
async def upload_bill_text(session_id: str, request: Request):
    """Upload a Bill print (AKN XML, HTML, PDF or text; at most 10 MB and 300 pages) for a sitting: indexed clause by
    clause and listed once in its Reference Documents."""
    cfg = all_sessions().get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    if not (request.headers.get("content-type") or "").lower().startswith("multipart/form-data"):
        return JSONResponse({"error": "Upload the Bill print as multipart/form-data."}, status_code=415)
    if _bill_body_too_large(request):
        return JSONResponse({"error": f"The Bill print exceeds the {bill_intake.MAX_MB:g} MB limit."}, status_code=413)
    form = await request.form(max_files=1, max_fields=20)
    try:
        return await _bill_upload(cfg, form)
    finally:
        await form.close()


@api.post("/live/sessions/{session_id}/docs")
async def upload_reference_doc(session_id: str, request: Request):
    """Attach a ground-truth reference document (PDF, TXT, MD, HTML upload or JSON `{label, text}`) to a sitting.

    A multipart upload with `kind=bill` is a Bill print: the same intake and validation as `/bill-text`."""
    cfg = all_sessions().get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    ctype = (request.headers.get("content-type") or "").lower()
    form = None
    try:
        if ctype.startswith("multipart/form-data"):
            form = await request.form()
            if bill_intake.is_bill_upload(form):
                if _bill_body_too_large(request):
                    return JSONResponse({"error": f"The Bill print exceeds the {bill_intake.MAX_MB:g} MB limit."},
                                        status_code=413)
                return await _bill_upload(cfg, form)
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                return JSONResponse({"error": "Upload a file in the 'file' field."}, status_code=400)
            filename = getattr(upload, "filename", "") or ""
            ext = Path(filename).suffix.lower()
            if ext and ext not in grounding.ALLOWED_EXTENSIONS:
                return JSONResponse(
                    {"error": f"Unsupported document type {ext}. Use PDF, TXT, MD or HTML."},
                    status_code=415,
                )
            raw = await upload.read(grounding.MAX_UPLOAD_BYTES + 1)
            if len(raw) > grounding.MAX_UPLOAD_BYTES:
                return JSONResponse({"error": "Reference document exceeds 15 MB limit."}, status_code=413)
            content_type = getattr(upload, "content_type", "") or ""
            # Under the global parse slot, like Bill prints: one PDF/XML parse at a time across the server.
            text = await run_parse(lambda data, _cancel: grounding.extract_text(
                data, filename=filename, content_type=content_type), raw)
            label = str(form.get("label") or "").strip() or Path(filename).stem or "Reference document"
            publisher = str(form.get("publisher") or "").strip() or "Reference document"
            doc_date = str(form.get("date") or "").strip() or None
            url = str(form.get("url") or "").strip() or None
        else:
            try:
                body = await request.json()
            except ValueError:
                return JSONResponse({"error": "Invalid JSON body."}, status_code=400)
            if not isinstance(body, dict):
                return JSONResponse({"error": "JSON object expected."}, status_code=400)
            if bill_intake.is_bill_upload(body):
                return JSONResponse({"error": "Upload a Bill print as a file (multipart), not as JSON text."},
                                    status_code=400)
            text = str(body.get("text") or "")
            label = str(body.get("label") or "Reference document").strip()
            publisher = str(body.get("publisher") or "Reference document").strip()
            doc_date = str(body.get("date") or "").strip() or None
            url = str(body.get("url") or "").strip() or None
            filename = str(body.get("filename") or "").strip()
        record = await asyncio.to_thread(
            grounding.add_document,
            session_id,
            label=label,
            text=text,
            filename=filename,
            publisher=publisher,
            date=doc_date,
            url=url,
        )
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    except Exception as error:
        return JSONResponse({"error": f"Could not read document: {type(error).__name__}"}, status_code=400)
    finally:
        if form is not None:
            await form.close()
    bus.send({"type": "briefing.inputs", "session": session_id})
    return JSONResponse({"ok": True, "doc": record}, status_code=201)


@api.delete("/live/sessions/{session_id}/docs/{doc_id}")
async def remove_reference_doc(session_id: str, doc_id: str):
    """Remove an uploaded reference document from a sitting."""
    cfg = all_sessions().get(session_id)
    if cfg is None:
        return JSONResponse({"error": "unknown sitting"}, status_code=404)
    # A Bill print: removed from the statute index (and every cache) as well as from the reference list.
    handled, new_cfg = await bill_intake.delete(cfg, doc_id)
    if handled:
        _apply_bill_config(session_id, new_cfg)
    elif not grounding.delete_document(session_id, doc_id):
        return JSONResponse({"error": "unknown document"}, status_code=404)
    bus.send({"type": "briefing.inputs", "session": session_id})
    return {"ok": True, "id": doc_id}


MAX_DOSSIER_BYTES = 25 * 1024 * 1024


def _config_from_dossier(raw: dict, sid: str) -> SessionConfig:
    """A SessionConfig from an exported `session` dict, with the same type repairs as sessions.load_imported,
    a fresh id, and nothing that would reach the microphone, a tab or a file this server does not have."""
    data = {k: v for k, v in raw.items() if k in _sessions._CONFIG_FIELDS}
    if "source_language" not in data and isinstance(raw.get("audio_language"), str):
        data["source_language"] = raw["audio_language"]
    for name in ("title", "house", "date", "clip_start_utc", "chair", "briefing", "source_language", "country",
                 "timezone", "video"):
        if name in data and not isinstance(data[name], str):
            data.pop(name)
    now = datetime.now(dt_timezone.utc)
    data.setdefault("title", "Imported dossier")
    data["title"] = re.sub(r"\s+", " ", data["title"]).strip()[:80] or "Imported dossier"
    data.setdefault("house", "Imported dossier")
    data.setdefault("date", now.date().isoformat())
    data.setdefault("clip_start_utc", now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    data.setdefault("chair", "")
    data.setdefault("briefing", "")
    if data.get("parliamentlive_event") is not None and not isinstance(data["parliamentlive_event"], str):
        data["parliamentlive_event"] = None
    data.setdefault("parliamentlive_event", None)
    if data.get("source_language", "en") not in LANGUAGE_COUNTRIES:
        data.pop("source_language", None)
    if data.get("country", "uk") not in COUNTRY_TIMEZONES:
        data.pop("country", None)
        data.pop("timezone", None)
    video = data.get("video") or ""
    safe_video = bool(video) and video == Path(video).name and not video.startswith(".")
    if not (safe_video and (_sessions.VIDEO_DIR / video).is_file()):
        video = ""
    data["video"] = video
    refs = {}
    if video and isinstance(data.get("voice_refs"), dict):
        for name, ref in data["voice_refs"].items():
            with contextlib.suppress(TypeError, ValueError):
                clip, start, length = ref
                if isinstance(clip, str) and clip == Path(clip).name and (_sessions.VIDEO_DIR / clip).is_file():
                    refs[str(name)] = (clip, float(start), float(length))
    data["voice_refs"] = refs
    data["government_parties"] = tuple(str(p) for p in (data.get("government_parties") or ()) if isinstance(p, str))
    for name in ("stance_labels", "vote_keywords", "context_bias", "output_languages", "script"):
        if name in data:
            if not isinstance(data[name], (list, tuple)):
                data.pop(name)
            else:
                data[name] = tuple(data[name])
    for name in ("topics", "speaker_cues"):
        if name in data:
            if not isinstance(data[name], (list, tuple)):
                data.pop(name)
            else:
                data[name] = tuple(tuple(t) for t in data[name] if isinstance(t, (list, tuple)))
    data["participants"] = tuple(p for p in (data.get("participants") or ()) if isinstance(p, dict)
                                 and isinstance(p.get("name"), str) and p["name"].strip())
    for name in ("portraits", "participant_parties", "translation_glossary"):
        value = data.get(name)
        data[name] = {str(k): v for k, v in value.items() if isinstance(v, str)} if isinstance(value, dict) else {}
    data["portraits"] = {k: safe for k, v in data["portraits"].items()
                         if (safe := _safe_local_or_http_url(v))}
    if "lane_labels" in data and data["lane_labels"] is not None:
        data["lane_labels"] = tuple(data["lane_labels"]) if isinstance(data["lane_labels"], (list, tuple)) else None
    if not isinstance(data.get("workspace_id", "default"), str) or not data.get("workspace_id", "default"):
        data.pop("workspace_id", None)
    if data.get("owner_id") is not None and not isinstance(data["owner_id"], str):
        data["owner_id"] = str(data["owner_id"])
    for name in ("vote_window_days",):
        if name in data and (not isinstance(data[name], int) or isinstance(data[name], bool)):
            data.pop(name)
    if "start_at" in data and (not isinstance(data["start_at"], (int, float)) or isinstance(data["start_at"], bool)):
        data.pop("start_at")
    for name in ("live", "uk_commons"):
        if name in data:
            data[name] = bool(data[name])
    data.update(id=sid, imported=True, mic=False, tab_audio=False, live=False)
    return SessionConfig(**data)


async def _read_capped(chunks, limit: int) -> bytes | None:
    """All of `chunks` (an async iterator of bytes), or None as soon as it passes `limit` bytes."""
    buf = bytearray()
    async for chunk in chunks:
        buf += chunk
        if len(buf) > limit:
            return None
    return bytes(buf)


def _sanitize_import_event(ev: dict, session_id: str) -> dict:
    clean = {**ev, "session": session_id}
    etype = clean.get("type")
    if etype == "check" and isinstance(clean.get("sources"), list):
        kept = []
        for src in clean["sources"]:
            if isinstance(src, dict) and (safe_url := _safe_http_url(src.get("url"))):
                kept.append({**src, "url": safe_url})
        clean["sources"] = kept
    elif etype == "speaker" and "photo" in clean:
        if (safe_photo := _safe_local_or_http_url(clean.get("photo"))):
            clean["photo"] = safe_photo
        else:
            clean.pop("photo", None)
    elif etype == "division" and "source" in clean:
        if (safe_src := _safe_http_url(clean.get("source"))):
            clean["source"] = safe_src
        else:
            clean.pop("source", None)
    return clean


@api.post("/live/sessions/import-dossier")
async def import_dossier(request: Request):
    """Bring in a dossier exported from /live/sessions/{id}/export (JSON body, or a multipart `file`)."""
    if not _same_origin_ok(request.headers):
        return JSONResponse({"error": "Cross-site dossier imports are not allowed."}, status_code=403)
    too_large = JSONResponse({"error": "The dossier is too large (25 MB at most)."}, status_code=413)
    with contextlib.suppress(TypeError, ValueError):
        if int(request.headers.get("content-length") or 0) > MAX_DOSSIER_BYTES + MULTIPART_SLACK:
            return too_large
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "multipart/form-data":
        form = await request.form()
        try:
            upload = form.get("file")
            if upload is None or isinstance(upload, str) or not hasattr(upload, "read"):
                return JSONResponse({"error": "Attach the dossier as `file`."}, status_code=400)

            async def file_chunks():
                while chunk := await upload.read(UPLOAD_CHUNK):
                    yield chunk
            raw = await _read_capped(file_chunks(), MAX_DOSSIER_BYTES)
        finally:
            await form.close()
    elif content_type and content_type != "application/json":
        return JSONResponse({"error": "Send JSON or multipart/form-data."}, status_code=415)
    else:
        raw = await _read_capped(request.stream(), MAX_DOSSIER_BYTES)
    if raw is None:
        return too_large
    try:
        payload = json.loads(raw)
    except ValueError:
        return JSONResponse({"error": "The dossier is not valid JSON."}, status_code=400)
    if (not isinstance(payload, dict) or payload.get("schema") != "despatch.dossier.v1"
            or not isinstance(payload.get("session"), dict)):
        return JSONResponse({"error": "This is not a Despatch dossier (schema despatch.dossier.v1)."}, status_code=400)
    events = payload.get("events")
    if events is None:
        events = []
    if not isinstance(events, list):
        return JSONResponse({"error": "The dossier's events must be a list."}, status_code=400)

    now = datetime.now(dt_timezone.utc)
    title = payload["session"].get("title") if isinstance(payload["session"].get("title"), str) else ""
    sid = catalog.unique_session_id(f"{now:%Y-%m-%d}-dossier-{catalog.slug(title or '') or 'sitting'}-{now:%H%M%S}")
    try:
        cfg = _config_from_dossier(payload["session"], sid)
    except (ValueError, TypeError, KeyError) as error:
        return JSONResponse({"error": f"The dossier's sitting is not valid: {error}"}, status_code=400)

    valid_events = []
    original = ClaimState()
    for ev in events:
        if not isinstance(ev, dict) or ev.get("type") in ("session.reset", *EPHEMERAL):
            continue
        clean = _sanitize_import_event(ev, sid)
        if validate_event(clean) is not None:
            continue
        if ev["type"] in ("claim", "claim.retract", "evidence.cutoff"):
            original.apply_evidence(ev)
        elif ev["type"] == "check" and ev.get("claim_fp"):
            # The session id participates in the digest. Only rebind a verified original pair.
            claim = original.claims.get(ev["claim_id"])
            if claim and original.accepts_check(ev):
                clean["claim_fp"] = full_claim_fingerprint({**claim, "session": sid})[:16]
        valid_events.append(clean)

    cfg.save()
    try:
        if any(e.get("session") == sid for e in hub.events):     # an old log under the same id starts clean
            hub.publish([{"type": "session.reset", "session": sid}])
            hub.sessions[sid] = SessionState(sid)
        if valid_events:
            hub.publish(valid_events)
    except ValueError as error:
        with contextlib.suppress(OSError):
            (_sessions.IMPORTED / f"{sid}.json").unlink(missing_ok=True)
        return JSONResponse({"error": f"The dossier's events could not be loaded: {error}"}, status_code=400)
    revisions.seed_from_events(valid_events, session=sid)
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    duration = summary.get("duration_s")
    if cfg.video:
        await _media_meta(cfg)
    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0:
        with contextlib.suppress(Exception):
            archive.set_media_meta(sid, duration_s=float(duration), workspace_id=cfg.workspace_id)
    try:
        archive.sync_from_hub(hub, all_sessions())
    except Exception as error:
        log.warning("archive sync failed: %s", error)
    return {"session": sid, "title": cfg.title, "events": len(valid_events)}


# -- background jobs (imports, batch analyses) -----------------------------------------------------
@api.get("/live/jobs")
async def list_jobs():
    return {"jobs": jobs.list_jobs()}


@api.get("/live/jobs/stream")
async def jobs_stream(request: Request):
    """Server-sent events: every job now, then each job again whenever it changes."""
    queue = jobs.subscribe()

    async def events():
        try:
            yield ": connected\n\n"
            for job in reversed(jobs.list_jobs()):
                yield f"data: {json.dumps(job, ensure_ascii=False, default=str)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    job = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"data: {json.dumps(job, ensure_ascii=False, default=str)}\n\n"
        finally:
            jobs.unsubscribe(queue)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@api.post("/live/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    updated = await jobs.cancel_and_wait(job_id)
    if updated is None:
        return JSONResponse({"error": "no such job"}, status_code=404)
    return {"job": dict(updated)}


# -- audio in ------------------------------------------------------------------------------
def stream_error(error: BaseException) -> dict:
    """What the page hears when the live stream fails. `code` is what it translates and acts on:
    "auth" (the transcription service refused the key, so retrying won't help) or "stopped"."""
    chain, seen = [], error
    while seen is not None and len(chain) < 5:
        chain.append(seen)
        seen = seen.__cause__ or seen.__context__
    rejected = any(getattr(getattr(e, "response", None), "status_code", None) in (401, 403)
                   or re.search(r"\bHTTP 40[13]\b|unauthori[sz]ed|forbidden|invalid api key", str(e), re.I) for e in chain)
    code = "auth" if rejected else "stopped"
    message = ("The transcription service rejected the API key. Check MISTRAL_API_KEY and restart the server."
               if rejected else f"The live connection stopped ({type(error).__name__}). Press play to reconnect.")
    return {"type": "error", "code": code, "message": message}


@api.websocket("/live/audio")
async def audio(ws: WebSocket):
    if not _same_origin_ok(ws.headers):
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
        if jobs.active_for_session(session) is not None:
            await ws.send_json({"type": "error", "code": "busy",
                                "message": "Batch analysis is running for this sitting."})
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
            await ws.send_json(stream_error(error))
    finally:
        with contextlib.suppress(Exception):
            await ws.close()


api.mount("/media", StaticFiles(directory=VIDEO_DIR, check_dir=False), name="media")
api.mount("/faces", StaticFiles(directory=FACES_DIR), name="faces")
THUMBS_DIR.mkdir(parents=True, exist_ok=True)
api.mount("/thumbs", StaticFiles(directory=THUMBS_DIR, check_dir=False), name="thumbs")


class _NoCacheStaticFiles(StaticFiles):
    """The dashboard's own files: browsers revalidate them, so a deploy is never hidden behind a stale app.js."""

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


api.mount("/", _NoCacheStaticFiles(directory=ROOT / "web", html=True), name="web")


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
    host = os.getenv("DESPATCH_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost") and INDIVIDUAL != "1" and not os.getenv("DESPATCH_ACCESS_KEY"):
        raise SystemExit("DESPATCH_HOST exposes the server: enable individual access or set DESPATCH_ACCESS_KEY")
    uvicorn.run(api, host=host, port=args.port, log_level="warning", timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
