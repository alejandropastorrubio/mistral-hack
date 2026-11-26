"""Durable work (A5): a jobs table next to the events, and a small runner on top of it.

Claim → check → review, the reader, topic briefs and turn analysis are jobs. A job is written before
any work starts, so a crash or a restart never loses it:

    pending ──claim──► running ──ok──► done
       ▲                  │
       └──retry (backoff)─┤  attempts left
                          └──► dead (attempts used up; the error is kept)

- **resume on boot**: `Runner.run()` first returns this owner's `running` jobs to `pending`; another
  owner's are taken over once their lease runs out (the runner renews the lease while a job runs).
- **retry with backoff**: a handler that raises is tried again after 2 s, 4 s, 8 s… (capped), up to
  `max_attempts`; code inside a job asks `will_retry()` to decide whether to give up quietly.
- **idempotent publishing**: `event_key()` names an event after the job that publishes it, so the hub
  stores it once however many times the job runs (see `backends.py`); `step()` keeps a step's result
  in the job row so a resumed job does not redo it.
- one job per `key`: enqueueing a key that exists is a no-op (a claim seen twice is checked once).

Why not DBOS: it installs (3.7) and can use SQLite or Postgres, but it is a process-wide singleton
with decorator-registered workflows, its own system schema and a thread executor. Our steps are
coroutines that publish into this hub, whose idempotency keys already make re-running safe, so a
~300-line queue in the same store is simpler to test against both backends.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger("despatch.jobs")

PENDING, RUNNING, DONE, DEAD, SUPERSEDED = "pending", "running", "done", "dead", "superseded"


@dataclass
class Job:
    id: int
    kind: str
    key: str
    session: str | None
    payload: dict
    state: str = PENDING
    attempts: int = 0
    run_after: float = 0.0
    owner: str | None = None
    error: str | None = None
    steps: dict = field(default_factory=dict)
    max_attempts: int = 5


class JobStore:
    """The interface every backend implements (memory, SQLite, Postgres)."""

    def enqueue(self, kind: str, key: str, payload: dict, session: str | None = None, delay: float = 0.0) -> bool:
        """Add a job; False (and nothing changes) if `key` exists in any state."""
        raise NotImplementedError

    def claim(self, kinds: list[str], owner: str, lease: float) -> Job | None:
        """Take the next due job of one of `kinds`: pending and due, or running with a lapsed lease."""
        raise NotImplementedError

    def heartbeat(self, job_id: int, owner: str, lease: float) -> bool:
        raise NotImplementedError

    def finish(self, job_id: int, owner: str, state: str, error: str | None = None, delay: float = 0.0,
               refund: bool = False) -> bool:
        """done / dead / pending again (retry after `delay`; `refund` gives the attempt back)."""
        raise NotImplementedError

    def recover(self, owner: str) -> int:
        """This owner's running jobs (it crashed or was killed) go back to pending, due now."""
        raise NotImplementedError

    def supersede(self, prefix: str, keep: str) -> int:
        """Pending jobs whose key starts with `prefix` (except `keep`) will not run: a newer one replaces them."""
        raise NotImplementedError

    def checkpoint(self, job_id: int, steps: dict) -> None:
        raise NotImplementedError

    def get(self, key: str) -> Job | None:
        raise NotImplementedError

    def counts(self) -> dict[str, int]:
        raise NotImplementedError

    def cursor(self, name: str) -> int | None:
        raise NotImplementedError

    def set_cursor(self, name: str, seq: int) -> None:
        raise NotImplementedError


