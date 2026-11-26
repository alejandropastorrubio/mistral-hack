"""Kill the runtime in the middle of fact-checks, start it again: every check completes exactly once (A5).

    uv run --no-sync python -m unittest src/despatch/factcheck/test_durable.py

A child process runs the hub, the job runner and the real fact-check worker (`worker.main` and
`process`, with the research itself replaced by a timed fake, so no network or API). The test posts
claims, SIGKILLs the child while the checks are in flight, starts it again on the same store and
waits. It runs on SQLite and on Postgres (embedded, see `despatch.hub.pgtest`).
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
import tempfile

import httpx

from despatch.hub import pgtest
from despatch.hub.store import Hub

SESSION = "durable-test"          # not a built-in sitting: the worker checks every checkable claim
CLAIMS = [f"c_0001_{i}" for i in range(1, 4)]


def claim(cid: str) -> dict:
    return {"type": "claim", "id": cid, "turn_id": "t_0001", "session": SESSION, "checkable": True,
            "argument": f"Unemployment fell by {cid[-1]}00,000 last year.", "quote": "x", "t_audio": 1.0,
            "topic": "Jobs", "topic_id": "jobs", "speaker": "Jane Doe (synthetic)"}


# ------------------------------------------------------------------------------------ the child
async def child(store: str, port: int) -> None:
    os.environ["DESPATCH_HUB"] = f"http://127.0.0.1:{port}"
    os.environ.setdefault("MISTRAL_API_KEY", "test-not-used")
    import uvicorn

    from despatch.factcheck import worker
    from despatch.hub.app import create_app
    from despatch.hub.jobs import Runner

    run = os.environ["RUN"]
    final_s = float(os.environ.get("FINAL_S", "0.3"))
    crash_after_final = os.environ.get("CRASH_AFTER_FINAL")

    async def investigate(client, mistral, claim, turn, retriever=None, prefetched=None, on_sources=None,
                          quick=False, extra=None):
        if quick:
            await asyncio.sleep(0.1)
            return worker.Verdict(status="context", summary="Quick look.")
        await asyncio.sleep(final_s)          # the long reasoning pass: the moment to be killed in
        return worker.Verdict(status="supported", summary=f"Checked in run {run}.", conclusion="Supported.")

    original_final = worker.publish_final

    async def publish_final(client, check, claim, reason=None):
        await original_final(client, check, claim, reason)
        if crash_after_final and claim["id"] == crash_after_final:
            os._exit(9)                       # published, but the job is not marked done yet

    async def no_preload(*_):
        return None

    worker.investigate, worker.publish_final, worker.DEEP_FALLBACK = investigate, publish_final, False
    worker.library.preload = no_preload
    hub = Hub(Path(store)) if store.endswith(".sqlite3") else Hub(database_url=store)
    runner = Runner(hub.jobs, owner=f"test:{port}", poll=0.05, lease=5)
    server = uvicorn.Server(uvicorn.Config(create_app(hub), host="127.0.0.1", port=port, log_level="warning",
                                          timeout_graceful_shutdown=1))

    async def checker():
        while not server.started:
            await asyncio.sleep(0.02)
        await worker.main(runner=runner)

    others = [asyncio.create_task(runner.run()), asyncio.create_task(checker())]
    await server.serve()                      # until SIGTERM
    await runner.stop()
    for task in others:
        task.cancel()
    hub.close()


# ------------------------------------------------------------------------------------ the test
def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Durable:
    def store(self) -> str:
        raise NotImplementedError

    def start(self, run: int, **env) -> subprocess.Popen:
        errors = tempfile.TemporaryFile()
        self.addCleanup(errors.close)
        proc = subprocess.Popen([sys.executable, "-m", "despatch.factcheck.test_durable", "child", self.where, str(self.port)],
                                env={**os.environ, "RUN": str(run), **{k: str(v) for k, v in env.items()}},
                                stdout=subprocess.DEVNULL, stderr=errors)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{self.url}/jobs", timeout=1).status_code == 200:
                    time.sleep(1.2)           # the worker connects to the stream a moment later
                    return proc
            except httpx.HTTPError:
                time.sleep(0.1)
        proc.kill()
        errors.seek(0)
        self.fail(f"child did not start: {errors.read().decode()[-2000:]}")

    def checks(self) -> list[dict]:
        return [e for e in httpx.get(f"{self.url}/state", params={"session": SESSION}).json()["checks"]]

    def wait(self, ok, what: str, timeout: float = 20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if ok():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def log_events(self) -> list[dict]:
        hub = Hub(Path(self.where)) if self.where.endswith(".sqlite3") else Hub(database_url=self.where)
        try:
            return [e for e in hub.events if e["type"] == "check"], {j: hub.jobs.get(j) for j in self.job_keys(hub)}
        finally:
            hub.close()

    def job_keys(self, hub):
        out = []
        for cid in CLAIMS:
            from despatch.factcheck.prechecked import fingerprint
            out.append(f"check:{SESSION}:{cid}:{fingerprint(claim(cid))[:16]}")
        return out

    def setUp(self):
        self.where = self.store()
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"

    def test_killed_mid_check_completes_each_check_exactly_once(self):
        first = self.start(1, FINAL_S=30)            # the reasoning pass never finishes in run 1
        httpx.post(f"{self.url}/events", json=[claim(c) for c in CLAIMS]).raise_for_status()
        self.wait(lambda: sum(1 for k in self.checks() if k["summary"] == "Quick look.") == len(CLAIMS), "quick checks")
        first.send_signal(signal.SIGKILL)
        first.wait(10)
        events, jobs = self.log_events()
        self.assertEqual([e for e in events if e.get("final")], [], "killed before any final verdict")
        self.assertEqual({j.state for j in jobs.values()}, {"running"}, "the jobs were in flight")

        second = self.start(2, FINAL_S=0.3)
        self.wait(lambda: sum(1 for k in self.checks() if k.get("final")) == len(CLAIMS), "final verdicts")
        self.wait(lambda: httpx.get(f"{self.url}/jobs").json()["jobs"].get("done") == len(CLAIMS), "jobs done")
        second.terminate()
        second.wait(10)
        events, jobs = self.log_events()
        for cid in CLAIMS:
            mine = [e for e in events if e["claim_id"] == cid]
            finals = [e for e in mine if e.get("final")]
            self.assertEqual(len(finals), 1, f"{cid}: exactly one final verdict")
            self.assertEqual(finals[0]["summary"], "Checked in run 2.")
            self.assertEqual(sum(1 for e in mine if e["summary"] == "Checking sources."), 1,
                             f"{cid}: the re-run's identical first update was not stored again")
        self.assertEqual({(j.state, j.attempts) for j in jobs.values()}, {("done", 2)})

    def test_killed_between_publishing_and_marking_done(self):
        first = self.start(1, CRASH_AFTER_FINAL=CLAIMS[0])
        httpx.post(f"{self.url}/events", json=[claim(c) for c in CLAIMS]).raise_for_status()
        first.wait(20)                               # dies right after publishing that final verdict
        self.assertEqual(first.returncode, 9)
        second = self.start(2)
        self.wait(lambda: httpx.get(f"{self.url}/jobs").json()["jobs"].get("done") == len(CLAIMS), "jobs done")
        second.terminate()
        second.wait(10)
        events, jobs = self.log_events()
        finals = [e for e in events if e["claim_id"] == CLAIMS[0] and e.get("final")]
        self.assertEqual([e["summary"] for e in finals], ["Checked in run 1."],
                         "the re-run's final verdict was not stored a second time")
        self.assertEqual(jobs[self.job_keys(None)[0]].attempts, 2)
        for cid in CLAIMS[1:]:
            self.assertEqual(sum(1 for e in events if e["claim_id"] == cid and e.get("final")), 1)


class SqliteDurable(Durable, unittest.TestCase):
    def store(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return str(Path(folder.name) / "events.sqlite3")


class PostgresDurable(Durable, unittest.TestCase):
    def store(self):
        url = pgtest.fresh_database()
        if not url:
            self.skipTest(pgtest.WHY_NOT)
        return url


if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        asyncio.run(child(sys.argv[2], int(sys.argv[3])))
    else:
        unittest.main()
