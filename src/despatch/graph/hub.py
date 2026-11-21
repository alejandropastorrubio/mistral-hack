"""Hub adapter (README §2): `GET /stream?types=claim,claim.retract` (or `turn,chunk`) in, `POST /events` out.

Checked against the real hub (`src/despatch/hub`, PR #6): SSE frames are
`id: <seq>` / `event: <type>` / `data: <event JSON>`, plus `: connected <seq>` and
`: ping` comments; `GET /state` returns `{"seq", "sessions": {sid: {"turns", "claims",
"checks", "graph": {"nodes", "edges"}}}}`.

No gaps: on start the worker reads `/state` (claims to rebuild from, the hub's current
graph to diff against, and `seq`), then streams with `since=<seq>`. Every frame's `id`
advances the cursor, so a reconnect resumes exactly where it stopped. Hydration seeds
the hub's graph, so a restarted worker emits only real differences, never duplicates.
"""
from __future__ import annotations

import asyncio
import json
from typing import Callable

import httpx
from pydantic import ValidationError

from .engine import LiveGraph


class SSEParser:
    """Incremental Server-Sent Events parser: feed lines, get complete events."""

    def __init__(self) -> None:
        self._data: list[str] = []
        self._event: str | None = None
        self._id: str | None = None

    def feed(self, line: str) -> dict | None:
        line = line.rstrip("\r\n")
        if line == "":
            if not self._data:
                self._event = None
                return None
            evt = {"event": self._event or "message", "id": self._id, "data": "\n".join(self._data)}
            self._data, self._event = [], None
            return evt
        if line.startswith(":"):
            return None  # comment / keep-alive
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "data":
            self._data.append(value)
        elif name == "event":
            self._event = value
        elif name == "id":
            self._id = value
        return None


def unwrap(data: str) -> dict | None:
    """Return the Despatch event carried by one SSE message, or None."""
    try:
        obj = json.loads(data)
    except json.JSONDecodeError:
        return None
    if isinstance(obj, dict) and isinstance(obj.get("type"), str):
        return obj
    if isinstance(obj, dict) and isinstance(obj.get("data"), dict) and "type" in obj["data"]:
        return obj["data"]
    return None


def _events_and_graphs(state, input_types) -> tuple[list[dict], dict[str, dict]]:
    """Best-effort reading of `GET /state` (shape not yet verified)."""
    claims: list[dict] = []
    graphs: dict[str, dict] = {}

    def visit(obj, session=None):
        if isinstance(obj, list):
            for x in obj:
                visit(x, session)
        elif isinstance(obj, dict):
            if obj.get("type") in input_types:
                claims.append(obj)
                return
            if isinstance(obj.get("nodes"), (list, dict)) and session:
                nodes = obj["nodes"].values() if isinstance(obj["nodes"], dict) else obj["nodes"]
                edges = obj.get("edges", [])
                edges = edges.values() if isinstance(edges, dict) else edges
                graphs[session] = {"nodes": list(nodes), "edges": list(edges)}
            for k, v in obj.items():
                visit(v, obj.get("session", session) if isinstance(obj.get("session"), str) else session)

    visit(state)
    return claims, graphs


