"""Comprobaciones offline del hub (sin red ni API).

    uv run python -m despatch.hub.selftest
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from starlette.testclient import TestClient

from .app import _frame, create_app
from .store import Hub

S = "selftest"


def turn(tid, text="Some words here.", pass_=1, **kw):
    return {"type": "turn", "id": tid, "session": S, "speaker": "Jane Doe (synthetic)", "member_id": None,
            "party": None, "t_start": 10.0, "t_end": 20.0, "text": text, "pass": pass_, **kw}


def claim(cid, tid="t_0001", **kw):
    return {"type": "claim", "id": cid, "turn_id": tid, "session": S, "argument": "Said x.", "t_audio": 12.0, **kw}


def patch(add=(), edges=(), remove=()):
    return {"type": "graph.patch", "session": S, "t_audio": 12.0, "add_nodes": list(add),
            "add_edges": list(edges), "update_nodes": [], "remove_nodes": list(remove)}


def test_post_validates_and_is_all_or_nothing():
    c = TestClient(create_app())
    assert c.post("/events", content="nope").status_code == 400
    assert c.post("/events", json={"type": "turn", "id": "t_0001"}).status_code == 400  # sin session
    r = c.post("/events", json=[turn("t_0001"), {"type": "claim", "session": S}])       # claim sin id
    assert r.status_code == 400 and "id" in r.json()["error"], r.text
    assert c.get("/state").json()["seq"] == 0, "una lista con un evento malo no publica nada"
    assert c.post("/events", json=[turn("t_0001"), claim("c_0001_1")]).json() == {"seq": [1, 2]}


def test_state_applies_passes_retracts_checks_and_patches():
    c = TestClient(create_app())
    c.post("/events", json=[
        turn("t_0001", "first pass"), turn("t_0001", "second pass", pass_=2),
        claim("c_0001_1"), claim("c_0001_2"),
        {"type": "check", "id": "k1", "claim_id": "c_0001_1", "session": S, "status": "unverified"},
        {"type": "check", "id": "k2", "claim_id": "c_0001_1", "session": S, "status": "supported"},
        {"type": "check", "id": "k3", "claim_id": "c_0001_2", "session": S, "status": "unverified"},
        {"type": "claim.retract", "id": "c_0001_2", "session": S, "turn_id": "t_0001"},
        patch(add=[{"id": "topic:x", "kind": "topic"}, {"id": "mp:x/a", "kind": "mp"}],
              edges=[{"source": "mp:x/a", "target": "topic:x", "kind": "spoke_on"}]),
        patch(remove=["mp:x/a"]),
        {"type": "debrief", "session": S},  # tipos desconocidos: se guardan y se emiten, no rompen
    ])
    st = c.get("/state", params={"session": S}).json()
    assert [t["text"] for t in st["turns"]] == ["second pass"], st["turns"]
    assert [x["id"] for x in st["claims"]] == ["c_0001_1"]
    assert [(k["claim_id"], k["status"]) for k in st["checks"]] == [("c_0001_1", "supported")]
    assert [n["id"] for n in st["graph"]["nodes"]] == ["topic:x"] and st["graph"]["edges"] == []
    assert st["seq"] == 11
    every = c.get("/state").json()
    assert set(every["sessions"]) == {S} and every["sessions"][S]["claims"] == st["claims"]


def test_since_and_filters():
    hub = Hub()
    hub.publish([turn("t_0001"), claim("c_0001_1"), turn("t_0002"), {**claim("c_x"), "session": "other"}])
    sub = hub.subscribe({"claim"}, S)
    assert [seq for seq, _ in hub.since(0, sub)] == [2]
    sub_all = hub.subscribe(None, None)
    assert [seq for seq, _ in hub.since(2, sub_all)] == [3, 4]
    hub.publish([claim("c_0002_1", "t_0002")])
    assert sub.queue.get_nowait()[0] == 5 and sub_all.queue.qsize() == 1
    # reconectar: desde el cursor; sin cursor, solo lo nuevo; un cursor de un hub anterior
    # (reiniciado sin --log, así que su seq volvió a empezar) recibe todo lo de este hub
    assert hub.resume(None, sub_all) == ([], 5)
    assert [s for s, _ in hub.resume(3, sub_all)[0]] == [4, 5] and hub.resume(3, sub_all)[1] == 5
    assert hub.resume(5, sub)[1] == 5 and hub.resume(5, sub)[0] == []
    backlog, last = hub.resume(88, sub_all)
    assert [s for s, _ in backlog] == [1, 2, 3, 4, 5] and last == 5


def test_log_survives_restart():
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "hub" / "events.jsonl"
        first = Hub(log)
        first.publish([turn("t_0001"), claim("c_0001_1"), patch(add=[{"id": "topic:x", "kind": "topic"}])])
        again = Hub(log)
        assert again.seq == 3 and again.state() == first.state()


def test_sqlite_log_survives_restart_and_imports_jsonl():
    with tempfile.TemporaryDirectory() as d:
        old = Path(d) / "events.jsonl"
        Hub(old).publish([turn("t_0001"), claim("c_0001_1")])
        db = Path(d) / "events.sqlite3"
        first = Hub(db, import_jsonl=old)
        assert first.seq == 2, "the old JSONL log is imported once"
        first.publish([turn("t_0002"), patch(add=[{"id": "topic:x", "kind": "topic"}])])
        first.close()
        again = Hub(db, import_jsonl=old)
        assert again.seq == 4 and again.state() == first.state(), "nothing lost, nothing imported twice"
        try:
            again.publish([turn("t_0003"), {"type": "claim", "session": S}])
        except ValueError:
            pass
        again.close()
        assert Hub(db).seq == 4, "a rejected batch writes nothing"


def test_sse_frames_parse_with_block3_client():
    from despatch.graph.hub import SSEParser, unwrap
    ev = claim("c_0001_1", argument="Said \"quotes\", £180bn and\nnewlines.")
    parser, got = SSEParser(), None
    for line in _frame(7, ev).split("\n"):
        got = parser.feed(line) or got
    assert got["id"] == "7" and got["event"] == "claim" and unwrap(got["data"]) == ev, got


def test_client_waits_for_hub_whatever_the_start_order():
    import asyncio

    import httpx

    from . import client as client_mod
    from .client import HubClient

    replies = iter([httpx.ConnectError("refused"), (404, "File not found"), (200, {"seq": 3, "sessions": {}})])

    def handler(request):
        r = next(replies)
        if isinstance(r, Exception):
            raise r
        return httpx.Response(r[0], json=r[1]) if isinstance(r[1], dict) else httpx.Response(r[0], text=r[1])

    async def go():
        lines, old = [], client_mod.BACKOFF
        client_mod.BACKOFF = (0.01, 0.02)
        c = HubClient("http://hub.test", log=lines.append)
        c._http = httpx.AsyncClient(base_url="http://hub.test", transport=httpx.MockTransport(handler))
        try:
            return await c.state(wait=True), lines
        finally:
            client_mod.BACKOFF = old
            await c.close()

    st, lines = asyncio.run(go())
    assert st["seq"] == 3, st
    assert len(lines) == 2 and "ConnectError" in lines[0] and "404" in lines[1], lines


def test_live_page_is_served():
    r = TestClient(create_app()).get("/live")
    assert r.status_code == 200 and "EventSource" in r.text


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> int:
    failed = 0
    for test in TESTS:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    return failed


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
