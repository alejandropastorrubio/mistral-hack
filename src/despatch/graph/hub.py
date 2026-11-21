"""Hub adapter (README §2): `GET /stream?types=claim,claim.retract` (or `turn,chunk`) in, `POST /events` out.

Status: written against the README's description of the hub. Block 4's hub was not
on `main` when this was written, so the real SSE framing, envelope and `GET /state`
shape have NOT been inspected. The parser accepts standard SSE (`event:`/`data:`/`id:`
lines, blank-line separated) whose data is either the event object itself or an
envelope with the event under `"data"`. Check this against the real hub before relying on it.

Delivery limits: there is no shared resume cursor, so events published while this
worker is disconnected are missed unless `GET /state` returns them on reconnect.
Hydration rebuilds from the claims in `/state` (re-running refinement) and seeds the
hub's current graph, so stale nodes are removed rather than duplicated.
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

        pub = asyncio.create_task(publisher())
        try:
            await _hydrate(engine, client, log, input_types)
            backoff = 1.0
            while not stop.is_set():
                try:
                    async with client.stream("GET", "/stream", params={"types": ",".join(input_types)}) as r:
                        r.raise_for_status()
                        log(f"connected to {base_url}/stream")
                        backoff = 1.0
                        parser = SSEParser()
                        async for line in r.aiter_lines():
                            if stop.is_set():
                                break
                            msg = parser.feed(line)
                            event = unwrap(msg["data"]) if msg else None
                            if not event or event.get("type") not in input_types:
                                continue  # never consume our own graph.patch output
                            try:
                                await engine.ingest(event)
                            except (ValueError, ValidationError) as exc:
                                log(f"invalid {event.get('type')} {event.get('id')!r} from hub: {exc}")
                except (httpx.HTTPError, OSError) as exc:
                    log(f"hub stream error: {exc}; reconnecting in {backoff:g}s")
                if stop.is_set():
                    break
                try:
                    await asyncio.wait_for(stop.wait(), backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 30.0)
        finally:
            await engine.close()
            while not outq.empty():  # flush what is already queued, best effort
                await asyncio.sleep(0.05)
                if pub.done():
                    break
            pub.cancel()
            await asyncio.gather(pub, return_exceptions=True)


async def _hydrate(engine: LiveGraph, client: httpx.AsyncClient, log, input_types) -> None:
    try:
        r = await client.get("/state")
        r.raise_for_status()
        state = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        log(f"GET /state unavailable ({exc}); starting empty")
        return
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
