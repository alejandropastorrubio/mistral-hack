"""Estado del hub: el log de eventos en orden y la foto de cada sesión.

Los eventos se guardan tal cual llegan (no se les añade nada). Cada uno recibe un
número de secuencia (`seq`, empieza en 1) que el stream manda como `id:` de SSE, para
poder reconectar sin perder nada.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

from despatch.graph.reducer import apply_patch, as_sorted, empty

# Campos mínimos para poder colocar cada tipo en la foto (README §3).
REQUIRED = {
    "turn": ("id",),
    "claim": ("id",),
    "claim.retract": ("id",),
    "check": ("claim_id",),
}


def validate(event) -> str | None:
    """Motivo por el que un evento no es válido, o None."""
    if not isinstance(event, dict):
        return "cada evento tiene que ser un objeto JSON"
    if not isinstance(event.get("type"), str) or not event["type"]:
        return "falta 'type'"
    if not isinstance(event.get("session"), str) or not event["session"]:
        return f"{event['type']}: falta 'session'"
    missing = [k for k in REQUIRED.get(event["type"], ()) if not event.get(k)]
    return f"{event['type']}: falta {', '.join(missing)}" if missing else None


class SessionState:
    """Foto de una sesión: lo que necesita un dashboard que se recarga."""

    def __init__(self, session: str):
        self.session = session
        self.turns: dict[str, dict] = {}    # id -> última pasada
        self.claims: dict[str, dict] = {}   # id -> claim activo
        self.checks: dict[str, dict] = {}   # claim_id -> último check
        self.graph = empty()

    def apply(self, event: dict) -> None:
        kind = event["type"]
        if kind == "turn":
            self.turns[event["id"]] = event
        elif kind == "claim":
            self.claims[event["id"]] = event
        elif kind == "claim.retract":
            self.claims.pop(event["id"], None)
            self.checks.pop(event["id"], None)
        elif kind == "check":
            self.checks[event["claim_id"]] = event
        elif kind == "graph.patch":
            apply_patch(self.graph, event)

    def snapshot(self, seq: int) -> dict:
        return {
            "session": self.session,
            "seq": seq,
            "turns": sorted(self.turns.values(), key=lambda t: (t.get("t_start") or 0, t["id"])),
            "claims": sorted(self.claims.values(), key=lambda c: (c.get("t_audio") or 0, c["id"])),
            "checks": sorted(self.checks.values(), key=lambda k: k["claim_id"]),
            "graph": as_sorted(self.graph),
        }


class Subscription:
    def __init__(self, types: set[str] | None, session: str | None):
        self.types, self.session = types, session
        self.queue: asyncio.Queue[tuple[int, dict]] = asyncio.Queue()

    def wants(self, event: dict) -> bool:
        return ((self.types is None or event["type"] in self.types)
                and (self.session is None or event["session"] == self.session))


class Hub:
    """Ordered, durable event log.

    `log_path` ending in `.jsonl` keeps the original append-only file; any other suffix (e.g.
    `.sqlite3`) uses SQLite in WAL mode: every event is committed before it is fanned out, a crash
    loses nothing, and `import_jsonl` brings an old log across once.
    """

    def __init__(self, log_path: Path | None = None, import_jsonl: Path | None = None):
        self.events: list[dict] = []        # events[seq - 1]
        self.sessions: dict[str, SessionState] = {}
        self._subs: set[Subscription] = set()
        self._log = None
        self._db: sqlite3.Connection | None = None
        if not log_path:
            return
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.suffix == ".jsonl":
            if log_path.exists():           # reanudar tras reiniciar el hub
                for line in log_path.read_text().splitlines():
                    if line.strip():
                        self._store(json.loads(line))
            self._log = log_path.open("a", encoding="utf-8")
            return
        self._db = sqlite3.connect(log_path, isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("""CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY, session TEXT NOT NULL, type TEXT NOT NULL,
            ref TEXT, at REAL NOT NULL, body TEXT NOT NULL)""")
        self._db.execute("CREATE INDEX IF NOT EXISTS events_session ON events(session, seq)")
        self._db.execute("CREATE INDEX IF NOT EXISTS events_ref ON events(session, type, ref)")
        for (body,) in self._db.execute("SELECT body FROM events ORDER BY seq"):
            self._store(json.loads(body))
        if not self.events and import_jsonl and import_jsonl.exists():
            old = [json.loads(line) for line in import_jsonl.read_text().splitlines() if line.strip()]
            self._persist(old)
            for event in old:
                self._store(event)

    def _persist(self, events: list[dict]) -> None:
        if not self._db or not events:
            return
        now, first = time.time(), self.seq + 1
        rows = [(first + i, e["session"], e["type"], str(e.get("id") or e.get("claim_id") or ""), now,
                 json.dumps(e, ensure_ascii=False)) for i, e in enumerate(events)]
        with self._db:
            self._db.execute("BEGIN")
            self._db.executemany("INSERT INTO events(seq, session, type, ref, at, body) VALUES (?,?,?,?,?,?)", rows)

    def close(self) -> None:
        if self._db:
            self._db.close()
        if self._log:
            self._log.close()

    def session_events(self, session: str) -> list[dict]:
        return [e for e in self.events if e.get("session") == session]

    @property
    def seq(self) -> int:
        return len(self.events)

    def publish(self, events: list[dict]) -> list[int]:
        """Valida todos y luego los publica en orden (todo o nada)."""
        for event in events:
            if (error := validate(event)) is not None:
                raise ValueError(error)
        self._persist(events)               # durable first, then visible
        seqs = []
        for event in events:
            seq = self._store(event)
            if self._log:
                self._log.write(json.dumps(event, ensure_ascii=False) + "\n")
            for sub in self._subs:
                if sub.wants(event):
                    sub.queue.put_nowait((seq, event))
            seqs.append(seq)
        if self._log:
            self._log.flush()
        return seqs

    def _store(self, event: dict) -> int:
        self.events.append(event)
        session = self.sessions.get(event["session"])
        if session is None:
            session = self.sessions[event["session"]] = SessionState(event["session"])
        session.apply(event)
        return self.seq

    def since(self, seq: int, sub: Subscription) -> list[tuple[int, dict]]:
        """Eventos posteriores a `seq` que le interesan a `sub` (para reconectar)."""
        return [(i, e) for i, e in enumerate(self.events[seq:], start=seq + 1) if sub.wants(e)]

    def resume(self, since: int | None, sub: Subscription) -> tuple[list[tuple[int, dict]], int]:
        """Lo pendiente para quien (re)conecta y el seq a partir del cual seguir en directo.

        Un `since` mayor que el seq actual viene de un hub anterior reiniciado sin --log: todo
        lo de este hub es nuevo para ese cliente, así que se le manda desde el principio.
        """
        if since is None:
            return [], self.seq
        since = 0 if since > self.seq else max(since, 0)
        backlog = self.since(since, sub)
        return backlog, backlog[-1][0] if backlog else since

    def subscribe(self, types: set[str] | None, session: str | None) -> Subscription:
        sub = Subscription(types, session)
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def state(self, session: str | None = None) -> dict:
        if session is not None:
            return (self.sessions.get(session) or SessionState(session)).snapshot(self.seq)
        return {"seq": self.seq,
                "sessions": {s: st.snapshot(self.seq) for s, st in self.sessions.items()}}
