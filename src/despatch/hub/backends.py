"""Where the hub keeps its events: one interface, four backends (A4).

    memory    nothing on disk (tests, a throwaway hub)
    jsonl     the original append-only file
    sqlite    one file per server, WAL mode (the default for `python -m despatch.live`)
    postgres  `DESPATCH_DATABASE_URL`: an append-only `events` table, snapshots per sitting,
              LISTEN/NOTIFY so several processes see each other's events, and the jobs table (A5)

Every backend gives each stored event a `seq` (strictly increasing, the SSE `id:`) and honours an
idempotency key: an event whose key is already stored is not stored again, and the caller gets the
seq of the first copy. Keys are `session:type:id:rev` when the event carries a `rev` (A3), or one the
publisher passes explicitly (`Idempotency-Key` on POST /hub/events, or a durable job's own key).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Iterable

from . import jobs as jobstores

Row = tuple[int, dict, "str | None"]          # (seq, event, idempotency key)
NOTIFY_CHANNEL = "despatch_events"
APPEND_LOCK = 724311                          # pg_advisory_xact_lock id: seq order == commit order


def ref_of(event: dict) -> str:
    return str(event.get("id") or event.get("claim_id") or "")


def natural_key(event: dict) -> str | None:
    """`session:type:id:rev` for events that carry a revision (A3); None otherwise."""
    if event.get("rev") is None:
        return None
    return f"{event['session']}:{event['type']}:{ref_of(event)}:{event['rev']}"


def dumps(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False)


class EventLog:
    """The interface. `append` returns one seq per stored event, or None for an event whose key
    turned out to be stored already (a concurrent writer); `missed` holds events other processes
    stored since `after` (Postgres only), to be applied before ours so the order stays the commit order."""

    name = "memory"
    shared = False                 # True when other processes may write the same log

    def __init__(self):
        self.jobs: jobstores.JobStore = jobstores.MemoryJobStore()
        self._seq = 0

    def load(self) -> Iterable[Row]:
        return ()

    def append(self, batch: list[tuple[dict, str | None]], after: int) -> tuple[list[Row], list[int | None]]:
        seqs = []
        for _ in batch:
            self._seq += 1
            seqs.append(self._seq)
        return [], seqs

    def catch_up(self, after: int) -> list[Row]:
        return []

    def snapshots(self) -> dict[str, tuple[int, dict]]:
        return {}

    def save_snapshot(self, session: str, seq: int, body: dict) -> None:
        pass

    def start_listener(self, on_notify: Callable[[], None]) -> None:
        pass

    def close(self) -> None:
        pass


class JsonlLog(EventLog):
    """The original file: one event per line. Keys live in memory only (this backend predates them)."""

    name = "jsonl"

    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        self._file = None

    def load(self) -> Iterable[Row]:
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    self._seq += 1
                    yield self._seq, json.loads(line), None
        self._file = self.path.open("a", encoding="utf-8")

    def append(self, batch, after):
        missed, seqs = super().append(batch, after)
        if self._file is None:
            self._file = self.path.open("a", encoding="utf-8")
        self._file.write("".join(dumps(e) + "\n" for e, _ in batch))
        self._file.flush()
        return missed, seqs

    def close(self) -> None:
        if self._file:
            self._file.close()
            self._file = None


class SqliteLog(EventLog):
    """WAL-mode SQLite: every event is committed before it is fanned out, a crash loses nothing."""

    name = "sqlite"

    def __init__(self, path: Path):
        super().__init__()
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("""CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY, session TEXT NOT NULL, type TEXT NOT NULL,
            ref TEXT, at REAL NOT NULL, body TEXT NOT NULL)""")
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(events)")}
        for column in ("rev", "idem"):          # logs written before A4 lack them
            if column not in columns:
                self.db.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT")
        self.db.execute("CREATE INDEX IF NOT EXISTS events_session ON events(session, seq)")
        self.db.execute("CREATE INDEX IF NOT EXISTS events_ref ON events(session, type, ref)")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS events_idem ON events(idem)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS snapshots (
            session TEXT PRIMARY KEY, seq INTEGER NOT NULL, at REAL NOT NULL, body TEXT NOT NULL)""")
        self.lock = threading.RLock()     # one connection, shared by events and jobs
        self.jobs = jobstores.SqliteJobStore(self.db, self.lock)

    def load(self) -> Iterable[Row]:
        for seq, body, idem in self.db.execute("SELECT seq, body, idem FROM events ORDER BY seq"):
            yield seq, json.loads(body), idem

    def append(self, batch, after):
        now, seqs = time.time(), []
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for event, key in batch:
                    row = self.db.execute(
                        "INSERT INTO events(session, type, ref, rev, idem, at, body) VALUES (?,?,?,?,?,?,?) "
                        "ON CONFLICT(idem) DO NOTHING RETURNING seq",
                        (event["session"], event["type"], ref_of(event),
                         None if event.get("rev") is None else str(event["rev"]), key, now, dumps(event))).fetchone()
                    seqs.append(row[0] if row else None)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        return [], seqs

    def snapshots(self):
        return {s: (seq, json.loads(body)) for s, seq, body in self.db.execute("SELECT session, seq, body FROM snapshots")}

    def save_snapshot(self, session, seq, body):
        with self.lock:
            self.db.execute("INSERT INTO snapshots(session, seq, at, body) VALUES (?,?,?,?) ON CONFLICT(session) "
                            "DO UPDATE SET seq=excluded.seq, at=excluded.at, body=excluded.body",
                            (session, seq, time.time(), json.dumps(body, ensure_ascii=False)))

    def close(self) -> None:
        self.db.close()


PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq     BIGSERIAL PRIMARY KEY,
    session TEXT NOT NULL,
    type    TEXT NOT NULL,
    ref     TEXT,
    rev     TEXT,
    idem    TEXT UNIQUE,
    at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    body    JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS events_session ON events(session, seq);
CREATE INDEX IF NOT EXISTS events_ref ON events(session, type, ref);
CREATE TABLE IF NOT EXISTS snapshots (
    session TEXT PRIMARY KEY,
    seq     BIGINT NOT NULL,
    at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    body    JSONB NOT NULL
);
"""


class PostgresLog(EventLog):
    """Append-only `events` table. Writers serialise on an advisory lock so seq order is commit order;
    each commit NOTIFYs, and every hub on the same database LISTENs and applies what it missed."""

    name = "postgres"
    shared = True

    def __init__(self, url: str):
        super().__init__()
        try:
            import psycopg
        except ImportError as error:     # pragma: no cover - depends on the install
            raise RuntimeError("DESPATCH_DATABASE_URL is set but psycopg is not installed: "
                               "`uv sync --extra postgres`") from error
        self.url = url
        self._psycopg = psycopg
        self.db = psycopg.connect(url, autocommit=True)
        self.lock = threading.RLock()
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(%s)", (APPEND_LOCK,))   # two hubs booting at once
            self.db.execute(PG_SCHEMA)
            self.db.execute(jobstores.PG_SCHEMA)
        self._jobs_db = psycopg.connect(url, autocommit=True)
        self.jobs = jobstores.PostgresJobStore(self._jobs_conn)
        self._listener = None

    def _conn(self):
        """The connection, reopened if the server dropped it."""
        if self.db.closed or self.db.broken:
            self.db = self._psycopg.connect(self.url, autocommit=True)
        return self.db

    def _jobs_conn(self):
        if self._jobs_db.closed or self._jobs_db.broken:
            self._jobs_db = self._psycopg.connect(self.url, autocommit=True)
        return self._jobs_db

    def load(self) -> Iterable[Row]:
        with self.lock, self._conn().cursor() as cur:
            cur.execute("SELECT seq, body, idem FROM events ORDER BY seq")
            rows = cur.fetchall()
        yield from rows

    def _rows_after(self, conn, after: int) -> list[Row]:
        return [(seq, body, idem) for seq, body, idem in
                conn.execute("SELECT seq, body, idem FROM events WHERE seq > %s ORDER BY seq", (after,))]

    def catch_up(self, after: int) -> list[Row]:
        with self.lock:
            return self._rows_after(self._conn(), after)

    def append(self, batch, after):
        from psycopg.types.json import Jsonb
        with self.lock:
            return self._append(self._conn(), batch, after, Jsonb)

    def _append(self, conn, batch, after, Jsonb):
        seqs = []
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (APPEND_LOCK,))
            missed = self._rows_after(conn, after)
            for event, key in batch:
                row = conn.execute(
                    "INSERT INTO events(session, type, ref, rev, idem, body) VALUES (%s,%s,%s,%s,%s,%s) "
                    "ON CONFLICT (idem) DO NOTHING RETURNING seq",
                    (event["session"], event["type"], ref_of(event),
                     None if event.get("rev") is None else str(event["rev"]), key, Jsonb(event))).fetchone()
                seqs.append(row[0] if row else None)
            last = max([s for s in seqs if s is not None], default=None)
            if last is not None:
                conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, str(last)))
        return missed, seqs

    def snapshots(self):
        with self.lock:
            return {s: (seq, body) for s, seq, body in self._conn().execute("SELECT session, seq, body FROM snapshots")}

    def save_snapshot(self, session, seq, body):
        from psycopg.types.json import Jsonb
        with self.lock:
            self._conn().execute("INSERT INTO snapshots(session, seq, body) VALUES (%s,%s,%s) ON CONFLICT (session) "
                                 "DO UPDATE SET seq=excluded.seq, at=now(), body=excluded.body", (session, seq, Jsonb(body)))

    def start_listener(self, on_notify: Callable[[], None]) -> None:
        """LISTEN in the running event loop; `on_notify` runs for every commit by anyone (and once
        after each (re)connect, to pick up whatever was committed while it was not listening)."""
        import asyncio
        if self._listener and not self._listener.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return                       # no loop yet: publish() catches up anyway

        async def listen():
            delay = 0.5
            while True:
                try:
                    async with await self._psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
                        await conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                        delay = 0.5
                        on_notify()
                        async for _ in conn.notifies():
                            on_notify()
                except asyncio.CancelledError:
                    raise
                except Exception:        # the database went away: try again, then catch up
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 10)

        self._listener = loop.create_task(listen())

    def close(self) -> None:
        if self._listener:
            self._listener.cancel()
        self.db.close()
        self._jobs_db.close()


def open_log(log_path: Path | None = None, database_url: str | None = None) -> EventLog:
    """`database_url` wins; then the suffix of `log_path` (.jsonl or SQLite); nothing = memory."""
    if database_url:
        return PostgresLog(database_url)
    if not log_path:
        return EventLog()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    return JsonlLog(log_path) if log_path.suffix == ".jsonl" else SqliteLog(log_path)