class MemoryJobStore(JobStore):
    """Same rules, nothing on disk (a hub without a log)."""

    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._cursors: dict[str, int] = {}
        self._lease: dict[int, float] = {}
        self._lock = threading.Lock()

    def enqueue(self, kind, key, payload, session=None, delay=0.0):
        with self._lock:
            if key in self._jobs:
                return False
            self._jobs[key] = Job(len(self._jobs) + 1, kind, key, session, json.loads(json.dumps(payload)),
                                  run_after=time.time() + delay)
            return True

    def claim(self, kinds, owner, lease):
        now = time.time()
        with self._lock:
            due = [j for j in self._jobs.values() if j.kind in kinds and (
                (j.state == PENDING and j.run_after <= now) or (j.state == RUNNING and self._lease.get(j.id, 0) < now))]
            if not due:
                return None
            job = min(due, key=lambda j: (j.run_after, j.id))
            job.state, job.owner, job.attempts = RUNNING, owner, job.attempts + 1
            self._lease[job.id] = now + lease
            return Job(**{**job.__dict__, "payload": dict(job.payload), "steps": dict(job.steps)})

    def _mine(self, job_id, owner):
        return next((j for j in self._jobs.values() if j.id == job_id and j.owner == owner and j.state == RUNNING), None)

    def heartbeat(self, job_id, owner, lease):
        with self._lock:
            if self._mine(job_id, owner):
                self._lease[job_id] = time.time() + lease
                return True
            return False

    def finish(self, job_id, owner, state, error=None, delay=0.0, refund=False):
        with self._lock:
            job = self._mine(job_id, owner)
            if not job:
                return False
            job.state, job.error, job.run_after = state, error, time.time() + delay
            if refund:
                job.attempts -= 1
            return True

    def recover(self, owner):
        with self._lock:
            mine = [j for j in self._jobs.values() if j.state == RUNNING and j.owner == owner]
            for j in mine:
                j.state, j.run_after = PENDING, time.time()
            return len(mine)

    def supersede(self, prefix, keep):
        with self._lock:
            old = [j for j in self._jobs.values() if j.key.startswith(prefix) and j.key != keep and j.state == PENDING]
            for j in old:
                j.state = SUPERSEDED
            return len(old)

    def checkpoint(self, job_id, steps):
        with self._lock:
            for j in self._jobs.values():
                if j.id == job_id:
                    j.steps = json.loads(json.dumps(steps))

    def get(self, key):
        job = self._jobs.get(key)
        return Job(**job.__dict__) if job else None

    def counts(self):
        out: dict[str, int] = {}
        for j in self._jobs.values():
            out[j.state] = out.get(j.state, 0) + 1
        return out

    def cursor(self, name):
        return self._cursors.get(name)

    def set_cursor(self, name, seq):
        self._cursors[name] = seq


COLUMNS = "id, kind, key, session, payload, state, attempts, run_after, owner, error, steps"


class SqlJobStore(JobStore):
    """Shared SQL for SQLite and Postgres; subclasses set the connection, placeholders and `claim`."""

    param = "?"

    def _sql(self, sql: str) -> str:
        return sql if self.param == "?" else sql.replace("?", "%s")

    def _run(self, sql: str, args: tuple = ()):
        raise NotImplementedError

    def _json(self, value):
        return json.dumps(value, ensure_ascii=False)

    def _job(self, row) -> Job:
        jid, kind, key, session, payload, state, attempts, run_after, owner, error, steps = row
        load = lambda v: json.loads(v) if isinstance(v, str) else (v or {})
        return Job(jid, kind, key, session, load(payload), state, attempts, run_after, owner, error, load(steps))

    def enqueue(self, kind, key, payload, session=None, delay=0.0):
        now = time.time()
        rows = self._run("INSERT INTO jobs(kind, key, session, payload, run_after, created, updated) "
                         "VALUES (?,?,?,?,?,?,?) ON CONFLICT (key) DO NOTHING RETURNING id",
                         (kind, key, session, self._json(payload), now + delay, now, now))
        return bool(rows)

    def heartbeat(self, job_id, owner, lease):
        return bool(self._run("UPDATE jobs SET lease_until=?, updated=? WHERE id=? AND owner=? AND state='running' RETURNING id",
                              (time.time() + lease, time.time(), job_id, owner)))

    def finish(self, job_id, owner, state, error=None, delay=0.0, refund=False):
        now = time.time()
        return bool(self._run(
            "UPDATE jobs SET state=?, error=?, run_after=?, lease_until=NULL, updated=?, "
            "attempts=attempts - ? WHERE id=? AND owner=? AND state='running' RETURNING id",
            (state, error, now + delay, now, 1 if refund else 0, job_id, owner)))

    def recover(self, owner):
        now = time.time()
        return len(self._run("UPDATE jobs SET state='pending', run_after=?, lease_until=NULL, updated=? "
                             "WHERE state='running' AND owner=? RETURNING id", (now, now, owner)))

    def supersede(self, prefix, keep):
        like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        return len(self._run("UPDATE jobs SET state='superseded', updated=? WHERE state='pending' "
                             "AND key LIKE ? ESCAPE '\\' AND key <> ? RETURNING id", (time.time(), like, keep)))

    def checkpoint(self, job_id, steps):
        self._run("UPDATE jobs SET steps=?, updated=? WHERE id=? RETURNING id", (self._json(steps), time.time(), job_id))

    def get(self, key):
        rows = self._run(f"SELECT {COLUMNS} FROM jobs WHERE key=?", (key,))
        return self._job(rows[0]) if rows else None

    def counts(self):
        return {state: n for state, n in self._run("SELECT state, count(*) FROM jobs GROUP BY state")}

    def cursor(self, name):
        rows = self._run("SELECT seq FROM cursors WHERE name=?", (name,))
        return rows[0][0] if rows else None

    def set_cursor(self, name, seq):
        self._run("INSERT INTO cursors(name, seq, updated) VALUES (?,?,?) ON CONFLICT (name) "
                  "DO UPDATE SET seq=excluded.seq, updated=excluded.updated RETURNING seq", (name, seq, time.time()))


SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL UNIQUE, session TEXT,
    payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    run_after REAL NOT NULL, lease_until REAL, owner TEXT, error TEXT, steps TEXT NOT NULL DEFAULT '{}',
    created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(state, kind, run_after);
CREATE TABLE IF NOT EXISTS cursors (name TEXT PRIMARY KEY, seq INTEGER NOT NULL, updated REAL NOT NULL);
"""

PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL UNIQUE, session TEXT,
    payload JSONB NOT NULL, state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    run_after DOUBLE PRECISION NOT NULL, lease_until DOUBLE PRECISION, owner TEXT, error TEXT,
    steps JSONB NOT NULL DEFAULT '{}', created DOUBLE PRECISION NOT NULL, updated DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(state, kind, run_after);
CREATE TABLE IF NOT EXISTS cursors (name TEXT PRIMARY KEY, seq BIGINT NOT NULL, updated DOUBLE PRECISION NOT NULL);
"""


class SqliteJobStore(SqlJobStore):
    def __init__(self, db, lock: threading.RLock):
        self.db, self.lock = db, lock
        with self.lock:
            self.db.executescript(SQLITE_SCHEMA)

    def _run(self, sql, args=()):
        with self.lock:
            return self.db.execute(self._sql(sql), args).fetchall()

    def claim(self, kinds, owner, lease):
        now = time.time()
        marks = ",".join("?" * len(kinds))
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute(
                    f"SELECT id FROM jobs WHERE kind IN ({marks}) AND ((state='pending' AND run_after<=?) "
                    "OR (state='running' AND lease_until<?)) ORDER BY run_after, id LIMIT 1", (*kinds, now, now)).fetchone()
                job = None
                if row:
                    job = self.db.execute(
                        f"UPDATE jobs SET state='running', owner=?, attempts=attempts+1, lease_until=?, updated=? "
                        f"WHERE id=? RETURNING {COLUMNS}", (owner, now + lease, now, row[0])).fetchone()
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        return self._job(job) if job else None


class PostgresJobStore(SqlJobStore):
    param = "%s"

    def __init__(self, conn: Callable[[], Any]):
        self.conn = conn                 # its own autocommit connection: never inside an events transaction
        self.lock = threading.RLock()

    def _json(self, value):
        from psycopg.types.json import Jsonb
        return Jsonb(value)

    def _run(self, sql, args=()):
        with self.lock:
            cur = self.conn().execute(self._sql(sql), args)
            return cur.fetchall() if cur.description else []

    def claim(self, kinds, owner, lease):
        now = time.time()
        rows = self._run(
            f"UPDATE jobs SET state='running', owner=?, attempts=attempts+1, lease_until=?, updated=? WHERE id = ("
            "SELECT id FROM jobs WHERE kind = ANY(?) AND ((state='pending' AND run_after<=?) "
            "OR (state='running' AND lease_until<?)) ORDER BY run_after, id LIMIT 1 FOR UPDATE SKIP LOCKED) "
            f"RETURNING {COLUMNS}", (owner, now + lease, now, list(kinds), now, now))
        return self._job(rows[0]) if rows else None


# ---------------------------------------------------------------------------------- inside a job
current: contextvars.ContextVar["Running | None"] = contextvars.ContextVar("despatch_job", default=None)


@dataclass
class Running:
    job: Job
    store: JobStore
    max_attempts: int


def job() -> Job | None:
    """The job this code runs in, or None outside the runner."""
    ctx = current.get()
    return ctx.job if ctx else None


def will_retry() -> bool:
    """True inside a job that has attempts left: a failure should raise so the runner retries it,
    rather than publish a 'failed' result. Outside the runner it is always False (old behaviour)."""
    ctx = current.get()
    return bool(ctx and ctx.job.attempts < ctx.max_attempts)


