"""Replayable ASR fixtures: what Voxtral heard, so speaker identity can be iterated offline.

A fixture is one stretch of a sitting as the live server saw it:
- every transcription segment Voxtral emitted: `[t, voice label, text, position]` (`t` = when it was
  said, seconds from second 0 of the sitting; `position` = how much audio had been sent by then);
- the official floor log of the event (all entries; replay only reveals them as time passes);
- the call list (`GetShareVideo.stacks`) and the sitting's config and voice library names.

Recording (no extra API calls: it only writes what the live chain already receives):

    DESPATCH_RECORD=1 DESPATCH_PORT=8098 DESPATCH_FACTCHECK=0 uv run --no-sync python -m despatch.live
    curl -X POST :8098/live/ingest/start -d '{"session": "...", "offset": 0, "until": 900, "record": true}'

(`DESPATCH_RECORD=1` records every stream; `"record": true` on `/live/ingest/start` records that one.)
Files land in `_local/eval/fixtures/<session>@<offset>.jsonl` (gitignored).

Replaying runs the TurnBuilder with no network and no API, deterministically:

    from despatch.eval.fixtures import load, replay
    turns = asyncio.run(replay(load(path)))
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path

from despatch.live.feeds import FloorEntry, ParliamentLiveLog, parse_label
from despatch.live.sessions import ROOT, SessionConfig

FIXTURES = ROOT / "_local/eval/fixtures"
TICK = 0.5          # the live server advances the builder every 0.5 s


class Recorder:
    """Appends what one audio stream produced to a fixture file. Cheap; never raises into the chain."""

    def __init__(self, path: Path):
        self.path = path
        self.out = path.open("w")

    @classmethod
    def maybe(cls, cfg: SessionConfig, offset: float, source: str, voices, feed, forced: bool = False) -> "Recorder | None":
        if not (forced or os.getenv("DESPATCH_RECORD", "0") not in ("", "0")):
            return None
        FIXTURES.mkdir(parents=True, exist_ok=True)
        rec = cls(FIXTURES / f"{cfg.id}@{int(offset)}.jsonl")
        rec.write({"kind": "header", "version": 1, "session": cfg.id, "offset": offset, "source": source,
                   "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "config": json.loads(json.dumps(asdict(cfg))), "voices": sorted(voices)})
        rec.floor(feed)
        return rec

    def write(self, row: dict):
        try:
            self.out.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.out.flush()
        except (OSError, ValueError, TypeError):
            pass

    def segment(self, t: float, voice: str | None, text: str, position: float):
        self.write({"kind": "seg", "t": round(t, 3), "voice": voice, "text": text, "pos": round(position, 3)})

    def floor(self, feed):
        """The whole log as known now (a live log grows: it is written again at the end)."""
        if feed is None:
            return
        self.write({"kind": "floor", "entries": [asdict(e) for e in feed.entries],
                    "call_list": list(getattr(feed, "call_list", []) or [])})

    def close(self, position: float, reason: str, feed=None):
        self.floor(feed)
        self.write({"kind": "end", "position": round(position, 3), "reason": reason})
        self.out.close()


# ------------------------------------------------------------------------------------ loading
class Fixture:
    def __init__(self, path: Path):
        self.path = path
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        head = next(r for r in rows if r["kind"] == "header")
        self.session: str = head["session"]
        self.offset: float = head["offset"]
        self.source: str = head.get("source", "")
        self.voices: list[str] = head.get("voices", [])
        raw = dict(head["config"])
        names = {f.name for f in fields(SessionConfig)}
        raw = {k: v for k, v in raw.items() if k in names}
        raw["voice_refs"] = {k: tuple(v) for k, v in raw.get("voice_refs", {}).items()}
        for name in ("government_parties", "stance_labels", "vote_keywords", "context_bias", "participants", "script"):
            raw[name] = tuple(raw.get(name) or ())
        raw["topics"] = tuple(tuple(t) for t in raw.get("topics") or ())
        raw["speaker_cues"] = tuple(tuple(c) for c in raw.get("speaker_cues") or ())
        self.cfg = SessionConfig(**raw)
        floors = [r for r in rows if r["kind"] == "floor"]
        self.floor: list[dict] = floors[-1]["entries"] if floors else []
        self.call_list: list[str] = floors[-1].get("call_list", []) if floors else []
        self.has_feed = bool(floors)
        self.segments = [(r["t"], r["voice"], r["text"], r["pos"]) for r in rows if r["kind"] == "seg"]
        end = next((r for r in reversed(rows) if r["kind"] == "end"), None)
        self.end = end["position"] if end else (self.segments[-1][3] if self.segments else self.offset)
        self.end_reason = end["reason"] if end else "end of recording"

    @property
    def name(self) -> str:
        return self.path.stem

    def feed(self) -> ParliamentLiveLog | None:
        if not self.has_feed:
            return None
        log = ParliamentLiveLog(self.cfg.parliamentlive_event or "", self.cfg.clip_start_utc)
        # labels are parsed again, so a better parser applies to old recordings too
        log.entries = sorted((FloorEntry(t=e["t"], utc=e["utc"], label=e["label"], member_id=e.get("member_id"),
                                         **parse_label(e["label"])) for e in self.floor), key=lambda e: e.t)
        log.call_list = list(self.call_list)
        return log

    def span(self) -> tuple[float, float]:
        return self.offset, self.end


def load(path: Path | str) -> Fixture:
    return Fixture(Path(path))


def all_fixtures(folder: Path = FIXTURES) -> list[Fixture]:
    return [Fixture(p) for p in sorted(folder.glob("*.jsonl"))]


# ------------------------------------------------------------------------------------ replay
def side_of(cfg: SessionConfig, who) -> str:
    """Same rule as the live server (server.Runtime.side_of)."""
    if cfg.mic:
        side = (cfg.participant(who.name) or {}).get("side")
        return {"for": "government", "against": "opposition", "neutral": "chair"}.get(side, "unknown")
    if who.kind == "chair":
        return "chair"
    if who.kind == "unknown" or not who.party:
        return "unknown"
    return "government" if who.party in cfg.government_parties else "opposition"


async def replay(fx: Fixture, builder_cls=None, **builder_kw) -> list[dict]:
    """Run the turn builder over a fixture exactly as the live server would, with no network."""
    from despatch.live.turns import TurnBuilder, chair_title
    builder_cls = builder_cls or TurnBuilder
    cfg = fx.cfg
    feed = fx.feed()
    used: set[str] = set()
    out: list[dict] = []

    def next_id(t: float) -> str:
        ms = max(0, round(t * 1000))
        while f"t_{ms:08d}" in used:
            ms += 1
        used.add(f"t_{ms:08d}")
        return f"t_{ms:08d}"

    async def on_open(turn):
        pass

    async def on_close(event, turn):
        out.append(event)

    builder = builder_cls(cfg.id, feed, set(fx.voices), next_id, lambda who: side_of(cfg, who), on_open, on_close,
                          participant_parties=cfg.participant_parties,
                          moderator=None if cfg.uk_commons else cfg.chair, speaker_cues=cfg.speaker_cues,
                          **({"chair_name": cfg.chair or "Mr Speaker", "chair_title": chair_title(cfg.house)}
                             if builder_cls is TurnBuilder else {}), **builder_kw)
    builder.script = list(cfg.script)
    clock = fx.offset

    async def tick_to(position: float):
        nonlocal clock
        while clock + TICK <= position:
            clock += TICK
            await builder.advance(clock)
            if builder.active and feed and feed.in_division(clock):
                await builder.flush(clock, "division")

    for t, voice, text, pos in fx.segments:
        await tick_to(pos)
        builder.add(voice, text, t)
        await builder.advance(pos)
    await tick_to(fx.end)
    await builder.flush(fx.end, fx.end_reason)
    return out


def replay_sync(fx: Fixture, **kw) -> list[dict]:
    return asyncio.run(replay(fx, **kw))


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        fx = load(p)
        for ev in replay_sync(fx):
            print(f"{ev['t_start']:7.1f}-{ev['t_end']:7.1f} {ev['speaker'][:30]:30} {ev['text'][:70]}")