async def run_hub(engine_factory: Callable[[Callable[[dict], None]], LiveGraph], base_url: str,
                  stop: asyncio.Event, log: Callable[[str], None],
                  input_types: tuple[str, ...] = ("claim", "claim.retract")) -> None:
    outq: asyncio.Queue[dict] = asyncio.Queue()
    engine = engine_factory(outq.put_nowait)  # every patch, in emission order

    async with httpx.AsyncClient(base_url=base_url.rstrip("/"),
                                 timeout=httpx.Timeout(10.0, read=None)) as client:

        async def publisher():
            while True:
                patch = await outq.get()
                for attempt in range(3):
                    try:
                        r = await client.post("/events", json=patch)
                        r.raise_for_status()
                        break
                    except httpx.HTTPError as exc:
                        log(f"POST /events failed ({exc}); attempt {attempt + 1}/3")
                        await asyncio.sleep(0.5 * (attempt + 1))
                else:
                    log("dropping one patch after 3 failed attempts; reload from snapshot")

        backoff, hydrated, cursor = 1.0, False, None

        async def follow() -> None:
            """One stream connection from `cursor`; the cursor advances as frames are handled."""
            nonlocal backoff, cursor
            params = {"types": ",".join(input_types)}
            if cursor is not None:
                params["since"] = str(cursor)
            async with client.stream("GET", "/stream", params=params) as r:
                r.raise_for_status()
                log(f"connected to {base_url}/stream (since {cursor})")
                backoff = 1.0
                parser = SSEParser()
                async for line in r.aiter_lines():
                    if cursor is None and line.startswith(": connected"):
                        cursor = _seq(line.split()[-1])
                    msg = parser.feed(line)
                    if not msg:
                        continue
                    event = unwrap(msg["data"])
                    if event and event.get("type") in input_types:  # never consume our own graph.patch
                        try:
                            await engine.ingest(event)
                        except (ValueError, ValidationError) as exc:
                            log(f"invalid {event.get('type')} {event.get('id')!r} from hub: {exc}")
                    if (seq := _seq(msg.get("id"))) is not None:
                        cursor = seq  # after handling: a cut mid-event re-delivers it

        pub = asyncio.create_task(publisher())
        stopping = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                if not hydrated:  # hub not up yet: keep trying, or its existing claims are never seen
                    hydrated, cursor = await _hydrate(engine, client, log, input_types)
                if hydrated:
                    reading = asyncio.create_task(follow())
                    await asyncio.wait({reading, stopping}, return_when=asyncio.FIRST_COMPLETED)
                    reading.cancel()  # on stop, don't wait for the next line or 15 s keep-alive
                    exc = (await asyncio.gather(reading, return_exceptions=True))[0]
                    if isinstance(exc, (httpx.HTTPError, OSError)):
                        log(f"hub stream error: {exc}; reconnecting in {backoff:g}s")
                    elif isinstance(exc, BaseException) and not isinstance(exc, asyncio.CancelledError):
                        raise exc
                if stop.is_set():
                    break
                try:
                    await asyncio.wait_for(stop.wait(), backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 30.0)
        finally:
            stopping.cancel()
            await engine.close()
            while not outq.empty():  # flush what is already queued, best effort
                await asyncio.sleep(0.05)
                if pub.done():
                    break
            pub.cancel()
            await asyncio.gather(pub, return_exceptions=True)


def _seq(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _hydrate(engine: LiveGraph, client: httpx.AsyncClient, log,
                   input_types) -> tuple[bool, int | None]:
    """Rebuild from `/state`. Returns (done, the hub's `seq` to stream from or None).

    done=False: the hub didn't answer (not started yet), so the caller retries before
    streaming; otherwise the claims already in a hub restarted from its log are never seen.
    """
    try:
        r = await client.get("/state")
        r.raise_for_status()
        state = r.json()
    except (httpx.TransportError, OSError) as exc:
        log(f"hub not reachable at GET /state ({type(exc).__name__}); retrying")
        return False, None
    except (httpx.HTTPError, ValueError) as exc:
        log(f"GET /state unavailable ({exc}); starting empty")
        return True, None
    claims, graphs = _events_and_graphs(state, input_types)
    for session, g in graphs.items():
        n = engine.seed_emitted(session, g["nodes"], g["edges"])
        log(f"seeded {n} live nodes for session {session} from /state")
    for c in claims:
        try:
            await engine.ingest(c)
        except (ValueError, ValidationError) as exc:
            log(f"skipping invalid event from /state: {exc}")
    log(f"hydrated {len(claims)} input events from /state")
    seq = state.get("seq") if isinstance(state, dict) else None
    return True, seq if isinstance(seq, int) else None
