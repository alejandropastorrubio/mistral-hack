"""Durable live work (A5): a closed turn's analysis, reading and topic brief survive a restart.

    DESPATCH_PORT=8121 uv run --no-sync python -m unittest src/despatch/live/test_work.py
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from despatch.hub.jobs import Runner
from despatch.hub.store import Hub
from despatch.live import server, work as live_work

S = "work-test"


def turn(tid="t_00001000"):
    return {"type": "turn", "id": tid, "session": S, "speaker": "Jane Doe (synthetic)", "speaker_key": "jane",
            "side": "government", "t_start": 1.0, "t_end": 9.0, "text": "We will build more homes this year."}


class LiveWork(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "hub.sqlite3"
        self.hub = Hub(self.path)
        self.addCleanup(self.hub.close)
        old = server.hub, server.work
        self.addCleanup(lambda: (setattr(server, "hub", old[0]), setattr(server, "work", old[1])))
        server.hub = self.hub
        server.work = Runner(self.hub.jobs, owner="live:test", poll=0.02, backoff=(0.01, 0.02), max_attempts=2)

    def runtime(self, **methods):
        rt = server.Runtime.__new__(server.Runtime)
        rt.cfg = SimpleNamespace(id=S, mic=False)
        rt.turns, rt.stats, rt.topic_claims = [], {"turns": 0, "claims": 0}, {}
        rt.analyzer = SimpleNamespace(observe=lambda t: None)
        rt.spawn = lambda coro: coro.close()
        rt.published = []
        rt.publish = rt.published.append
        for name, fn in methods.items():
            setattr(rt, name, fn)
        return rt

    def run_jobs(self, runner: Runner):
        async def go():
            task = asyncio.create_task(runner.run())
            await runner.drain(10)
            await runner.stop()
            task.cancel()
        asyncio.run(go())

    def test_closed_turn_work_is_queued_and_resumed_after_a_restart(self):
        rt = self.runtime()
        event = turn()
        self.hub.publish([event])
        asyncio.run(rt.on_close(event, SimpleNamespace(who=None)))
        self.assertEqual(self.hub.jobs.counts(), {"pending": 2}, "analyse + read written before any work")

        self.hub.close()                       # "the server stops" with the work still pending
        self.hub = server.hub = Hub(self.path)
        calls, failures = [], []

        class Fake:
            async def analyse(self, t):
                if not failures:
                    failures.append(1)
                    raise RuntimeError("Mistral 503")
                calls.append(("analyse", t["id"]))
                live_work.submit(runner, "brief", S, 99, topic="housing")

            async def read(self, t):
                calls.append(("read", t["id"]))

            async def brief(self, topic):
                calls.append(("brief", topic))

        async def runtime_for(session):
            self.assertEqual(session, S)
            return Fake()

        runner = Runner(self.hub.jobs, owner="live:test", poll=0.02, backoff=(0.01, 0.02))
        live_work.install(runner, runtime_for)
        self.run_jobs(runner)
        self.assertEqual(sorted(calls), [("analyse", event["id"]), ("brief", "housing"), ("read", event["id"])])
        self.assertEqual(self.hub.jobs.counts(), {"done": 3})

    def test_analysis_failure_is_retried_before_it_is_published(self):
        attempts = []

        async def broken(t):
            attempts.append(1)
            raise RuntimeError("upstream timeout")

        rt = self.runtime()
        rt.analyzer = SimpleNamespace(observe=lambda t: None, analyse=broken)
        asyncio.run(rt.analyse(turn()))
        self.assertEqual([e.get("analysis") for e in rt.published], ["failed"], "outside a job: as before")

        rt.published.clear()
        attempts.clear()

        async def handler(job):
            await rt.analyse(job.payload["turn"])

        server.work.register("analyse", handler)
        live_work.submit(server.work, "analyse", S, 1, turn=turn())
        self.run_jobs(server.work)
        self.assertEqual(len(attempts), 2, "retried once (max_attempts=2)")
        self.assertEqual([e.get("analysis") for e in rt.published], ["failed"], "published only after the last attempt")

    def test_reset_drops_the_sittings_queued_work(self):
        live_work.submit(server.work, "analyse", S, 5, turn=turn())
        live_work.submit(server.work, "read", "other", 6, turn=turn())
        server.work.submit("check", f"check:{S}:c_1:abc", {"claim": {}}, S)
        live_work.drop(server.work, S)
        self.assertEqual(self.hub.jobs.counts(), {"superseded": 2, "pending": 1})


if __name__ == "__main__":
    unittest.main()
