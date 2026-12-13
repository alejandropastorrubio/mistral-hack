"""Offline regression tests for queued media imports, isolated staging and cancellation."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from despatch.live import catalog, server, sessions
from despatch.live.test_phase2 import _FakeYtDlp
from despatch.live.jobs import JobManager


class ImportQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.video = self.root / "video"
        self.video.mkdir()
        for p in (patch.object(sessions, "IMPORTED", self.root / "sessions"),
                  patch.object(sessions, "VIDEO_DIR", self.video), patch.object(catalog, "VIDEO_DIR", self.video),
                  patch.object(catalog, "_yt_dlp_bin", lambda: "yt-dlp"),
                  patch.object(catalog, "_ffmpeg_on_path", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        self.manager = JobManager(max_concurrent=1)
        self.importer = catalog.Importer(self.manager)

    def start(self, event):
        return self.importer.start(event, "Same title", "House of Commons", "2026-01-01T12:00:00Z", 0, 10)

    async def test_global_cap_and_cancel_before_admission(self):
        gate = asyncio.Event()
        started = []

        async def download(job, *args):
            started.append(job["id"])
            await gate.wait()

        self.importer._run = download
        first, skipped, last = [self.start(event) for event in ("a", "b", "c")]
        await asyncio.sleep(0)
        self.assertEqual(len(started), 1)
        self.assertEqual(len({first["id"], skipped["id"], last["id"]}), 3)
        self.assertEqual([j["state"] for j in (first, skipped, last)], ["downloading", "queued", "queued"])
        self.manager.cancel(skipped["id"])
        gate.set()
        await asyncio.gather(*self.manager._tasks.values(), return_exceptions=True)
        self.assertEqual(started, [first["id"], last["id"]])
        self.assertEqual(skipped["state"], "cancelled")
        self.assertFalse(list(self.video.iterdir()))
        self.assertFalse(list(self.root.glob(".import-*")))

    async def test_exclusive_reservation_and_no_clobber_if_an_old_video_exists(self):
        with catalog.media_workspace("reserved") as owner:
            with self.assertRaises(FileExistsError):
                with catalog.media_workspace("reserved"):
                    self.fail("duplicate reservation")
            self.assertTrue(owner.is_dir())
        original = self.video / "import_old.mp4"
        original.write_bytes(b"keep")
        with (patch.object(catalog, "media_id", return_value="old"),
              patch.object(asyncio, "create_subprocess_exec", _FakeYtDlp([])),
              self.assertLogs("despatch.live.jobs", "WARNING")):
            job = self.start("a")
            await self.manager._tasks[job["id"]]
        self.assertEqual(job["state"], "failed")
        self.assertEqual(original.read_bytes(), b"keep")
        self.assertFalse(sessions.load_imported())
        self.assertFalse(list(self.root.glob(".import-*")))

    async def test_cancellation_during_process_creation_reaps_the_started_tool(self):
        spawn = asyncio.create_subprocess_exec
        starting, release = asyncio.Event(), asyncio.Event()
        processes = []

        async def delayed(*cmd, **options):
            proc = await spawn(sys.executable, "-c", "import time; time.sleep(15)", **options)
            processes.append(proc)
            starting.set()
            await release.wait()
            return proc

        with patch.object(asyncio, "create_subprocess_exec", delayed):
            job = self.start("a")
            try:
                async with asyncio.timeout(6):
                    await starting.wait()
                    self.importer.cancel(job["id"])
                    release.set()
                    await self.manager.shutdown()
            finally:
                release.set()
                for proc in processes:
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()
                        self.fail("tool survived cancellation")
        self.assertEqual(job["state"], "cancelled")
        self.assertFalse(list(self.root.glob(".import-*")))

    async def test_download_and_analysis_caps_do_not_block_each_other(self):
        with patch.dict(os.environ, {"DESPATCH_MAX_CONCURRENT_DOWNLOADS": "1",
                                     "DESPATCH_MAX_CONCURRENT_ANALYSES": "1"}):
            manager = JobManager(max_concurrent=3)
        gate = asyncio.Event()
        started = []

        async def work(update):
            started.append(True)
            await gate.wait()

        jobs = [manager.submit(kind, title=kind, coro_factory=work) for kind in
                ("import_parliamentlive", "import_url", "batch_analyse", "batch_analyse")]
        await asyncio.sleep(0)
        self.assertEqual([j["state"] for j in jobs], ["running", "queued", "running", "queued"])
        self.assertEqual(len(started), 2)
        await manager.shutdown()
        self.assertTrue(all(j["state"] == "cancelled" for j in jobs))
        self.assertEqual(len(started), 2)

    @unittest.skipUnless(os.name == "posix", "the pilot runs POSIX process groups")
    async def test_cancelling_one_of_two_identical_events_stops_its_child_before_cleanup(self):
        # The local stand-in for yt-dlp launches a helper with inherited pipes, just as ffmpeg does.
        helper = """
