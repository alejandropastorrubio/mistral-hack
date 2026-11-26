"""Hub de eventos (README §2): POST /events, GET /stream (SSE) y GET /state."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from .store import Hub

KEEPALIVE_S = 15.0


def _frame(seq: int, event: dict) -> str:
    return f"id: {seq}\nevent: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


def create_app(hub: Hub | None = None) -> Starlette:
    hub = hub or Hub()

    async def index(request: Request):
        return JSONResponse({
            "service": "despatch-hub", "events": hub.seq, "sessions": sorted(hub.sessions),
            "endpoints": {"POST /events": "un evento o una lista, en orden (cabecera Idempotency-Key opcional)",
                          "GET /stream": "SSE; ?types=turn,claim &session=… &since=<seq>",
                          "GET /state": "foto completa; ?session=… para una sola",
                          "GET /jobs": "trabajo pendiente por estado (A5)",
                          "GET /live": "vista de depuración del directo"},
        })

    async def post_events(request: Request):
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return JSONResponse({"error": "el cuerpo no es JSON"}, status_code=400)
        events = body if isinstance(body, list) else [body]
        # Idempotency-Key: sending the same request twice stores its events once (A4/A5).
        key = request.headers.get("idempotency-key")
        keys = None if not key else [key] if len(events) == 1 else [f"{key}:{i}" for i in range(len(events))]
        try:
            seqs = hub.publish(events, keys)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"seq": seqs})

    async def stream(request: Request):
        q = request.query_params
        types = {t for t in q.get("types", "").split(",") if t} or None
        resume = q.get("since") or request.headers.get("last-event-id")
        try:
            since = int(resume) if resume else None
        except ValueError:
            return JSONResponse({"error": "since tiene que ser un número"}, status_code=400)
        sub = hub.subscribe(types, q.get("session") or None)
        # Primero lo pendiente desde `since`, luego en directo; `last` evita duplicados.
        backlog, last = hub.resume(since, sub)

        async def events():
            try:
                yield f": connected {last}\n\n"  # el cliente lo usa como cursor si se corta
                for seq, event in backlog:
                    yield _frame(seq, event)
                while True:
                    try:
                        seq, event = await asyncio.wait_for(sub.queue.get(), KEEPALIVE_S)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if seq > last:
                        yield _frame(seq, event)
            finally:
                hub.unsubscribe(sub)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def state(request: Request):
        return JSONResponse(hub.state(request.query_params.get("session") or None))

    async def jobs(request: Request):
        return JSONResponse({"backend": hub.backend.name, "jobs": hub.jobs.counts()})

    async def live(request: Request):
        """Vista de depuración: turnos, claims y grafo según llegan (no es el dashboard)."""
        return FileResponse(Path(__file__).with_name("live.html"))

    app = Starlette(
        routes=[Route("/", index), Route("/events", post_events, methods=["POST"]),
                Route("/stream", stream), Route("/state", state), Route("/jobs", jobs), Route("/live", live)],
        middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                               allow_headers=["*"])],
    )
    app.state.hub = hub
    return app
