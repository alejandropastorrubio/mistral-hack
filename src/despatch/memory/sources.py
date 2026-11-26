"""Where the sittings' events come from.

- `HubSource`: the running server's hub, read only through its public API (`session_events`, and the
  list of sessions it knows). Works with whichever backend keeps the log (SQLite, JSONL, Postgres).
- `LogSource`: hub log files on disk (`.sqlite3` or `.jsonl`), read from a private copy so the
  original is never opened for writing (a WAL database would otherwise be checkpointed). Used by the
  command line to index several servers' logs at once.

A source answers `sessions()`, `events(session)` and `signature(session)`: the signature changes
whenever a sitting gets new events, so only those sittings are re-indexed.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Protocol


class Source(Protocol):
    def sessions(self) -> list[str]: ...
    def events(self, session: str) -> list[dict]: ...
    def signature(self, session: str) -> str: ...


def sitting_meta(session: str) -> dict:
    """Title, date and house of a sitting from its configuration, when the server knows it."""
    try:
        from despatch.live.sessions import all_sessions
        cfg = all_sessions().get(session)
    except Exception:       # a broken imported sitting must not stop indexing
        cfg = None
    if not cfg:
        return {}
    return {"title": cfg.title, "date": cfg.date, "house": cfg.house, "mic": cfg.mic}


class HubSource:
    def __init__(self, hub):
        self.hub = hub

    def sessions(self) -> list[str]:
        ids = getattr(self.hub, "session_ids", None)
        if callable(ids):
            return list(ids())
        return list(getattr(self.hub, "sessions", {}).keys())

    def events(self, session: str) -> list[dict]:
        return list(self.hub.session_events(session))

    def signature(self, session: str) -> str:
        count = getattr(self.hub, "session_event_count", None)
        if callable(count):
            return str(count(session))
        return str(len(self.hub.session_events(session)))


def _read_log(path: Path) -> list[dict]:
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / path.name
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copyfile(src, Path(str(copy) + suffix))
        db = sqlite3.connect(copy)
        try:
            return [json.loads(body) for (body,) in db.execute("SELECT body FROM events ORDER BY seq")]
        finally:
            db.close()


class LogSource:
    """Several hub logs at once. A sitting found in more than one log is taken from the log where it
    has the most analysis after its last reset (speeches, points, Q→A, promises): the fullest version."""

    def __init__(self, paths: list[Path]):
        self.by_session: dict[str, list[dict]] = {}
        self.origin: dict[str, str] = {}
        for path in paths:
            grouped: dict[str, list[dict]] = {}
            for ev in _read_log(Path(path)):
                if isinstance(ev, dict) and ev.get("session"):
                    grouped.setdefault(ev["session"], []).append(ev)
            for session, events in grouped.items():
                if _weight(events) >= _weight(self.by_session.get(session, [])):
                    self.by_session[session] = events
                    self.origin[session] = str(path)

    def sessions(self) -> list[str]:
        return list(self.by_session)

    def events(self, session: str) -> list[dict]:
        return self.by_session.get(session, [])

    def signature(self, session: str) -> str:
        return f"{self.origin.get(session)}:{len(self.by_session.get(session, []))}"


def _weight(events: list[dict]) -> int:
    last = max((i for i, e in enumerate(events) if e.get("type") == "session.reset"), default=-1)
    return len({(e["type"], e["id"]) for e in events[last + 1:]
                if e.get("type") in ("turn", "claim", "qa", "commitment") and e.get("id")})
