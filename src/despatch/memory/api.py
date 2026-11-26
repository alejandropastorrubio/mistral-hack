"""HTTP endpoints of the memory features, mounted by the live server under /live/.

    GET  /live/search          ?q=&speaker=&topic=&verdict=&evasion=&commitment=&kind=&from=&to=&session=&chapter=&semantic=1
    GET  /live/search/facets   ?session=   speakers, topics, verdicts, sittings and dates to filter by
    POST /live/ask             {"question", "scope": {"kind": session|chapter|speaker|all, "session", "chapter", "speaker"}}
    GET  /live/ask/quick       the quick prompts
    GET  /live/profile         ?speaker=<key or name>   (G3)
    GET  /live/said-before     ?session=                claim id -> earlier statements (G4, no model calls)
    GET  /live/record          ?session=&claim=&check=1 earlier statements, Hansard, votes, consistency check (D6)
    GET  /live/evasion         ?min=2                   evasion leaderboard by person and department (G5)
    GET  /live/memory/stats    what is indexed;  POST /live/memory/reindex  rebuild it

Every result carries `link` (`/?session=…&t=…`): the sitting and the moment.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import chat, consistency, people
from .embed import Embedder
from .index import Filters, SqliteIndex
from .parliament import Parliament
from .service import Memory
from .sources import HubSource, LogSource


def build(hub, root: Path, port: int | str) -> tuple[Memory, Parliament]:
    """The memory service over the server's hub, plus any extra logs listed in DESPATCH_MEMORY_LOGS
    (comma-separated .sqlite3/.jsonl paths, read from a private copy at start-up)."""
    base = root / "_local/memory"
    sources = [HubSource(hub)]
    extra = [Path(p.strip()) for p in os.getenv("DESPATCH_MEMORY_LOGS", "").split(",") if p.strip()]
    if extra:
        sources.append(LogSource([p if p.is_absolute() else root / p for p in extra if (p if p.is_absolute() else root / p).exists()]))
    memory = Memory(sources, SqliteIndex(base / f"index-{port}.sqlite3"), Embedder(base / "embeddings.sqlite3"))
    return memory, Parliament(base / "parliament")


def contradiction_event(out: dict) -> dict | None:
    """A verified contradiction (both quotes found in both texts) as a `consistency` event for alerts (F2)."""
    k, c = out.get("consistency") or {}, out.get("claim") or {}
    if k.get("relation") != "contradiction" or not k.get("verified_quotes") or not c.get("session"):
        return None
    earlier = k.get("earlier") or {}
    return {"type": "consistency", "id": f"cons_{c['id']}", "session": c["session"], "claim_id": c["id"],
            "speaker": c.get("speaker"), "speaker_key": c.get("speaker_key"), "topic": c.get("topic"),
            "verdict": "contradicts their own record", "quote": k.get("current_quote"),
            "record": k.get("earlier_quote"), "record_where": earlier.get("where"), "record_date": earlier.get("date"),
            "summary": k.get("explanation") or "", "link": c.get("link")}


def publish_contradiction(hub, out: dict) -> None:
    ev = contradiction_event(out)
    if hub is None or ev is None:
        return
    if any(e.get("type") == "consistency" and e.get("id") == ev["id"] for e in hub.session_events(ev["session"])):
        return                                      # cached results are asked for again: publish once
    hub.publish([ev])


def router(memory: Memory, parliament: Parliament, cache_dir: Path, hub=None) -> APIRouter:
    r = APIRouter()

    @r.get("/live/search")
    async def search(request: Request):
        p = dict(request.query_params)
        try:
            f = Filters.from_params(p)
            limit = min(int(p.get("limit") or 20), 100)
            offset = max(int(p.get("offset") or 0), 0)
        except ValueError as exc:
            return JSONResponse({"error": f"bad filter: {exc}"}, status_code=400)
        semantic = str(p.get("semantic", "1")).lower() in ("1", "true", "yes")
        return await memory.search(p.get("q") or "", f, limit=limit, offset=offset, semantic=semantic)

    @r.get("/live/search/facets")
    async def facets(request: Request):
        memory.refresh()
        f = Filters.from_params(dict(request.query_params))
        return {**memory.index.facets(f), "stats": memory.index.stats()}

    @r.get("/live/memory/stats")
    async def stats():
        memory.refresh()
        return {**memory.index.stats(), "sittings_list": memory.index.sittings(),
                "embedding_tokens_this_process": memory.embedder.tokens if memory.embedder else 0}

    @r.post("/live/memory/reindex")
    async def reindex():
        done = memory.refresh(force=True)
        return {**done, **memory.index.stats()}

    @r.get("/live/ask/quick")
    async def quick():
        return {"prompts": chat.QUICK}

    @r.post("/live/ask")
    async def ask(request: Request):
        body = await request.json()
        question = (body.get("question") or "").strip()
        if not question:
            return JSONResponse({"error": "ask a question"}, status_code=400)
        if not os.getenv("MISTRAL_API_KEY"):
            return JSONResponse({"error": "MISTRAL_API_KEY is missing"}, status_code=503)
        try:
            return await chat.ask(memory, question, chat.Scope.from_dict(body.get("scope")))
        except Exception as exc:        # the model or the network: say so, do not invent an answer
            return JSONResponse({"error": f"could not answer ({type(exc).__name__}: {exc})"}, status_code=502)

    @r.get("/live/profile")
    async def profile(speaker: str, votes: int = 12):
        out = await people.profile(memory, speaker, parliament, votes=votes)
        if out is None:
            return JSONResponse({"error": "Marx has no record of this speaker yet"}, status_code=404)
        return out

    @r.get("/live/said-before")
    async def said_before(session: str):
        return consistency.said_before(memory, session)

    @r.get("/live/record")
    async def record(session: str, claim: str, check: int = 1):
        if check and not os.getenv("MISTRAL_API_KEY"):
            check = 0
        try:
            out = await consistency.record(memory, session, claim, parliament, check=bool(check),
                                           cache_dir=cache_dir / "consistency")
        except Exception as exc:
            return JSONResponse({"error": f"could not build the record ({type(exc).__name__}: {exc})"}, status_code=502)
        if out is None:
            return JSONResponse({"error": "no such point in the index"}, status_code=404)
        publish_contradiction(hub, out)
        return out

    @r.get("/live/evasion")
    async def evasion(request: Request):
        p = dict(request.query_params)
        memory.refresh()
        return people.evasion_board(memory.index, min_answers=int(p.get("min") or 2), filters=Filters.from_params(p))

    return r


def mount(app, hub, root: Path, port: int | str) -> Memory:
    """Add the memory endpoints to the live server (before its static files are mounted at /)."""
    memory, parliament = build(hub, root, port)
    app.include_router(router(memory, parliament, root / "_local/memory", hub))
    return memory
