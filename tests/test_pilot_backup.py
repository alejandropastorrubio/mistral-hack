"""Exercise the shipped pilot CLI on isolated disks, including live SQLite writers."""
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from despatch.factcheck import grounding
from despatch.factcheck.statute import index
from despatch.live import sessions
from despatch.live.storage import ArchiveIndex

CLI = Path(__file__).resolve().parents[1] / "deploy/pilot/arco_data.py"
ARCHIVE = "live/archive-10000.db"
STATUTE = "statute/index.sqlite3"
MANIFEST = "BACKUP-MANIFEST.json"


class PilotBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name).resolve() / "live disk"
        self.target = Path(tmp.name).resolve() / "restore disk"
        self.source.mkdir()
        self.target.mkdir()
        (self.source / ".arco-pilot-data").write_text("client=demo\n")

    def cli(self, *args, success=True):
        disk = self.target if args[0] == "restore" else self.source
        env = dict(os.environ, ARCO_DATA_DIR=str(disk), ARCO_CLIENT="demo", ARCO_REQUIRE_PERSISTENT_DISK="0",
                   DESPATCH_STATUTE_INDEX=str(disk / STATUTE))
        result = subprocess.run([sys.executable, "-I", CLI, *args], capture_output=True, text=True,
                                env=env, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def test_live_backup_and_restore_with_document_and_media(self):
        source = self.source
        cfg = sessions.SessionConfig("demo", "Debate", "House", "2026-01-01", "2026-01-01T00:00:00Z",
                                     "demo.mp4", None, "", (), "", imported=True)
        with patch.object(sessions, "IMPORTED", source / "sessions"):
            cfg.save()
        (source / "video").mkdir()
        (source / "video" / cfg.video).write_bytes(b"published media")
        (source / ".import-unfinished").mkdir()
        (source / ".import-unfinished/download.part").write_bytes(b"in progress")
        clause = "Clause 3 requires publication of the annual report."
        doc = grounding.add_document(cfg.id, label="Bill", text=clause, docs_dir=source / "docs",
                                     extra={"kind": "bill", "bill": {"title": "Reports"}})
        with closing(ArchiveIndex(source / ARCHIVE)) as archive:
            archive.set_media_meta(cfg.id, duration_s=12)
        with patch.object(index, "INDEX_PATH", source / STATUTE):
            index.store_print({"print_id": "reports", "bill_key": "bill", "doc_id": doc["id"],
                               "scope_session": cfg.id}, [{"ref": "3", "text": clause}])

        # Keep both WALs open, including committed changes that are absent from the main files.
        stop = threading.Event()
        ready = threading.Event()
        commits = 0
        errors = []

        def writer():
            nonlocal commits
            try:
                with closing(sqlite3.connect(source / ARCHIVE)) as a, closing(sqlite3.connect(source / STATUTE)) as b:
                    for db in (a, b):
                        db.execute("PRAGMA wal_autocheckpoint=0")
                        db.execute("CREATE TABLE activity (revision INTEGER)")
                    while not stop.is_set():
                        for db in (a, b):
                            with db:
                                db.execute("INSERT INTO activity VALUES (?)", (commits,))
                        commits += 1
                        ready.set()
                        stop.wait(0.002)
            except Exception as exc:
                errors.append(exc)
            finally:
                ready.set()

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            self.assertTrue(ready.wait(5))
            self.assertFalse(errors)
            before = commits
            backup = self.cli("backup")
            path = Path(backup.stdout.strip())
            self.assertGreater(commits, before)
            with tarfile.open(path) as tar:
                manifest = json.load(tar.extractfile(MANIFEST))
                self.assertEqual(manifest["databases"], [ARCHIVE, STATUTE])
                self.assertFalse(any(n.endswith(("-wal", "-shm", "-journal", ".part")) for n in tar.getnames()))
            verify = self.cli("verify", path)
            before = commits
            restore = self.cli("restore", path, "--confirm", "demo", "--purge-epoch", "none")
            self.assertGreater(commits, before)
        finally:
            stop.set()
            thread.join()
        self.assertFalse(errors)
        for result in (backup, verify, restore):
            self.assertIn("elapsed_ms=", result.stderr)
            for rel in (ARCHIVE, STATUTE):
                self.assertRegex(result.stderr, rf"{rel}: .*integrity ok")
        for rel in (ARCHIVE, STATUTE):
            with closing(sqlite3.connect(self.target / rel)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                self.assertGreater(db.execute("SELECT count(*) FROM activity").fetchone()[0], 0)
        with (patch.object(sessions, "IMPORTED", self.target / "sessions"),
              patch.object(sessions, "VIDEO_DIR", self.target / "video"),
              patch.object(index, "INDEX_PATH", self.target / STATUTE),
              closing(ArchiveIndex(self.target / ARCHIVE)) as archive):
            restored = sessions.load_imported()[cfg.id]
            self.assertEqual(restored.video_path.read_bytes(), b"published media")
            self.assertEqual(archive.get_media_meta(restored.id)["duration_s"], 12)
            printed, row = index.print_provision("reports", "3")
            self.assertEqual(printed["scope_session"], restored.id)
            _, text = grounding.read_document_text(restored.id, printed["doc_id"], docs_dir=self.target / "docs")
            self.assertEqual(row["text"], text)

    def bundle(self, files, databases):
        """Build an old-style or inconsistent archive with matching member hashes."""
        path = self.source / "fixture.tar.gz"
        manifest = {"format": "arco-pilot-backup/1", "client": "demo", "databases": databases,
                    "files": {k: {"bytes": len(v), "sha256": hashlib.sha256(v).hexdigest()} for k, v in files.items()}}
        with tarfile.open(path, "w:gz") as tar:
            for name, body in {**files, MANIFEST: json.dumps(manifest).encode()}.items():
                member = tarfile.TarInfo(name)
                member.size = len(body)
                tar.addfile(member, io.BytesIO(body))
        return path

    def test_optional_index_and_unrelated_files(self):
        for rel in ("statute/uploads/demo/.incoming-id.xml.part", "sessions/.demo.json.tmp",
                    "docs/demo/index.json.tmp", "docs/demo/abc.txt.tmp", "docs/demo/example.sqlite3"):
            path = self.source / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"ordinary file")
        path = Path(self.cli("backup").stdout.strip())
        with tarfile.open(path) as tar:
            self.assertEqual(tar.getnames(), ["docs/demo/example.sqlite3", MANIFEST])
        self.cli("verify", path)
        self.cli("restore", path, "--confirm", "demo", "--purge-epoch", "none")
        self.assertEqual((self.target / "docs/demo/example.sqlite3").read_bytes(), b"ordinary file")

    def test_bad_index_aborts_backup_without_rotation(self):
        previous = Path(self.cli("backup").stdout.strip())
        (self.source / STATUTE).parent.mkdir()
        (self.source / STATUTE).write_bytes(b"broken")
        with patch.dict(os.environ, {"ARCO_BACKUP_KEEP": "1"}):
            self.assertIn(STATUTE, self.cli("backup", success=False).stderr)
        self.assertEqual(set((self.source / "backups").iterdir()), {previous, Path(str(previous) + ".sha256")})
        self.cli("verify", previous)

    def test_matching_hashes_cannot_bypass_checks_or_replace_current_data(self):
        marker = self.target / ".arco-pilot-data"
        marker.write_text("client=demo\n")
        current = self.target / "current"
        current.write_text("leave intact")
        for rel in (ARCHIVE, STATUTE):
            for declared in ([], [rel]):
                path = self.bundle({rel: b"SQLite format 3\x00" + bytes(200)}, declared)
                self.assertIn(rel, self.cli("verify", path, success=False).stderr)
                restore = self.cli("restore", path, "--confirm", "demo", "--purge-epoch", "none", success=False)
                self.assertIn(rel, restore.stderr)
                self.assertEqual(current.read_text(), "leave intact")
                self.assertFalse((self.target / ".arco-restore-in-progress").exists())

    def test_legacy_index_replays_wal_only_in_scratch(self):
        with closing(sqlite3.connect(self.source / "old")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE clauses (text TEXT)")
            db.execute("INSERT INTO clauses VALUES ('original')")
            db.commit()
            files = {STATUTE + suffix: (self.source / ("old" + suffix)).read_bytes()
                     for suffix in ("", "-wal", "-shm")}
        path = self.bundle(files, [])
        self.assertIn("legacy", self.cli("verify", path).stderr)
        self.cli("restore", path, "--confirm", "demo", "--purge-epoch", "none")
        self.assertEqual(list((self.target / "statute").iterdir()), [self.target / STATUTE])
        with closing(sqlite3.connect(self.target / STATUTE)) as db:
            self.assertEqual(db.execute("SELECT text FROM clauses").fetchone()[0], "original")
        for declared in ([STATUTE], []):
            invalid = files if declared else {STATUTE + "-wal": files[STATUTE + "-wal"]}
            self.cli("verify", self.bundle(invalid, declared), success=False)
