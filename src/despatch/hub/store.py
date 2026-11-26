"""Estado del hub: el log de eventos en orden y la foto de cada sesión.

Los eventos se guardan tal cual llegan (no se les añade nada). Cada uno recibe un
número de secuencia (`seq`, empieza en 1) que el stream manda como `id:` de SSE, para
poder reconectar sin perder nada.
"""

from __future__ import annotations

import asyncio
import bisect
import json
from pathlib import Path

from despatch.graph.reducer import apply_patch, as_sorted, empty

from .backends import natural_key, open_log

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


SNAPSHOT_VERSION = 1                 # bump when SessionState changes shape: older snapshots are ignored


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
        if kind == "session.reset":          # the sitting starts again (POST /live/reset)
            self.__init__(self.session)
        elif kind == "turn":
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

    def dump(self) -> dict:
        """Everything needed to rebuild this state (a snapshot row, A4)."""
        return {"version": SNAPSHOT_VERSION, "turns": self.turns, "claims": self.claims, "checks": self.checks,
                "graph": as_sorted(self.graph)}

    @classmethod
    def restore(cls, session: str, body: dict) -> "SessionState":
        state = cls(session)
        state.turns, state.claims, state.checks = dict(body["turns"]), dict(body["claims"]), dict(body["checks"])
        apply_patch(state.graph, {"add_nodes": body["graph"]["nodes"], "add_edges": body["graph"]["edges"]})
        return state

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
    """Ordered, durable event log with an in-memory view of it.

    The log lives in one of the backends in `backends.py`: `database_url` (Postgres, A4) wins;
    otherwise `log_path` ending in `.jsonl` keeps the original append-only file and any other suffix
    (e.g. `.sqlite3`) uses SQLite in WAL mode. Every event is stored before it is fanned out, a crash
    loses nothing, and `import_jsonl` brings an old JSONL log across once (into an empty log).

    An event can carry an idempotency key (see `publish`): stored once, however often it is sent.
    `hub.jobs` is the durable job table in the same store (A5, `jobs.py`).
    """

    SNAPSHOT_EVERY = 500            # events per sitting between two snapshots

    def __init__(self, log_path: Path | None = None, import_jsonl: Path | None = None,
                 database_url: str | None = None):
        self.events: list[dict] = []        # in seq order; seqs[i] is the seq of events[i]
        self.seqs: list[int] = []
        self.sessions: dict[str, SessionState] = {}
        self._keys: dict[str, int] = {}     # idempotency key -> seq
        self._subs: set[Subscription] = set()
        self._since_snapshot: dict[str, int] = {}
        self.backend = open_log(log_path, database_url)
        self.jobs = self.backend.jobs
        snapshots = {s: (seq, body) for s, (seq, body) in self.backend.snapshots().items()
                     if body.get("version") == SNAPSHOT_VERSION}
        for session, (_, body) in snapshots.items():
            self.sessions[session] = SessionState.restore(session, body)
        for seq, event, key in self.backend.load():
            snap = snapshots.get(event.get("session"))
            self._store(seq, event, key, apply=not snap or seq > snap[0])
        if not self.events and import_jsonl and import_jsonl.exists():
            old = [json.loads(line) for line in import_jsonl.read_text().splitlines() if line.strip()]
            self.import_events(old)

    @property
    def _db(self):                          # the SQLite connection, for code that used to reach it
        return getattr(self.backend, "db", None)

    def close(self) -> None:
        for session in list(self._since_snapshot):
            self.snapshot(session)
        self.backend.close()

    def session_events(self, session: str) -> list[dict]:
        return [e for e in self.events if e.get("session") == session]

    @property
    def seq(self) -> int:
        return self.seqs[-1] if self.seqs else 0

    def publish(self, events: list[dict], keys: list[str | None] | None = None) -> list[int]:
        """Valida todos y luego los publica en orden (todo o nada).

        `keys[i]` is an optional idempotency key for `events[i]`; an event with a `rev` gets
        `session:type:id:rev`. An event whose key is already stored is not stored or fanned out
        again; its seq in the result is the one of the first copy."""
        for event in events:
            if (error := validate(event)) is not None:
                raise ValueError(error)
        keys = list(keys) if keys else [None] * len(events)
        if len(keys) != len(events):
            raise ValueError("one key per event")
        keys = [k or natural_key(e) for e, k in zip(events, keys)]
        self._catch_up()
        fresh, plan = [], []                # plan[i]: index in `fresh`, or None for a known key
        for event, key in zip(events, keys):
            if key and (key in self._keys or any(k == key for _, k in fresh)):
                plan.append(None)
                continue
            plan.append(len(fresh))
            fresh.append((event, key))
        seqs: list[int | None] = []
        if fresh:
            missed, seqs = self.backend.append(fresh, self.seq)     # durable first, then visible
            self._absorb(missed)
            for (event, key), seq in zip(fresh, seqs):
                if seq is not None:                 # None: another process stored that key first
                    self._store(seq, event, key)
        return [seqs[i] if i is not None and seqs[i] is not None else self._keys.get(key)
                for i, key in zip(plan, keys)]

    def import_events(self, events: list[dict], keys: list[str | None] | None = None, batch: int = 1000) -> int:
        """Bring events from an old log across as they were (not validated again); events whose key is
        already stored are skipped, so an interrupted import can simply be run again. Returns how many
        were stored."""
        keys = list(keys) if keys else [None] * len(events)
        rows = [(e, k) for e, k in zip(events, keys) if not k or k not in self._keys]
        stored = 0
        for i in range(0, len(rows), batch):
            self._catch_up()
            chunk = rows[i:i + batch]
            missed, seqs = self.backend.append(chunk, self.seq)
            self._absorb(missed)
            for (event, key), seq in zip(chunk, seqs):
                if seq is not None:
                    self._store(seq, event, key)
                    stored += 1
        return stored

    def _store(self, seq: int, event: dict, key: str | None = None, apply: bool = True) -> int:
        self.events.append(event)
        self.seqs.append(seq)
        if key:
            self._keys[key] = seq
        session = self.sessions.get(event["session"])
        if session is None:
            session = self.sessions[event["session"]] = SessionState(event["session"])
        if apply:
            session.apply(event)
            n = self._since_snapshot[event["session"]] = self._since_snapshot.get(event["session"], 0) + 1
            if n >= self.SNAPSHOT_EVERY:
                self.snapshot(event["session"])
        for sub in self._subs:
            if sub.wants(event):
                sub.queue.put_nowait((seq, event))
        return seq

    def _absorb(self, rows) -> None:
        for seq, event, key in rows:
            if seq > self.seq:
                self._store(seq, event, key)

    def _catch_up(self) -> None:
        """Apply what other processes stored (Postgres); a no-op for single-writer backends."""
        if self.backend.shared:
            self._absorb(self.backend.catch_up(self.seq))

    def snapshot(self, session: str) -> None:
        """Keep this sitting's state, so a restart applies only the events after it."""
        state = self.sessions.get(session)
        if state is not None:
            self.backend.save_snapshot(session, self.seq, state.dump())
        self._since_snapshot.pop(session, None)

    def since(self, seq: int, sub: Subscription) -> list[tuple[int, dict]]:
        """Eventos posteriores a `seq` que le interesan a `sub` (para reconectar)."""
        start = bisect.bisect_right(self.seqs, seq)
        return [(s, e) for s, e in zip(self.seqs[start:], self.events[start:]) if sub.wants(e)]

    def resume(self, since: int | None, sub: Subscription) -> tuple[list[tuple[int, dict]], int]:
        """Lo pendiente para quien (re)conecta y el seq a partir del cual seguir en directo.

        Un `since` mayor que el seq actual viene de un hub anterior reiniciado sin --log: todo
        lo de este hub es nuevo para ese cliente, así que se le manda desde el principio.
        """
        self._catch_up()
        if since is None:
            return [], self.seq
        since = 0 if since > self.seq else max(since, 0)
        backlog = self.since(since, sub)
        return backlog, backlog[-1][0] if backlog else since

    def subscribe(self, types: set[str] | None, session: str | None) -> Subscription:
        sub = Subscription(types, session)
        self._subs.add(sub)
        self.backend.start_listener(self._catch_up)     # Postgres: events from other processes too
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def state(self, session: str | None = None) -> dict:
        if session is not None:
            return (self.sessions.get(session) or SessionState(session)).snapshot(self.seq)
        return {"seq": self.seq,
                "sessions": {s: st.snapshot(self.seq) for s, st in self.sessions.items()}}
