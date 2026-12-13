"""Offline purge and recovery drills. All operator commands use a disposable pilot disk."""
import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from despatch.factcheck import grounding
from despatch.factcheck.statute import index
from despatch.hub.store import Hub
from despatch.live import sessions
from despatch.live.storage import ArchiveIndex
from despatch.translate.schema import RevisionTracker

DATA = Path(__file__).resolve().parents[1] / "deploy/pilot/arco_data.py"
SECRET = "syntheticcanary"
SID = "demo-1"


class PilotPurgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "disk"
        self.root.mkdir()
        self.live = self.root / "live"
        self.log = self.live / "hub-10000.jsonl"
        self.archive = self.live / "archive-10000.db"
        self.index = self.root / "statute/index.sqlite3"
        self.env = dict(os.environ, ARCO_CLIENT="demo", ARCO_REQUIRE_PERSISTENT_DISK="0",
                        DESPATCH_STATUTE_INDEX=str(self.index), ARCO_DATA_DIR=str(self.root))
        (self.root / ".arco-pilot-data").write_text("client=demo\n")
        for name in (".arco-server.lock", ".arco-ops.lock"):
            (self.root / name).touch()
        for p in (patch.object(sessions, "IMPORTED", self.root / "sessions"),
                  patch.object(index, "INDEX_PATH", self.index),
                  patch.object(grounding, "DOCS_DIR", self.root / "docs")):
            p.start()
            self.addCleanup(p.stop)
        self.save(SID, SECRET, "a.mp4")
        self.save("demo-10", "survivor", "other.mp4")
        for rel in ("video/a.mp4", "thumbs/demo-1.jpg", "faces/demo-1/v1/face.jpg", "voices/demo-1/a.wav",
                    "statute/uploads/demo-1/bill.xml", "docs/demo-1/retired.txt", ".import-demo-1/tmp.part"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(SECRET)
        (self.root / "video/other.mp4").write_text("other")
        hub = Hub(self.log)
        with closing(hub._log), closing(ArchiveIndex(self.archive)) as archive:
            for sid, text in ((SID, SECRET), ("demo-10", "survivor")):
                turn = {"session": sid, "type": "turn", "id": "t", "t_start": 0, "t_end": 1, "text": text,
                        "speaker": "A", "speaker_key": "a", "side": "for", "revision": 4}
                hub.publish([turn, {"session": sid, "type": "session.reset"}, turn])
                archive.set_media_meta(sid, duration_s=11)
                doc = grounding.add_document(sid, label="Bill", text=text * 5)
                index.store_print({"print_id": sid, "bill_key": "bill", "scope_session": sid, "doc_id": doc["id"]},
                                  [{"ref": "3", "text": text}])
            archive.sync_from_hub(hub, sessions.load_imported())
            self.assertTrue(archive.search(SECRET, hub, sessions.load_imported())["sittings"])
        (self.live / "pitch-snapshot-10000.jsonl").write_bytes(self.log.read_bytes())

    def save(self, sid, title, video):
        sessions.SessionConfig(sid, title, "House", "2026-01-01", "2026-01-01T00:00:00Z", video, None, "", (),
                               "", imported=True).save()

    def cli(self, *args, ok=True, env=None):
        result = subprocess.run([sys.executable, *args], capture_output=True, text=True, timeout=15,
                                env=env or self.env)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip() if ok else result.stderr

    def purge(self, *args, sid=SID, ok=True):
        return self.cli("-m", "despatch.live.purge", sid, "--confirm", "demo", *args, ok=ok)

    def fingerprint(self):
        return {str(p.relative_to(self.root)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in self.root.rglob("*") if p.is_file()}

    def test_preview_apply_restart_reuse_and_restore(self):
        old = self.cli("-I", DATA, "backup")
        before = self.fingerprint()
        plan = json.loads(self.purge())
        self.assertEqual(self.fingerprint(), before)
        self.assertTrue(plan["dry_run"])
        self.assertIn(Path(old).name, plan["retained"]["backups"])
        self.assertEqual(plan["events"]["live/hub-10000.jsonl"], 3)
        self.assertIn("docs/demo-1/retired.txt", plan["files"])
        self.assertGreater(plan["rows"]["live/archive-10000.db"]["search_docs"], 0)
        self.assertEqual(plan["rows"]["statute/index.sqlite3"]["provision"], 1)
        result = json.loads(self.purge("--yes"))
        self.assertTrue(result["verified"])
        self.assertTrue(Path(old).exists())
        self.assertNotIn(SID, sessions.load_imported())
        self.assertFalse(grounding.list_documents(SID, include_history=True))
        self.assertIsNone(index.print_provision(SID, "3"))
        self.assertEqual(index.print_provision("demo-10", "3")[1]["text"], "survivor")
        for rel in plan["files"]:
            self.assertFalse((self.root / rel).exists(), rel)
        for path in [self.log, self.live / "pitch-snapshot-10000.jsonl", self.archive, self.index]:
            self.assertNotIn(SECRET.encode(), path.read_bytes())
        self.assertIn("purge", self.cli("-I", DATA, "restore", old, "--confirm", "demo", ok=False))
        self.assertNotIn(SID, sessions.load_imported())
        self.save(SID, "New sitting", "")
        hub = Hub(self.log)
        with closing(hub._log), closing(ArchiveIndex(self.archive)) as archive:
            self.assertNotIn(SID, hub.sessions)
            tracker = RevisionTracker()
            tracker.seed_from_events(hub.events)
            self.assertEqual(tracker.next_revision(SID, "turn", "t"), 1)
            self.assertIsNone(archive.get_media_meta(SID))
            self.assertFalse(archive.search(SECRET, hub, sessions.load_imported())["sittings"])
            self.assertTrue(archive.search("survivor", hub, sessions.load_imported())["sittings"])
        fresh = self.cli("-I", DATA, "backup")
        self.cli("-I", DATA, "restore", fresh, "--confirm", "demo")
        self.assertEqual(sessions.load_imported()[SID].title, "New sitting")
        self.assertIn("purge", self.cli("-I", DATA, "restore", old, "--confirm", "demo", ok=False))

    def test_recovery_requires_external_receipt_and_cannot_downgrade(self):
        old = self.cli("-I", DATA, "backup")
        epoch = json.loads(self.purge("--yes"))["purge_epoch"]
        fresh = self.cli("-I", DATA, "backup")
        target = self.root.parent / "recovery"
        target.mkdir()
        env = dict(self.env, ARCO_DATA_DIR=str(target))

        def restore(archive, *args, ok=False):
            return self.cli("-I", DATA, "restore", archive, "--confirm", "demo", *args, env=env, ok=ok)

        self.assertIn("--purge-epoch", restore(old))
        self.assertIn("purge epoch", restore(old, "--purge-epoch", epoch))
        self.assertIn("purge epoch", restore(fresh, "--purge-epoch", "none"))
        self.assertFalse((target / "live").exists())
        restore(fresh, "--purge-epoch", epoch, ok=True)
        self.assertIn(epoch, (target / ".arco-pilot-data").read_text())
        self.assertIn("conflicts", restore(old, "--purge-epoch", "none"))
        self.assertIn("purge epoch", restore(old))
        self.assertNotIn(SECRET, (target / "live" / self.log.name).read_text())
        self.assertNotEqual(epoch, json.loads(self.purge("--yes", sid="demo-10"))["purge_epoch"])
        self.assertIn("purge epoch", self.cli("-I", DATA, "restore", fresh, "--confirm", "demo", ok=False))

    def test_interrupted_purge_blocks_backup_restore_and_resumes(self):
        from despatch.live import purge

        old = self.cli("-I", DATA, "backup")
        original = purge.events

        def fail_write(path, sid, out=None):
            if out is not None:
                raise OSError("interrupted")
            return original(path, sid)

        with patch.dict(os.environ, self.env), patch.object(purge, "events", side_effect=fail_write):
            with self.assertRaisesRegex(OSError, "interrupted"):
                purge.execute(self.root.resolve(), SID, "demo", True)
        receipt = self.root / purge.PENDING
        pending = json.loads(receipt.read_bytes())
        self.assertIn(SECRET, self.log.read_text())
        self.assertIsNone(index.print_provision(SID, "3"))
        self.assertIn("interrupted purge", self.cli("-I", DATA, "backup", ok=False))
        self.assertIn("interrupted purge", self.cli("-I", DATA, "restore", old, "--confirm", "demo", ok=False))
        self.assertIn("interrupted purge", self.purge("--yes", sid="demo-10", ok=False))
        result = json.loads(self.purge("--yes"))
        self.assertTrue(result["resuming"])
        self.assertEqual(result["purge_epoch"], pending["epoch"])
        self.assertFalse(receipt.exists())
        self.assertNotIn(SECRET, self.log.read_text())
        self.assertIn("No remaining", self.purge("--yes", ok=False))

    def test_preview_reads_wal_without_touching_disk(self):
        with closing(sqlite3.connect(self.index)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO lease (session, owner) VALUES (?, ?)", (SID, SECRET))
            db.commit()
            self.assertTrue(Path(str(self.index) + "-wal").stat().st_size)
            before = self.fingerprint()
            self.assertEqual(json.loads(self.purge())["rows"]["statute/index.sqlite3"]["lease"], 1)
            self.assertEqual(before, self.fingerprint())

    def test_shared_video_and_unrelated_files_survive(self):
        self.save("demo-10", "survivor", "a.mp4")
        extra = self.root / f"video/upload_{SID}.notes"
        extra.write_text("unrelated")
        report = json.loads(self.purge("--yes"))
        self.assertEqual(report["retained"]["recordings"], ["a.mp4"])
        self.assertEqual((self.root / "video/a.mp4").read_text(), SECRET)
        self.assertTrue(extra.exists())

    def test_after_archive_removal(self):
        (sessions.IMPORTED / f"{SID}.json").unlink()
        orphan = self.root / f"video/import_{SID}.mp4"
        (self.root / "video/a.mp4").rename(orphan)
        self.assertTrue(json.loads(self.purge("--yes"))["verified"])
        self.assertFalse(orphan.exists())
        self.assertNotIn(SECRET, self.log.read_text())
        self.assertFalse(grounding.list_documents(SID, include_history=True))

    def test_unsafe_targets_locks_and_invalid_input_stop_before_changes(self):
        before = self.fingerprint()
        for name in (".arco-server.lock", ".arco-ops.lock"):
            with (self.root / name).open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertIn("Stop the server", self.purge("--yes", ok=False))
        for sid in ("../demo-1", next(iter(sessions.BUILT_IN))):
            self.assertIn("imported sitting", self.purge("--yes", sid=sid, ok=False))
        self.assertIn("ARCO_CLIENT", self.purge("--yes", "--confirm", "other", ok=False))
        link = self.root / "docs/demo-1/surprise"
        link.symlink_to(self.root / "video/other.mp4")
        self.assertIn("Unexpected file", self.purge("--yes", ok=False))
        link.unlink()
        registry = self.root / "statute/es_bills.json"
        registry.write_text(json.dumps({"bills": [{"sessions": [SID]}]}))
        self.assertIn("operator Bill", self.purge("--yes", ok=False))
        registry.unlink()
        self.assertEqual(self.fingerprint(), before)
        with self.log.open("ab") as log:
            log.write(b'{"session":')
        before = self.fingerprint()
        self.purge("--yes", ok=False)
        self.assertEqual(self.fingerprint(), before)
