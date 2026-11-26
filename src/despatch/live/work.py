"""Durable live work (A5): what a closed turn sets off runs as jobs in the hub's store.

    turn ──► analyse (claims, points) ──► brief (topic card)        claim ──► check (factcheck/worker.py)
        └──► read (headline, answer, position)

A job is written before the work starts and marked done after, so a restart resumes what was
pending instead of losing it; a failure is retried with backoff (see `despatch.hub.jobs`). Keys carry
the seq of the event that caused the work, so a sitting that is reset and replayed gets new jobs,
while the same request twice gets one.
"""

from __future__ import annotations

from typing import Awaitable, Callable

from despatch.hub.jobs import Job, Runner

KINDS = ("analyse", "read", "brief")
CONCURRENCY = {"analyse": 6, "read": 2, "brief": 4}


def install(runner: Runner, runtime_for: Callable[[str], Awaitable]) -> None:
    """Handlers that run each kind on the sitting's Runtime (created, and resumed from the log, if needed)."""

    async def analyse(job: Job):
        await (await runtime_for(job.session)).analyse(job.payload["turn"])

    async def read(job: Job):
        await (await runtime_for(job.session)).read(job.payload["turn"])

    async def brief(job: Job):
        await (await runtime_for(job.session)).brief(job.payload["topic"])

    for kind, handler in (("analyse", analyse), ("read", read), ("brief", brief)):
        runner.register(kind, handler, CONCURRENCY[kind])


def submit(runner: Runner, kind: str, session: str, seq: int, **payload) -> str:
    """Queue one piece of work caused by the event at `seq` (the turn or claim just published)."""
    ident = payload.get("turn", {}).get("id") or payload.get("topic") or ""
    key = f"{kind}:{session}:{seq}:{ident}"
    runner.submit(kind, key, payload, session)
    return key


def drop(runner: Runner, session: str) -> None:
    """The sitting was reset: its queued work no longer applies (running work is cancelled)."""
    for kind in (*KINDS, "check"):
        runner.supersede(f"{kind}:{session}:", keep="")
