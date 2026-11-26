"""The same contract against both durable backends: SQLite and Postgres (A4, A5).

    uv run --no-sync python -m unittest src/despatch/hub/test_store.py

Postgres runs against `DESPATCH_TEST_DATABASE_URL`, or an embedded Postgres 16 (`uv sync --group pgtest`);
without either the Postgres cases are skipped with the reason.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
import time
import unittest
from pathlib import Path

from starlette.testclient import TestClient

from despatch.hub import jobs as J
from despatch.hub import pgtest
from despatch.hub.app import create_app
from despatch.hub.store import Hub

S = "contract"


def turn(tid, text="Words.", **kw):
    return {"type": "turn", "id": tid, "session": S, "speaker": "Jane Doe (synthetic)", "t_start": 1.0,
            "t_end": 2.0, "text": text, **kw}


def claim(cid, **kw):
    return {"type": "claim", "id": cid, "turn_id": "t_1", "session": S, "argument": "x", "t_audio": 1.5, **kw}


def check(cid, status="unverified", **kw):
    return {"type": "check", "id": "k" + cid, "claim_id": cid, "session": S, "status": status, **kw}


def sse_frames(text: str) -> list[tuple[int, dict]]:
    out, seq = [], None
    for line in text.splitlines():
        if line.startswith("id:"):
            seq = int(line[3:])
        elif line.startswith("data:"):
            out.append((seq, json.loads(line[5:])))
    return out


@contextlib.contextmanager
def serve(app):
    """Run an ASGI app on a free local port in a thread (httpx's ASGI transport does not stream)."""
    import socket
    import threading

    import uvicorn
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(5)


def read_sse(url: str, headers: dict, until: str, timeout: float = 10) -> str:
    import httpx
    text = ""
    with httpx.stream("GET", url, headers=headers, timeout=timeout) as r:
        for chunk in r.iter_text():
            text += chunk
            if until in text:
                break
    return text


class Contract:
    """Mixed into one TestCase per backend; `open()` returns a Hub on the same store every time."""

    def open(self) -> Hub:
        raise NotImplementedError

    def hub(self) -> Hub:
        hub = self.open()
        self.addCleanup(hub.close)
        return hub

    # -- events -------------------------------------------------------------------
    def test_publish_survives_restart(self):
        first = self.open()
        self.assertEqual(first.publish([turn("t_1"), claim("c_1"), check("c_1", "supported")]), [1, 2, 3])
        state = first.state()
        first.close()
        again = self.hub()
        self.assertEqual(again.seq, 3)
        self.assertEqual(again.state(), state)
        self.assertEqual(again.publish([turn("t_2")]), [4])

    def test_rejected_batch_writes_nothing(self):
        hub = self.hub()
        hub.publish([turn("t_1")])
        with self.assertRaises(ValueError):
            hub.publish([turn("t_2"), {"type": "claim", "session": S}])
        self.assertEqual(hub.seq, 1)

    def test_idempotency_key_stores_once(self):
        hub = self.hub()
        sub = hub.subscribe(None, S)
        self.assertEqual(hub.publish([check("c_1")], ["job-1#final"]), [1])
        self.assertEqual(hub.publish([check("c_1", "supported")], ["job-1#final"]), [1], "same key: first copy wins")
        self.assertEqual(hub.publish([turn("t_1", rev=1), turn("t_1", rev=1), turn("t_1", rev=2)]), [2, 2, 3])
        self.assertEqual(sub.queue.qsize(), 3, "a duplicate is not fanned out either")
        hub.close()
        again = self.hub()
        self.assertEqual(again.publish([check("c_1", "contradicted")], ["job-1#final"]), [1], "keys survive a restart")
        self.assertEqual(again.publish([turn("t_1", rev=2)]), [3])
        self.assertEqual(again.seq, 3)
        self.assertEqual(again.state(S)["checks"][0]["status"], "unverified")

    def test_idempotency_key_header(self):
        c = TestClient(create_app(self.hub()))
        one = c.post("/events", json=check("c_1"), headers={"Idempotency-Key": "abc"}).json()
        two = c.post("/events", json=check("c_1", "supported"), headers={"Idempotency-Key": "abc"}).json()
        batch = c.post("/events", json=[turn("t_1"), claim("c_1")], headers={"Idempotency-Key": "b"}).json()
        again = c.post("/events", json=[turn("t_1"), claim("c_1")], headers={"Idempotency-Key": "b"}).json()
        self.assertEqual((one, two, batch, again), ({"seq": [1]}, {"seq": [1]}, {"seq": [2, 3]}, {"seq": [2, 3]}))
        self.assertEqual(c.get("/state").json()["seq"], 3)

    def test_last_event_id_resumes_after_restart(self):
        first = self.open()
        first.publish([turn("t_1"), claim("c_1"), claim("c_2"), turn("t_2")])
        first.close()
        hub = self.hub()
        sub = hub.subscribe({"claim"}, S)
        backlog, last = hub.resume(1, sub)
        self.assertEqual([(s, e["id"]) for s, e in backlog], [(2, "c_1"), (3, "c_2")])
        self.assertEqual(last, 3)
        with serve(create_app(hub)) as base:   # the SSE endpoint itself, with the header a browser sends
            text = read_sse(f"{base}/stream", {"Last-Event-ID": "2"}, until='"t_2"')
        self.assertEqual([(s, e["id"]) for s, e in sse_frames(text)], [(3, "c_2"), (4, "t_2")])

    def test_snapshots_restore_state(self):
        first = self.open()
        first.SNAPSHOT_EVERY = 3
        first.publish([turn("t_1"), claim("c_1"), check("c_1"), claim("c_2"),
                       {"type": "graph.patch", "session": S, "add_nodes": [{"id": "a"}, {"id": "b"}],
                        "add_edges": [{"source": "a", "target": "b", "kind": "k"}]},
                       {"type": "claim.retract", "id": "c_2", "session": S}, check("c_1", "supported")])
        state = first.state(S)
        snaps = first.backend.snapshots()
        self.assertEqual(snaps[S][0], 6, "a snapshot every 3 events of the sitting")
        first.close()                       # also snapshots what came after
        reopened = self.open()
        self.assertEqual(reopened.backend.snapshots()[S][0], 7)
        reopened.close()
        again = self.hub()
        self.assertEqual(again.state(S), state)
        self.assertEqual(len(again.events), 7, "the events themselves are all still there")

    def test_reset_clears_the_sitting(self):
        hub = self.hub()
        hub.publish([turn("t_1"), claim("c_1"), {"type": "session.reset", "session": S}, turn("t_2")])
        self.assertEqual([t["id"] for t in hub.state(S)["turns"]], ["t_2"])
        hub.close()
        self.assertEqual([t["id"] for t in self.hub().state(S)["turns"]], ["t_2"])

    # -- jobs ---------------------------------------------------------------------
    def test_job_queue_rules(self):
        jobs = self.hub().jobs
        self.assertTrue(jobs.enqueue("check", "check:a", {"claim": {"id": "a"}}, S))
        self.assertFalse(jobs.enqueue("check", "check:a", {"claim": {"id": "other"}}, S), "one job per key")
        self.assertTrue(jobs.enqueue("brief", "brief:x", {}, S, delay=60))
        self.assertIsNone(jobs.claim(["brief"], "w1", 30), "not due yet")
        job = jobs.claim(["check"], "w1", 0.2)
        self.assertEqual((job.key, job.attempts, job.payload), ("check:a", 1, {"claim": {"id": "a"}}))
        self.assertIsNone(jobs.claim(["check"], "w2", 30), "leased")
        time.sleep(0.3)
        taken = jobs.claim(["check"], "w2", 30)
        self.assertEqual((taken.id, taken.attempts, taken.owner), (job.id, 2, "w2"), "a lapsed lease is taken over")
        self.assertFalse(jobs.finish(job.id, "w1", J.DONE), "the old owner can no longer finish it")
        jobs.checkpoint(taken.id, {"verdict": {"status": "supported"}})
        self.assertTrue(jobs.finish(taken.id, "w2", J.PENDING, "boom", delay=0))
        again = jobs.claim(["check"], "w2", 30)
        self.assertEqual((again.steps, again.attempts), ({"verdict": {"status": "supported"}}, 3))
        self.assertEqual(jobs.recover("w2"), 1, "boot: my running jobs go back to pending")
        self.assertEqual(jobs.get("check:a").state, J.PENDING)
        self.assertTrue(jobs.enqueue("check", "check:a2", {}, S))
        self.assertEqual(jobs.supersede("check:a", keep="check:a2"), 1)
        self.assertEqual(jobs.get("check:a").state, J.SUPERSEDED)
        jobs.set_cursor("factcheck", 41)
        jobs.set_cursor("factcheck", 42)
        self.assertEqual(jobs.cursor("factcheck"), 42)
        self.assertIsNone(jobs.cursor("nobody"))
        self.assertEqual(jobs.counts(), {"pending": 2, "superseded": 1})

    def test_runner_retries_with_backoff_then_gives_up(self):
        hub = self.hub()
        calls: dict[str, list[float]] = {}

        async def flaky(job):
            calls.setdefault(job.key, []).append(time.monotonic())
            if job.key == "ok-on-3" and len(calls[job.key]) < 3:
                raise RuntimeError("upstream 503")
            if job.key == "always":
                raise RuntimeError("bad input")
            hub.publish([check(job.payload["c"], "supported", final=True)], [J.event_key({}, "final")])

        async def go():
            runner = J.Runner(hub.jobs, "test", poll=0.02, max_attempts=3, backoff=(0.05, 1))
            runner.register("check", flaky)
            runner.submit("check", "ok-on-3", {"c": "c_1"}, S)
            runner.submit("check", "always", {"c": "c_2"}, S)
            task = asyncio.create_task(runner.run())
            await runner.drain(10)
            await runner.stop()
            task.cancel()

        asyncio.run(go())
        self.assertEqual(len(calls["ok-on-3"]), 3)
        gaps = [b - a for a, b in zip(calls["ok-on-3"], calls["ok-on-3"][1:])]
        self.assertGreater(gaps[1], gaps[0] * 1.2, f"backoff grows: {gaps}")
        self.assertEqual(hub.jobs.get("ok-on-3").state, J.DONE)
        dead = hub.jobs.get("always")
        self.assertEqual((dead.state, dead.attempts), (J.DEAD, 3))
        self.assertIn("bad input", dead.error)

    def test_steps_are_not_redone_on_resume(self):
        hub = self.hub()
        runs, crashed = [], []

        async def work(job):
            verdict = await J.step("verdict", lambda: expensive(job))
            if not crashed:
                crashed.append(job.attempts)
                raise RuntimeError("killed after the verdict")
            hub.publish([check("c_1", verdict, final=True)], [J.event_key({}, "final")])

        async def expensive(job):
            runs.append(job.attempts)
            return "supported"

        async def go():
            runner = J.Runner(hub.jobs, "test", poll=0.02, backoff=(0.01, 0.01))
            runner.register("check", work)
            runner.submit("check", "check:c_1", {}, S)
            task = asyncio.create_task(runner.run())
            await runner.drain(10)
            await runner.stop()
            task.cancel()

        asyncio.run(go())
        self.assertEqual(runs, [1], "the verdict was computed once, the retry reused it")
        self.assertEqual([e["status"] for e in hub.events if e["type"] == "check"], ["supported"])


class SqliteContract(Contract, unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "events.sqlite3"

    def open(self):
        return Hub(self.path)


class PostgresContract(Contract, unittest.TestCase):
    def setUp(self):
        self.url = pgtest.fresh_database()
        if not self.url:
            self.skipTest(pgtest.WHY_NOT)

    def open(self):
        return Hub(database_url=self.url)

    def test_two_hubs_share_one_log_with_listen_notify(self):
        a, b = self.hub(), self.hub()

        async def go():
            sub = b.subscribe(None, S)         # starts B's LISTEN
            await asyncio.sleep(0.3)
            a.publish([turn("t_1"), claim("c_1")])
            got = [await asyncio.wait_for(sub.queue.get(), 5) for _ in range(2)]
            seqs = b.publish([check("c_1")])
            return got, seqs

        got, seqs = asyncio.run(go())
        self.assertEqual([(s, e["id"]) for s, e in got], [(1, "t_1"), (2, "c_1")], "B saw A's events via NOTIFY")
        self.assertEqual(seqs, [3])
        a.publish([turn("t_2")])               # A catches up with B's event before writing its own
        self.assertEqual([s for s in a.seqs], [1, 2, 3, 4])
        b.resume(None, b.subscribe(None, S))   # B catches up on (re)connect
        self.assertEqual(a.state(S), b.state(S))
        self.assertEqual([e["type"] for e in a.events], ["turn", "claim", "check", "turn"])

    def test_concurrent_claims_never_double_run(self):
        hub = self.hub()
        for i in range(20):
            hub.jobs.enqueue("check", f"k{i}", {}, S)
        other = self.hub()
        taken = []
        for _ in range(12):
            for store, owner in ((hub.jobs, "a"), (other.jobs, "b")):
                job = store.claim(["check"], owner, 60)
                if job:
                    taken.append(job.key)
        self.assertEqual(len(taken), 20)
        self.assertEqual(len(set(taken)), 20)


class Migration(unittest.TestCase):
    def test_imports_jsonl_and_sqlite_once(self):
        from despatch.hub.migrate import migrate
        url = pgtest.fresh_database()
        if not url:
            self.skipTest(pgtest.WHY_NOT)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        jsonl, db = Path(folder.name) / "old.jsonl", Path(folder.name) / "hub-8080.sqlite3"
        Hub(jsonl).publish([turn("t_1"), claim("c_1")])
        source = Hub(db, import_jsonl=jsonl)
        source.publish([check("c_1", "supported"), {"type": "speaker", "id": "jane", "session": "other"},
                        {"type": "claim", "id": "c_9", "session": S, "turn_id": "t_1"}])
        expected = source.state()
        source.close()
        report = migrate([db], url, log=lambda _: None)
        self.assertEqual((report["stored"], report["seq"]), (5, 5))
        self.assertEqual(migrate([db], url, log=lambda _: None)["stored"], 0, "running it again stores nothing")
        hub = Hub(database_url=url)
        self.addCleanup(hub.close)
        self.assertEqual(hub.state(), expected)
        self.assertEqual(set(hub.backend.snapshots()), {S, "other"})
        self.assertEqual(hub.publish([turn("t_2")]), [6], "the live log carries on after the imported one")


class MemoryContract(unittest.TestCase):
    """The memory job store follows the same rules (a hub without a log)."""

    def test_rules(self):
        jobs = Hub().jobs
        self.assertTrue(jobs.enqueue("check", "a", {}, S))
        self.assertFalse(jobs.enqueue("check", "a", {}, S))
        job = jobs.claim(["check"], "w", 30)
        self.assertEqual(job.attempts, 1)
        self.assertTrue(jobs.finish(job.id, "w", J.PENDING, refund=True))
        self.assertEqual(jobs.claim(["check"], "w", 30).attempts, 1)


if __name__ == "__main__":
    unittest.main()
