"""Background jobs (imports, downloads, analysis runs) with a cap on how many run at once.

Each job is a plain dict the dashboard can show as it is. A job waits as "queued" until one of the
`max_concurrent` slots is free, then runs; whoever watches (`subscribe`) gets a copy of the job on
every change.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

log = logging.getLogger(__name__)

ACTIVE_STATES = frozenset({"queued", "running", "downloading"})
TERMINAL_STATES = frozenset({"ready", "partial", "failed", "cancelled"})
JOB_STATES = ACTIVE_STATES | TERMINAL_STATES
KEEP_FINISHED = 100
_JOB_KEYS = ("id", "kind", "session", "title", "state", "stage", "progress", "message", "error_code",
             "fallback_hint", "created_at", "updated_at")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _limit(resource: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(f"DESPATCH_MAX_CONCURRENT_{resource}", str(default))))
    except ValueError:
        return default


Update = Callable[..., None]


class JobManager:
    def __init__(self, max_concurrent: int | None = None):
        self.max_concurrent = max(1, int(max_concurrent)) if max_concurrent is not None else _limit("JOBS", 2)
        self._sem = asyncio.Semaphore(self.max_concurrent)
        self._downloads = asyncio.Semaphore(_limit("DOWNLOADS", self.max_concurrent))
        self._analyses = asyncio.Semaphore(_limit("ANALYSES", self.max_concurrent))
        self.conversions = asyncio.Semaphore(_limit("CONVERSIONS", 1))
        self._jobs: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._order: dict[str, int] = {}
        self._counter = itertools.count()
        self._subs: set[asyncio.Queue] = set()

    # -- bookkeeping ------------------------------------------------------------------
    @staticmethod
    def _public(job: dict) -> dict:
        return dict(job)

    def _notify(self, job: dict) -> None:
        snapshot = self._public(job)
        for q in tuple(self._subs):
            try:
                q.put_nowait(snapshot)
            except asyncio.QueueFull:
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
                with contextlib.suppress(Exception):
                    q.put_nowait(snapshot)
            except Exception:
                pass

    def _touch(self, job: dict, **fields) -> None:
        for key, value in fields.items():
            if key == "progress" and value is not None:
                with contextlib.suppress(TypeError, ValueError):
                    value = min(1.0, max(0.0, float(value)))
            job[key] = value
        job["updated_at"] = _now()
        self._notify(job)

    def _remember(self, job: dict) -> None:
        if job["id"] in self._jobs:
            raise ValueError("Job ID is already in use")
        self._jobs[job["id"]] = job
        self._order.setdefault(job["id"], next(self._counter))
        self._prune()

    def _prune(self) -> None:
        finished = [j for j in self._jobs.values() if j.get("state") not in ACTIVE_STATES
                    and (j["id"] not in self._tasks or self._tasks[j["id"]].done())]
        if len(finished) <= KEEP_FINISHED:
            return
        finished.sort(key=lambda j: (j.get("updated_at") or "", self._order.get(j["id"], 0)), reverse=True)
        for job in finished[KEEP_FINISHED:]:
            self._jobs.pop(job["id"], None)
            self._order.pop(job["id"], None)
            self._tasks.pop(job["id"], None)

    @staticmethod
    def _new_job(kind: str, title: str, session: str | None, job_id: str | None) -> dict:
        now = _now()
        return {"id": job_id or f"job_{uuid.uuid4().hex[:12]}", "kind": kind, "session": session, "title": title,
                "state": "queued", "stage": "queued", "progress": 0.0, "message": "", "error_code": None,
                "fallback_hint": None, "created_at": now, "updated_at": now}

    # -- running ----------------------------------------------------------------------
    def submit(self, kind: str, *, title: str, session: str | None = None, job_id: str | None = None,
               coro_factory: Callable[[Update], Awaitable]) -> dict:
        """Queue `coro_factory(update)` and return its job right away. Call from inside the event loop."""
        job = self._new_job(kind, title, session, job_id)
        self._remember(job)
        self._notify(job)

        def update(stage: str | None = None, progress: float | None = None, message: str | None = None,
                   state: str | None = None, **extra) -> None:
            if job.get("state") in TERMINAL_STATES:
                return
            fields = {k: v for k, v in extra.items() if k not in ("id", "created_at", "updated_at")}
            if stage is not None:
                fields["stage"] = stage
            if progress is not None:
                fields["progress"] = progress
            if message is not None:
                fields["message"] = message
            if state is not None and state in JOB_STATES:
                fields["state"] = state
            self._touch(job, **fields)

        # Acquire the narrower limit first so queued downloads cannot occupy analysis slots.
        resource = self._downloads if kind.startswith("import_") else self._analyses

        async def run():
            try:
                async with resource, self._sem:
                    if job.get("state") in TERMINAL_STATES:
                        return
                    self._touch(job, state="running", stage="running" if job.get("stage") == "queued" else job["stage"])
                    await coro_factory(update)
                    if job.get("state") in ACTIVE_STATES:
                        self._touch(job, state="ready", stage="ready", progress=1.0)
            except asyncio.CancelledError:
                if job.get("state") != "cancelled":
                    self._touch(job, state="cancelled", stage="cancelled")
                raise
            except Exception as err:
                if job["state"] == "cancelled":
                    log.warning("job %s encountered an error during cancellation: %s", job["id"], err)
                    return
                log.warning("job %s (%s) failed: %s", job["id"], kind, err)
                self._touch(job, state="failed", stage="failed", message=str(err) or type(err).__name__,
                            error_code=getattr(err, "error_code", None) or getattr(err, "code", None)
                            or job.get("error_code") or "job_failed",
                            fallback_hint=getattr(err, "fallback_hint", None) or job.get("fallback_hint"))
            finally:
                self._prune()

        self._tasks[job["id"]] = asyncio.get_running_loop().create_task(run(), name=f"job:{job['id']}")
        return job

    def register_external(self, job: dict, *, kind: str, title: str, session: str | None = None) -> dict:
        """Track a job dict that some other code drives; it reports changes with `notify_external`."""
        base = self._new_job(kind, title, session, job.get("id"))
        for key in _JOB_KEYS:
            job.setdefault(key, base[key])
        if job.get("id") is None:
            job["id"] = base["id"]
        job["kind"] = job.get("kind") or kind
        job["title"] = job.get("title") or title
        if session is not None:
            job["session"] = session
        if job.get("state") not in JOB_STATES:
            job["state"] = "queued"
        self._remember(job)
        self._notify(job)
        return job

    def notify_external(self, job: dict) -> None:
        if job.get("id") not in self._jobs:
            return
        job["updated_at"] = _now()
        self._notify(job)
        if job.get("state") in TERMINAL_STATES:
            self._prune()

    # -- reading ----------------------------------------------------------------------
    def get(self, job_id: str) -> dict | None:
        return self._jobs.get(job_id)

    def active_for_session(self, session_id: str) -> dict | None:
        active = [j for j in self._jobs.values() if j.get("session") == session_id and j.get("state") in ACTIVE_STATES]
        if not active:
            return None
        return max(active, key=lambda j: (j.get("updated_at") or "", self._order.get(j["id"], 0)))

    def list_jobs(self, limit: int = 50) -> list[dict]:
        self._prune()
        jobs = sorted(self._jobs.values(),
                      key=lambda j: (j.get("updated_at") or "", self._order.get(j["id"], 0)), reverse=True)
        jobs.sort(key=lambda j: j.get("state") not in ACTIVE_STATES)
        return [self._public(j) for j in jobs[:max(0, int(limit))]]

    def cancel(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        if job.get("state") in TERMINAL_STATES:
            return job
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
        # Marked now, so a job cancelled before its task ever started still reads as cancelled.
        self._touch(job, state="cancelled", stage="cancelled")
        return job

    async def cancel_and_wait(self, job_id: str) -> dict | None:
        job = self.cancel(job_id)
        task = self._tasks.get(job_id)
        if job and job["state"] == "cancelled" and task and not task.done():
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
        return job

    async def shutdown(self):
        """Cancel outstanding work once, then let media subprocesses exit before closing the server."""
        pending = {key: task for key, task in self._tasks.items() if not task.done()}
        for key in pending:
            self.cancel(key)
        await asyncio.gather(*pending.values(), return_exceptions=True)

    # -- watching ---------------------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)