import signal, sys, time
from pathlib import Path
def stop(*args):
    Path(sys.argv[2]).write_text(str(Path(sys.argv[1]).exists()))
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
print("time=00:01:00", flush=True)
time.sleep(15)
"""
        parent = """
import signal, subprocess, sys
from pathlib import Path
Path(sys.argv[1]).write_bytes(b'incomplete')
signal.signal(signal.SIGTERM, lambda *args: None)
child = subprocess.Popen([sys.executable, '-c', *sys.argv[2:]])
child.wait()
"""
        survivor = """
import sys, time
from pathlib import Path
print("time=00:02:00", flush=True)
for i in range(1500):
    if Path(sys.argv[2]).exists():
        Path(sys.argv[1]).write_bytes(b'unrelated')
        break
    time.sleep(.01)
"""
        manager = JobManager(max_concurrent=2)
        self.importer = catalog.Importer(manager)
        spawn = asyncio.create_subprocess_exec
        paths, processes = {}, {}
        released = self.root / "release"
        stopped = self.root / "stopped"

        async def local(*args, **kwargs):
            key = args[-1].split("/")[-1]
            target = paths[key] = Path(args[args.index("-o") + 1])
            params = (parent, target, helper, target, stopped) if key == "a" else (survivor, target, released)
            proc = await spawn(sys.executable, "-c", *params, **kwargs)
            processes[key] = proc
            return proc

        queue = manager.subscribe()
        with patch.object(asyncio, "create_subprocess_exec", local):
            first, other = self.start("a"), self.start("b")
            try:
                async with asyncio.timeout(8):
                    while not (first["progress"] and other["progress"]):
                        await queue.get()
                    self.assertNotEqual(paths["a"].parent, paths["b"].parent)
                    self.assertFalse(list(self.video.iterdir()), "partial media must stay outside the public mount")
                    with patch.object(server, "jobs", manager):
                        cancelled = await server.cancel_job(first["id"])
                    self.assertEqual(cancelled["job"]["state"], "cancelled")
                    self.assertEqual(stopped.read_text(), "True", "child stopped before its directory disappeared")
                    self.assertIsNotNone(processes["a"].returncode)
                    self.assertFalse(paths["a"].parent.exists())
                    self.assertTrue(paths["b"].parent.exists())
                    self.assertIsNone(processes["b"].returncode)
                    released.touch()
                    await manager._tasks[other["id"]]
            finally:
                released.touch(exist_ok=True)
                await manager.shutdown()
        self.assertEqual(other["state"], "ready", other)
        self.assertEqual(set(sessions.load_imported()), {other["session"]})
        self.assertEqual([f.read_bytes() for f in self.video.iterdir()], [b"unrelated"])

    async def test_url_batch_handoff_does_not_deadlock_a_single_slot(self):
        started = []
        async def analysis(update):
            started.append("analysis")

        async def ready(cfg, mode, job):
            self.assertEqual(mode, "batch")
            self.assertEqual(cfg.video_path.read_bytes(), b"merged-mp4")
            started.append("saved")
            next_job = self.manager.submit("batch_analyse", title="Analyse", session=cfg.id, coro_factory=analysis)
            job["batch_job_id"] = next_job["id"]

        self.importer.on_session_ready = ready
        fake = _FakeYtDlp(["DESPATCH_TITLE:Test"])
        with patch.object(asyncio, "create_subprocess_exec", fake):
            job = self.importer.start_url("https://example.com/test", mode="batch")
            self.assertEqual(job["state"], "queued")
            async with asyncio.timeout(3):
                await self.manager._tasks[job["id"]]
                await self.manager._tasks[job["batch_job_id"]]
        self.assertEqual(started, ["saved", "analysis"])
        self.assertEqual(job["state"], "ready")
        self.assertEqual(list(self.video.iterdir()), [sessions.load_imported()[job["session"]].video_path])

    async def test_link_and_parliament_imports_save_their_own_document_holds_before_handoff(self):
        ready = AsyncMock()
        self.importer.on_session_ready = ready
        with patch.object(asyncio, "create_subprocess_exec", _FakeYtDlp([])):
            url = self.importer.start_url("https://example.com/doc", mode="batch", pending_references=2)
            parl = self.importer.start("event", "Day", "House of Commons", "2026-01-01T12:00:00Z",
                                       0, 10, pending_references=1)
            await asyncio.gather(*self.manager._tasks.values())
        saved = sessions.load_imported()
        self.assertEqual(saved[url["session"]].pending_references, 2)
        self.assertEqual(saved[parl["session"]].pending_references, 1)
        self.assertEqual([call.args[1] for call in ready.await_args_list], ["live", "live"])

    async def test_failure_leaves_prefix_siblings_intact_and_rolls_back_unsaved_media(self):
        sibling = self.video / "url_same-2.mp4"
        sibling.write_bytes(b"other")
        with (patch.object(catalog, "media_id", return_value="same"),
              patch.object(asyncio, "create_subprocess_exec", _FakeYtDlp([], code=1, partial=True))):
            job = self.importer.start_url("https://example.com/clip")
            await self.manager._tasks[job["id"]]
        self.assertEqual(job["state"], "failed")
        with (patch.object(asyncio, "create_subprocess_exec", _FakeYtDlp([])),
              patch.object(sessions.SessionConfig, "save", side_effect=OSError("disk full")),
              self.assertLogs("despatch.live.jobs", "WARNING")):
            job = self.start("second")
            await self.manager._tasks[job["id"]]
        self.assertEqual(job["state"], "failed")
        self.assertEqual(list(self.video.iterdir()), [sibling])
        self.assertEqual(sibling.read_bytes(), b"other")

    async def test_same_name_uploads_have_separate_conversion_paths_and_a_shared_limit(self):
        entered, release = asyncio.Event(), asyncio.Event()
        paths = []

        async def convert(source, target, audio_only):
            paths.append(source.parent)
            entered.set()
            await release.wait()
            target.write_bytes(source.read_bytes())
            return True

        with (patch.object(server, "jobs", self.manager), patch.object(server, "VIDEO_DIR", self.video),
              patch.object(server, "_media_meta", AsyncMock(return_value=(None, None))),
              patch.object(server, "_ffmpeg_to_mp4", convert)):
            transport = httpx.ASGITransport(app=server.api)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                async def upload(data):
                    response = await client.post("/live/upload", files={"file": ("Same.mov", data)})
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()["session"]
                async with asyncio.timeout(5):
                    first = asyncio.create_task(upload(b"one"))
                    await entered.wait()
                    second = asyncio.create_task(upload(b"two"))
                    while len(list(self.root.glob(".import-*/source.mov"))) < 2:
                        await asyncio.sleep(0.01)
                    self.assertEqual(len(paths), 1)
                    release.set()
                    ids = await asyncio.gather(first, second)
        self.assertEqual(len(set(paths)), 2)
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual([sessions.load_imported()[sid].video_path.read_bytes() for sid in ids], [b"one", b"two"])
        self.assertFalse(list(self.root.glob(".import-*")))
