"""Event hub: every block publishes and reads JSON events here (README §2).

Contract types (README §3): turn, claim, check, graph.patch.
Dashboard types (block 4, additive, other blocks can ignore them):
  claim.retract  a claim a re-analysed turn no longer produces (block 2)
  caption        live words of the turn in progress (broadcast only, never stored)
  floor          who holds the floor, from the official Annunciator feed
  speaker        a speaker's profile (Members API, Commons Votes)
  insight        per-turn reading: headline, answer status, position, debate summary
  division       a division result (Commons Votes)
  status         pipeline health and latencies
"""

import asyncio
import json
from collections import defaultdict

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse

CONTRACT = {"turn", "claim", "check", "graph.patch"}
DASHBOARD = {"debate.question", "claim.retract", "caption", "floor", "speaker", "insight", "division", "status"}
STORED_BY_ID = {"speaker": "speakers", "insight": "insights", "division": "divisions"}


def new_state() -> dict:
    return {"question": None, "turns": {}, "claims": {}, "checks": {}, "nodes": {}, "edges": {}, "speakers": {},
            "insights": {}, "divisions": {}, "floor": [], "status": None}


app = FastAPI()
sessions = defaultdict(new_state)
subscribers = set()


def ingest(event: dict) -> bool:
    """Validate, store and broadcast one event. Synchronous so callers keep emission order."""
    kind = event.get("type")
    session = event.get("session")
    if kind not in CONTRACT | DASHBOARD or not isinstance(session, str) or not session:
        raise HTTPException(400, "Invalid event type or session")
    if kind in {"turn", "claim", "check", "claim.retract"} | set(STORED_BY_ID) and not event.get("id"):
        raise HTTPException(400, "Event requires an id")
    if kind == "check" and not event.get("claim_id"):
        raise HTTPException(400, "Check requires claim_id")
    state = sessions[session]
    if kind == "turn":
        old = state["turns"].get(event["id"])
        if old and old.get("pass", 1) > event.get("pass", 1):
            return False
        state["turns"][event["id"]] = event
    elif kind == "claim":
        state["claims"][event["id"]] = event
    elif kind == "claim.retract":
        state["claims"].pop(event["id"], None)
    elif kind == "check":
        state["checks"][event["claim_id"]] = event
    elif kind == "graph.patch":
        for node in event.get("remove_nodes", []):
            node_id = node if isinstance(node, str) else node["id"]
            state["nodes"].pop(node_id, None)
            state["edges"] = {key: edge for key, edge in state["edges"].items() if node_id not in key[:2]}
        for node in event.get("add_nodes", []):
            state["nodes"][node["id"]] = {**state["nodes"].get(node["id"], {}), **node}
        for node in event.get("update_nodes", []):
            state["nodes"][node["id"]] = node if node["id"] not in state["nodes"] else {**state["nodes"][node["id"]], **node}
        for edge in event.get("add_edges", []):
            state["edges"][(edge["source"], edge["target"], edge["kind"])] = edge
    elif kind in STORED_BY_ID:
        bucket = state[STORED_BY_ID[kind]]
        bucket[event["id"]] = {**bucket.get(event["id"], {}), **event}
    elif kind == "debate.question":
        state["question"] = event
    elif kind == "floor":
        state["floor"].append(event)
    elif kind == "status":
        state["status"] = event
    for queue in tuple(subscribers):
        queue.put_nowait(event)
    return True


def reset(session: str) -> None:
    sessions[session] = new_state()
    for queue in tuple(subscribers):
        queue.put_nowait({"type": "reset", "session": session})


@app.post("/events")
async def publish(event: dict):
    return {"accepted": ingest(event)}


@app.post("/reset")
async def reset_session(session: str):
    reset(session)
    return {"reset": session}


@app.get("/state")
async def snapshot(session: str):
    state = sessions[session]
    return {"session": session, "question": state["question"], "turns": list(state["turns"].values()), "claims": list(state["claims"].values()),
            "checks": list(state["checks"].values()),
            "graph": {"nodes": list(state["nodes"].values()), "edges": list(state["edges"].values())},
            "speakers": list(state["speakers"].values()), "insights": list(state["insights"].values()),
            "divisions": list(state["divisions"].values()), "floor": state["floor"], "status": state["status"]}


@app.get("/stream")
async def stream(types: str = "", session: str = ""):
    selected = set(types.split(",")) if types else set()
    queue = asyncio.Queue()
    subscribers.add(queue)

    async def events():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), 15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if (not selected or event["type"] in selected) and (not session or event["session"] == session):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            subscribers.discard(queue)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
