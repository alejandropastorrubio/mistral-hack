"""One global parse slot for Bill prints: AKN XML (preload and upload) and PDF uploads parse one at a time.

`asyncio.Semaphore` binds to the loop that first waits on it, so there is one slot per running loop (one in the
server; one in a separate worker process). A cancelled parse keeps the slot until its thread has actually stopped,
so a cancelled request can never let two parses run at once.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import weakref

_slots: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


class ParseCancelled(Exception):
    """Raised inside a parse thread that saw its cancellation event."""


def parse_slot() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    slot = _slots.get(loop)
    if slot is None:
        slot = _slots[loop] = asyncio.Semaphore(1)
    return slot


async def run_parse(fn, *args, cancel: threading.Event | None = None):
    """`fn(*args, cancel_event)` in a worker thread while holding the parse slot.

    On cancellation the event is set, the thread is awaited until it returns (it checks the event between pages or
    clauses) and only then is the slot released and `CancelledError` re-raised."""
    loop = asyncio.get_running_loop()
    event = cancel or threading.Event()
    async with parse_slot():
        future = loop.run_in_executor(None, functools.partial(fn, *args, event))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            event.set()
            while not future.done():
                try:
                    await asyncio.wait([future])
                except asyncio.CancelledError:
                    continue
            if not future.cancelled():
                future.exception()
            raise
