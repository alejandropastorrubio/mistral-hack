"""F7: write the briefing by itself when a sitting ends.

A server-side ingest (`IngestManager` job) ends in one of three ways we care about:
- it finished: the recording ran out, or the window it was asked for (`until`) was covered;
- it failed for good, and parliamentlive.tv says the event has ended (`actualEndTime`): the House rose
  and the live stream went away under us;
- it is still running a followed live event, and the event's official metadata shows it has ended
  (checked every `poll_s` seconds) and the audio has reached that point.
A stop by the user (the task is cancelled) never writes one.

One automatic briefing per sitting per coverage end: if the latest automatic briefing already covers
the last speech analysed (within `TOLERANCE` seconds), nothing is written. Everything that touches the
network or Mistral is injected, so the trigger is tested offline (despatch.live.test_briefing).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

log = logging.getLogger("despatch.live.auto_briefing")

TOLERANCE = 60.0      # s: a briefing that covers up to this close to the end counts as covering it


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def event_over_at(info: dict, clip_start_utc: str) -> float | None:
    """Second of the sitting at which parliamentlive.tv says the event ended, or None if it has not."""
    end = info.get("actual_end")
    if not end:
        return None
    return (_utc(end) - _utc(clip_start_utc)).total_seconds()


class AutoBriefer:
    def __init__(self, write: Callable[[str], Awaitable[dict]], coverage_end: Callable[[str], float | None],
                 latest_auto: Callable[[str], dict | None],
                 event_info: Callable[[str], Awaitable[dict]] | None = None, poll_s: float = 60.0):
        """write(session): writes, stores and publishes an automatic briefing (raises on failure).
        coverage_end(session): end (s) of the last speech analysed, None if nothing yet.
        latest_auto(session): the latest stored automatic briefing. event_info(event_id): parliamentlive.tv
        metadata (ingest.event_info) with `actual_end`."""
        self.write = write
        self.coverage_end = coverage_end
        self.latest_auto = latest_auto
        self.event_info = event_info
        self.poll_s = poll_s
        self.busy: set[str] = set()
        self.tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def covered(self, session: str) -> bool:
        end = self.coverage_end(session)
        if end is None:
            return True                       # nothing analysed: nothing to brief
        last = self.latest_auto(session)
        return bool(last and float(last.get("until") or 0) >= end - TOLERANCE)

    async def maybe_write(self, session: str, reason: str) -> dict | None:
        """Write one automatic briefing unless the latest one already covers the sitting."""
        if session in self.busy or self.covered(session):
            return None
        self.busy.add(session)
        try:
            out = await self.write(session)
            log.info("%s: automatic briefing written (%s)", session, reason)
            return out
        except Exception as error:   # noqa: BLE001 - not enough said yet, Mistral down: try at the next end
            log.warning("%s: no automatic briefing (%s): %s", session, reason, error)
            return None
        finally:
            self.busy.discard(session)

    async def _ended(self, event: str | None, clip_start_utc: str) -> bool:
        if not event or not self.event_info:
            return False
        try:
            return event_over_at(await self.event_info(event), clip_start_utc) is not None
        except Exception:  # noqa: BLE001
            return False

    def watch(self, session: str, job: dict, event: str | None = None, clip_start_utc: str = "",
              live: bool = False) -> None:
        """Brief `session` when the ingest `job` (IngestManager.start) ends. For a followed live event,
        also poll its metadata and brief when the House has risen and the audio got there."""
        task: asyncio.Task | None = job.get("task")
        if task is None:
            return

        async def on_done():
            if job.get("state") == "finished":
                await self.maybe_write(session, "end of coverage")
            elif job.get("state") == "failed" and await self._ended(event, clip_start_utc):
                await self.maybe_write(session, "the event ended")

        def done(t: asyncio.Task):
            if not t.cancelled():
                self._spawn(on_done())

        task.add_done_callback(done)
        if live and event and self.event_info:
            self._spawn(self._poll(session, job, task, event, clip_start_utc))

    async def _poll(self, session: str, job: dict, task: asyncio.Task, event: str, clip_start_utc: str):
        while not task.done():
            await asyncio.sleep(self.poll_s)
            if task.done():
                return                       # the done callback takes over
            try:
                over = event_over_at(await self.event_info(event), clip_start_utc)
            except Exception:  # noqa: BLE001 - parliamentlive.tv did not answer: ask again later
                continue
            if over is not None and float(job.get("position") or 0) >= over - 5:
                await self.maybe_write(session, "the House rose")
                return