def event_key(event: dict, slot: str | None = None) -> str | None:
    """Idempotency key for an event published by the current job: `slot` names a one-off publication
    ("final"), otherwise the event's content does, so re-running a job never stores an event twice."""
    ctx = current.get()
    if not ctx:
        return None
    if slot is None:
        slot = hashlib.sha256(json.dumps(event, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]
    return f"{ctx.job.key}#{event.get('type')}:{event.get('id') or event.get('claim_id') or ''}:{slot}"


async def step(name: str, run: Callable[[], Awaitable[Any]]) -> Any:
    """Run `run` once per job: its (JSON) result is kept in the job row and returned on a resume."""
    ctx = current.get()
    if not ctx:
        return await run()
    if name in ctx.job.steps:
        return ctx.job.steps[name]
    value = await run()
    ctx.job.steps[name] = value
    ctx.store.checkpoint(ctx.job.id, ctx.job.steps)
    return value


# ---------------------------------------------------------------------------------- the runner
Handler = Callable[[Job], Awaitable[None]]


class Runner:
    """Claims due jobs for the kinds it has handlers for and runs them, `concurrency` at a time per kind."""

    def __init__(self, store: JobStore, owner: str, *, lease: float = 60.0, poll: float = 1.0,
                 max_attempts: int = 5, backoff: tuple[float, float] = (2.0, 300.0)):
        self.store, self.owner = store, owner
        self.lease, self.poll, self.max_attempts, self.backoff = lease, poll, max_attempts, backoff
        self.handlers: dict[str, tuple[Handler, int]] = {}
        self.active: dict[int, tuple[Job, asyncio.Task]] = {}
        self._cancelled: set[int] = set()
        self._wake = asyncio.Event()
        self._stopping = False

    def register(self, kind: str, handler: Handler, concurrency: int = 4) -> None:
        self.handlers[kind] = (handler, concurrency)
        self.wake()

    def submit(self, kind: str, key: str, payload: dict, session: str | None = None, delay: float = 0.0) -> bool:
        created = self.store.enqueue(kind, key, payload, session, delay)
        if created:
            self.wake()
        return created

    def supersede(self, prefix: str, keep: str) -> None:
        """Newer work replaces older work with the same key prefix: pending ones are dropped, running ones cancelled."""
        self.store.supersede(prefix, keep)
        for jid, (job, task) in list(self.active.items()):
            if job.key.startswith(prefix) and job.key != keep:
                self._cancelled.add(jid)
                task.cancel()

    def wake(self) -> None:
        self._wake.set()

    def busy(self, kind: str) -> int:
        return sum(1 for job, _ in self.active.values() if job.kind == kind)

    async def run(self) -> None:
        recovered = self.store.recover(self.owner)
        if recovered:
            log.info("resuming %d job(s) left running by %s", recovered, self.owner)
        while not self._stopping:
            self._wake.clear()
            started = False
            for kind, (_, limit) in list(self.handlers.items()):
                while self.busy(kind) < limit:
                    job = self.store.claim([kind], self.owner, self.lease)
                    if not job:
                        break
                    job.max_attempts = self.max_attempts
                    self.active[job.id] = (job, asyncio.create_task(self._execute(job)))
                    started = True
            if started:
                continue
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.poll)

    def _delay(self, attempts: int) -> float:
        base, cap = self.backoff
        return min(cap, base * 2 ** max(attempts - 1, 0)) * random.uniform(0.8, 1.2)

    async def _execute(self, job: Job) -> None:
        handler = self.handlers[job.kind][0]
        token = current.set(Running(job, self.store, self.max_attempts))
        beat = asyncio.create_task(self._heartbeat(job))
        try:
            await handler(job)
        except asyncio.CancelledError:
            if job.id in self._cancelled:
                self.store.finish(job.id, self.owner, SUPERSEDED)
            else:                        # shutting down: the job goes back untouched
                self.store.finish(job.id, self.owner, PENDING, refund=True)
            raise
        except Exception as error:       # noqa: BLE001
            text = f"{type(error).__name__}: {error}"[:500]
            if job.attempts >= self.max_attempts:
                log.warning("%s %s gave up after %d attempts: %s", job.kind, job.key, job.attempts, text)
                self.store.finish(job.id, self.owner, DEAD, text)
            else:
                delay = self._delay(job.attempts)
                log.info("%s %s failed (attempt %d), retrying in %.0f s: %s", job.kind, job.key, job.attempts, delay, text)
                self.store.finish(job.id, self.owner, PENDING, text, delay)
        else:
            self.store.finish(job.id, self.owner, DONE)
        finally:
            beat.cancel()
            current.reset(token)
            self.active.pop(job.id, None)
            self._cancelled.discard(job.id)
            self.wake()

    async def _heartbeat(self, job: Job) -> None:
        while True:
            await asyncio.sleep(self.lease / 3)
            with contextlib.suppress(Exception):
                self.store.heartbeat(job.id, self.owner, self.lease)

    async def stop(self) -> None:
        self._stopping = True
        self.wake()
        tasks = [task for _, task in self.active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def drain(self, timeout: float = 30.0) -> None:
        """Wait until nothing is running or due (tests)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            counts = self.store.counts()
            if not self.active and not counts.get(RUNNING) and not self._due():
                return
            await asyncio.sleep(0.05)
        raise TimeoutError(f"jobs still pending: {self.store.counts()}")

    def _due(self) -> bool:
        return self.store.counts().get(PENDING, 0) > 0
