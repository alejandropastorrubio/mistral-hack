#!/usr/local/bin/python3 -I
"""Arco pilot data: backup, verify, restore and the offboarding wipe (Python 3.12 stdlib only).

  arco-data backup                                 archive the data dir; the server may keep running
  arco-data verify ARCHIVE                         read-only check; runs anywhere with Python 3.12
  arco-data restore ARCHIVE --confirm CLIENT [--purge-epoch RECEIPT|none]    server stopped
  arco-data wipe --confirm CLIENT [--yes] [--no-backup-check]
                                                   offboarding erase; a dry run unless --yes

Inside the image it is /usr/local/bin/arco-data and drops root to the "arco" user by itself.
Elsewhere: python3 deploy/pilot/arco_data.py verify ARCHIVE

Locking (flock on two files in the data dir, so it works across containers sharing the disk):
  .arco-server.lock  held by the server for its whole life (entrypoint) and by restore/wipe.
  .arco-ops.lock     held by backup, restore and wipe, so they never overlap each other.
Neither file is ever deleted, moved or replaced (restore and wipe leave them), so every process
locks the same inode. A backup only needs the ops lock: it runs next to a live server.

Archive: arco-<client>-<UTC>[-N].tar.gz plus .sha256, in <data>/backups. Members are plain files
only, BACKUP-MANIFEST.json last (client, SHA-256 and size of every file).
  - The pilot archive and statute databases use SQLite's online backup API and integrity_check.
    Each snapshot is self-contained. Only the known pilot database paths are opened as SQLite.
  - The hub log (live/hub-<port>.jsonl) is cut at its last complete line: the server refuses to
    start on a torn one.
  - Mutable JSON (sessions/*.json, docs/*/index.json) is read until it parses (it may be mid-write).
  - Every other file is streamed into the archive and hashed in the same pass, so the manifest
    always matches what was archived. Upload/download temp files (*.part) are left out.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import pwd
import re
import shutil
import signal
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
import urllib.parse
from contextlib import closing

APP_USER = "arco"
SERVER_LOCK, OPS_LOCK = ".arco-server.lock", ".arco-ops.lock"
MARKER, WIPED, RESTORING = ".arco-pilot-data", ".arco-wiped", ".arco-restore-in-progress"
PURGING = ".arco-purge-in-progress"
MANIFEST, FORMAT = "BACKUP-MANIFEST.json", "arco-pilot-backup/1"
SLUG = re.compile(r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$")
STATUTE = "statute/index.sqlite3"
DB_PATH = rf"(?:live/archive-\d+\.db|{re.escape(STATUTE)})"
DB = re.compile(rf"^{DB_PATH}\Z")
DB_SIDECAR = re.compile(rf"^({DB_PATH})-(wal|shm|journal)\Z")
HUB_LOG = re.compile(r"^live/hub-\d+\.jsonl$")
META_JSON = re.compile(r"^(sessions/(?:overrides/)?[^/]+\.json|docs/[^/]+/index\.json)$")
TEMP_FILE = re.compile(
    r"^(video/\.upload-[^/]+\.part|thumbs/\.[^/]+\.part|docs/[^/]+/(?:index\.json|[^/]+\.txt)\.tmp"
    r"|statute/uploads/[^/]+/\.incoming-[^/]+\.part|sessions/(?:overrides/)?\.[^/]+\.json\.tmp)$"
)
MAX_BACKUP_AGE_H = 24


def die(msg: str) -> None:
    raise SystemExit(f"arco-data: {msg}")


def say(msg: str) -> None:
    print(f"arco-data: {msg}", file=sys.stderr, flush=True)


def is_ops_entry(top: str) -> bool:
    """Top-level names in the data dir that are never client content: locks, markers, scratch."""
    return top.startswith(".arco") or top in ("backups", "lost+found")


def utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# -- environment ------------------------------------------------------------------------------

def data_dir() -> str:
    raw = os.environ.get("ARCO_DATA_DIR", "/app/_local")
    real = os.path.realpath(raw)
    if not os.path.isabs(raw) or real.count("/") < 2:
        die(f"ARCO_DATA_DIR={raw!r} resolves to {real!r}; refusing such a short path")
    if not os.path.isdir(real):
        die(f"{real} is not a directory")
    if os.environ.get("ARCO_REQUIRE_PERSISTENT_DISK", "1") == "1" and not os.path.ismount(real):
        # Match entrypoint.sh for Docker bind mounts on the same device.
        mounts = "/proc/self/mountinfo"
        if os.path.exists(mounts):
            with open(mounts, encoding="utf-8") as fh:
                if any(line.split()[4] == real for line in fh):
                    return real
        die(f"{real} is not a mounted disk/volume; refusing (ARCO_REQUIRE_PERSISTENT_DISK=0 for tests)")
    return real


def disk_client(data: str) -> str | None:
    try:
        with open(os.path.join(data, MARKER), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        return None
    client = next((line[7:] for line in lines if line.startswith("client=")), "")
    if not SLUG.match(client):
        die(f"{MARKER} in {data} names no valid client ({client!r}); fix it by hand")
    return client


def purge_epoch(data: str) -> str | None:
    """The latest completed purge is a restore boundary, independent of backup retention."""
    if os.path.lexists(os.path.join(data, PURGING)):
        die("interrupted purge: finish it before backup or restore")
    try:
        with open(os.path.join(data, MARKER), encoding="utf-8") as fh:
            epochs = [line.strip().split("=", 1)[1] for line in fh if line.startswith("purge_epoch=")]
    except FileNotFoundError:
        return None
    if not epochs:
        return None
    if len(epochs) != 1 or not re.fullmatch("[a-f0-9]{32}", epochs[0]):
        die("invalid purge epoch on disk")
    return epochs[0]


def check_env_client(client: str) -> None:
    env = os.environ.get("ARCO_CLIENT", "")
    if env != client:
        die(f"ARCO_CLIENT={env!r} but this operation is for client {client!r}")


def slug(value: str) -> str:
    if not SLUG.match(value or ""):
        die(f"--confirm needs the client slug (lowercase letters, digits, hyphens), got {value!r}")
    return value


def backup_keep() -> int:
    raw = os.environ.get("ARCO_BACKUP_KEEP", "7").strip()
    if not raw.isdigit() or int(raw) < 1:
        die(f"ARCO_BACKUP_KEEP must be a whole number >= 1, got {raw!r}")
    return int(raw)


def lock(data: str, name: str, busy: str) -> int:
    """Take an exclusive flock on a lock file in the data dir, or stop with `busy`."""
    path = os.path.join(data, name)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        die(busy)
    return fd   # released when the process exits


SERVER_BUSY = ("the Arco server is running on this disk (or a restore/wipe is). Stop it first: "
               "VPS 'docker compose stop arco'; Render: maintenance mode (docs/pilot-deployment.md)")
OPS_BUSY = "another backup, restore or wipe is running on this disk; wait for it and retry"


def drop_root() -> None:
    if os.geteuid() != 0:
        return
    try:
        pw = pwd.getpwnam(APP_USER)
    except KeyError:
        return          # not the pilot image (e.g. verify on an ops machine)
    os.initgroups(APP_USER, pw.pw_gid)
    os.setgid(pw.pw_gid)
    os.setuid(pw.pw_uid)
    os.environ["HOME"] = pw.pw_dir


def fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


# -- streams ----------------------------------------------------------------------------------

class HashingReader:
    def __init__(self, fh):
        self.fh, self.h, self.n = fh, hashlib.sha256(), 0

    def read(self, size: int = -1) -> bytes:
        chunk = self.fh.read(size)
        self.h.update(chunk)
        self.n += len(chunk)
        return chunk


class HashingWriter:
    def __init__(self, fh):
        self.fh, self.h = fh, hashlib.sha256()

    def write(self, data) -> int:
        self.h.update(data)
        return self.fh.write(data)

    def flush(self) -> None:
        self.fh.flush()


def tar_info(rel: str, size: int, mtime: float) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(rel)
    ti.size, ti.mtime, ti.mode, ti.type = size, int(mtime), 0o600, tarfile.REGTYPE
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


# -- backup -----------------------------------------------------------------------------------

def archive_re(client: str) -> re.Pattern:
    return re.compile(rf"^arco-{re.escape(client)}-(\d{{8}}T\d{{6}}Z)(?:-(\d+))?\.tar\.gz$")


def complete_archives(backups: str, client: str) -> list[str]:
    """Archives of this client that finished (their .sha256 exists), oldest first."""
    pat, found = archive_re(client), []
    for name in os.listdir(backups):
        m = pat.match(name)
        if m and os.path.isfile(os.path.join(backups, name + ".sha256")):
            found.append(((m.group(1), int(m.group(2) or 0)), name))
    return [name for _, name in sorted(found)]


def collect(data: str) -> list[str]:
    files = []
    for root, dirs, names in os.walk(data):
        rel_root = os.path.relpath(root, data)
        if rel_root == ".":
            dirs[:] = [d for d in dirs if not is_ops_entry(d) and not d.startswith(".import-")]
            names = [n for n in names if not is_ops_entry(n)]
        for n in names:
            rel = n if rel_root == "." else f"{rel_root}/{n}"
            if TEMP_FILE.match(rel) or DB_SIDECAR.match(rel) or rel == MANIFEST:
                continue
            try:
                st = os.lstat(os.path.join(root, n))
            except FileNotFoundError:
                if DB.match(rel):
                    die(f"{rel} disappeared during backup")
                continue
            if not stat.S_ISREG(st.st_mode):
                if DB.match(rel):
                    die(f"{rel} is not a regular database file")
                say(f"skipped {rel}: not a regular file")
            else:
                files.append(rel)
        for d in [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            say(f"skipped {os.path.relpath(os.path.join(root, d), data)}: symlink")
    return sorted(files)


def is_sqlite(path: str) -> bool:
    with open(path, "rb") as fh:
        return fh.read(16) == b"SQLite format 3\x00"


def check_database(db: sqlite3.Connection, rel: str) -> None:
    ok = db.execute("PRAGMA integrity_check").fetchone()[0]
    if ok != "ok":
        die(f"{rel}: integrity_check failed: {ok}")
    if not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        die(f"{rel}: missing SQLite schema")


def online_backup(src_path: str, dst_path: str, rel: str) -> None:
    started = time.monotonic()
    uri = f"file:{urllib.parse.quote(src_path)}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as src, closing(sqlite3.connect(dst_path)) as dst:
            # Pin a WAL snapshot so concurrent commits cannot repeatedly restart a large copy.
            if src.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                src.execute("BEGIN")
                src.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            src.backup(dst, pages=1024, sleep=0.05)
            src.rollback()
            if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                die(f"{rel}: cannot create a standalone snapshot")
            check_database(dst, rel)
    except sqlite3.Error as exc:
        die(f"{rel}: SQLite backup failed ({exc})")
    say(f"{rel}: online backup, integrity ok, elapsed_ms={(time.monotonic() - started) * 1000:.1f}")


def cut_hub_log(src_path: str, dst_path: str, rel: str) -> None:
    with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
        remaining = os.fstat(src.fileno()).st_size
        line_number = 0
        while remaining:
            line = src.readline(remaining)
            if not line.endswith(b"\n"):
                break
            remaining -= len(line)
            line_number += 1
            if line.strip():
                try:
                    json.loads(line)
                except ValueError:
                    die(f"{rel} line {line_number} is not valid JSON; backup aborted")
            dst.write(line)
        say(f"{rel}: {dst.tell()} bytes up to the last complete line")


def read_json_file(path: str, rel: str) -> bytes:
    for _ in range(10):
        with open(path, "rb") as fh:
            body = fh.read()
        try:
            json.loads(body)
            return body
        except ValueError:
            time.sleep(0.2)     # probably mid-write
    die(f"{rel} contains invalid JSON; backup aborted")


def unique_name(backups: str, client: str) -> str:
    base = f"arco-{client}-{utc_stamp()}"
    name, n = base, 0
    while any(os.path.lexists(os.path.join(backups, name + ext))
              for ext in (".tar.gz", ".tar.gz.sha256", ".tar.gz.partial", ".tar.gz.sha256.partial")):
        n += 1
        name = f"{base}-{n}"
    return name


def clean_backup_scratch(backups: str) -> None:
    """Leftovers of a killed backup (only ever called under the ops lock)."""
    for name in os.listdir(backups):
        if name.startswith(".stage.") or name.endswith(".partial"):
            remove(os.path.join(backups, name))
            say(f"removed leftover {name} from an interrupted backup")


def cmd_backup(_args) -> None:
    keep = backup_keep()
    data = data_dir()
    lock(data, OPS_LOCK, OPS_BUSY)
    client = disk_client(data)
    if not client:
        die(f"no {MARKER} in {data}: not an Arco pilot data dir (or already wiped)")
    check_env_client(client)
    epoch = purge_epoch(data)
    backups = os.path.join(data, "backups")
    os.makedirs(backups, mode=0o700, exist_ok=True)
    if os.path.islink(backups) or not os.path.isdir(backups):
        die(f"{backups} must be a plain directory")
    os.chmod(backups, 0o700)
    clean_backup_scratch(backups)

    name = unique_name(backups, client)
    final = os.path.join(backups, name + ".tar.gz")
    partial, sha_partial = final + ".partial", final + ".sha256.partial"
    stage = tempfile.mkdtemp(prefix=".stage.", dir=backups)
    ok = False
    try:
        info = {"format": FORMAT, "client": client,
                "created_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "databases": [], "hub_logs": [], "metadata_json": [], "warnings": [], "files": {}}
        if epoch:
            info["purge_epoch"] = epoch
        with open(partial, "xb") as raw:
            out = HashingWriter(raw)
            with tarfile.open(fileobj=out, mode="w:gz", compresslevel=1, format=tarfile.PAX_FORMAT) as tar:
                for i, rel in enumerate(collect(data)):
                    path = os.path.join(data, rel)
                    try:
                        if META_JSON.match(rel):
                            body = read_json_file(path, rel)
                            info["metadata_json"].append(rel)
                            src, mtime = io.BytesIO(body), os.stat(path).st_mtime
                            size = len(body)
                        else:
                            if DB.match(rel):
                                if not is_sqlite(path):
                                    die(f"{rel} has an invalid SQLite header; backup aborted")
                                staged = os.path.join(stage, f"{i}.db")
                                online_backup(path, staged, rel)
                                info["databases"].append(rel)
                                path = staged
                            elif HUB_LOG.match(rel):
                                staged = os.path.join(stage, f"{i}.jsonl")
                                cut_hub_log(path, staged, rel)
                                info["hub_logs"].append(rel)
                                path = staged
                            src = open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW))
                            st = os.fstat(src.fileno())
                            size, mtime = st.st_size, st.st_mtime
                    except FileNotFoundError:
                        if DB.match(rel):
                            die(f"{rel} disappeared during backup")
                        say(f"skipped {rel}: deleted while the backup ran")
                        continue
                    with src:
                        reader = HashingReader(src)
                        try:
                            tar.addfile(tar_info(rel, size, mtime), reader)
                        except OSError as exc:
                            die(f"{rel} shrank while being archived ({exc}); a job is rewriting it. "
                                "Run the backup again when no import or analysis is running.")
                    info["files"][rel] = {"sha256": reader.h.hexdigest(), "bytes": size}
                body = json.dumps(info, indent=1, sort_keys=True).encode()
                tar.addfile(tar_info(MANIFEST, len(body), time.time()), io.BytesIO(body))
            raw.flush()
            os.fsync(raw.fileno())
        with open(sha_partial, "x", encoding="utf-8") as fh:
            fh.write(f"{out.h.hexdigest()}  {os.path.basename(final)}\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.rename(partial, final)       # an archive counts as complete once its .sha256 exists
        os.rename(sha_partial, final + ".sha256")
        fsync_dir(backups)
        ok = True
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        if not ok:     # the name was unique, so nothing here belongs to another backup
            for leftover in (partial, sha_partial, final):
                if os.path.lexists(leftover):
                    os.unlink(leftover)
    say(f"{len(info['files'])} files, {len(info['warnings'])} warnings, "
        f"{os.path.getsize(final) / 1e6:.1f} MB")

    for old in complete_archives(backups, client)[:-keep]:
        for path in (os.path.join(backups, old), os.path.join(backups, old + ".sha256")):
            try:
                os.unlink(path)
            except OSError as exc:
                say(f"WARNING could not rotate out {path}: {exc}")
        say(f"rotated out {old} (ARCO_BACKUP_KEEP={keep})")
    print(final)


# -- verify / restore -------------------------------------------------------------------------

def check_member_name(name: str) -> None:
    parts = name.split("/")
    if (not name or len(name) > 4096 or name.startswith("/") or "\\" in name or "\x00" in name
            or any(p in ("", ".", "..") for p in parts)):
        die(f"refusing archive: unsafe member path {name!r}")
    if name != MANIFEST and is_ops_entry(parts[0]):
        die(f"refusing archive: member {name!r} would land on a lock, marker, scratch or backups path")


def create_under(root: str, name: str):
    """Create root/name for writing without following any symlink or reusing a file."""
    parts, d = name.split("/"), root
    for p in parts[:-1]:
        d = os.path.join(d, p)
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            if os.path.islink(d) or not os.path.isdir(d):
                die(f"refusing archive: {name!r} conflicts with another member")
    fd = os.open(os.path.join(d, parts[-1]), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "wb")


def verify_databases(root: str, files: dict, declared: list[str]) -> None:
    """Only open known paths after validating all hashes. Older manifests omitted the statute index."""
    databases = {name for name in files if DB.match(name)}
    if not isinstance(declared, list) or any(not isinstance(d, str) or d not in databases for d in declared):
        die("refusing archive: invalid database list")
    legacy = STATUTE in databases and STATUTE not in declared
    for name in files:
        sidecar = DB_SIDECAR.match(name)
        if sidecar and not (legacy and sidecar[1] == STATUTE):
            die(f"refusing archive: unexpected SQLite sidecar {name}")
    for rel in sorted(databases):
        path = os.path.join(root, rel)
        if not is_sqlite(path):
            die(f"{rel}: invalid SQLite header")
        uri = f"file:{urllib.parse.quote(path)}?mode=ro&immutable=1"
        recover = legacy and rel == STATUTE
        if recover:
            # Old archives copied a live WAL separately. Let SQLite rebuild its shared memory
            # and checkpoint the extracted copy only, before anything reaches the target disk.
            say(f"WARNING {rel}: legacy copy, check expected clauses and document versions after restore")
            if rel + "-shm" in files:
                os.unlink(path + "-shm")
            uri = f"file:{urllib.parse.quote(path)}?mode=rw"
        try:
            with closing(sqlite3.connect(uri, uri=True)) as db:
                if recover and db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    die(f"{rel}: cannot consolidate legacy database")
                check_database(db, rel)
        except sqlite3.Error as exc:
            die(f"{rel}: SQLite verification failed ({exc})")
        if recover and any(os.path.exists(path + suffix) for suffix in ("-wal", "-shm", "-journal")):
            die(f"{rel}: unresolved legacy SQLite sidecars")
        say(f"{rel}: integrity ok")


def read_archive(fh, sha_expected: str | None, root: str, extract_all: bool) -> dict:
    """Stream the archive once: refuse anything but plain files at safe paths, hash every member,
    write members under root (restore: all; verify: only those checked below), then compare with
    the manifest and check the database, hub logs and metadata JSON."""
    outer = HashingReader(fh)
    seen: dict[str, dict] = {}
    parents: set[str] = set()
    manifest = None
    with tarfile.open(fileobj=outer, mode="r|gz") as tar:
        for m in tar:
            check_member_name(m.name)
            if not m.isreg():
                die(f"refusing archive: {m.name!r} is not a regular file (links and devices are never archived)")
            if m.name in seen or (m.name == MANIFEST and manifest is not None):
                die(f"refusing archive: {m.name!r} appears twice")
            prefixes = ["/".join(m.name.split("/")[:i]) for i in range(1, m.name.count("/") + 1)]
            if m.name in parents or any(p in seen for p in prefixes):
                die(f"refusing archive: {m.name!r} is both a file and a directory")
            parents.update(prefixes)
            src = tar.extractfile(m)
            if m.name == MANIFEST:
                if m.size > 256 << 20:
                    die("refusing archive: manifest too large")
                manifest = json.loads(src.read())
                continue
            reader = HashingReader(src)
            if (extract_all or DB.match(m.name) or DB_SIDECAR.match(m.name)
                    or HUB_LOG.match(m.name) or META_JSON.match(m.name)):
                with create_under(root, m.name) as out:
                    shutil.copyfileobj(reader, out, 1 << 20)
            else:
                while reader.read(1 << 20):
                    pass
            seen[m.name] = {"sha256": reader.h.hexdigest(), "bytes": reader.n}
    while outer.read(1 << 20):
        pass
    if sha_expected:
        if outer.h.hexdigest() != sha_expected:
            die("archive SHA-256 does not match its .sha256 file")
        say("outer sha256 ok")
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        die("refusing archive: no Arco pilot BACKUP-MANIFEST.json")
    if not SLUG.match(str(manifest.get("client", ""))):
        die("refusing archive: manifest names no valid client")
    if "purge_epoch" in manifest:
        epoch = manifest["purge_epoch"]
        if not isinstance(epoch, str) or not re.fullmatch("[a-f0-9]{32}", epoch):
            die("invalid purge epoch in archive")
        say(f"purge_epoch={epoch}")
    files = manifest.get("files") or {}
    missing, extra = sorted(set(files) - set(seen)), sorted(set(seen) - set(files))
    bad = [rel for rel in set(files) & set(seen) if files[rel] != seen[rel]]
    if missing or extra or bad:
        die(f"archive does not match its manifest: missing={missing[:5]} extra={extra[:5]} changed={bad[:5]}")
    say(f"{len(seen)} files match the manifest")

    verify_databases(root, files, manifest.get("databases", []))
    for rel in [r for r in files if HUB_LOG.match(r)]:
        with open(os.path.join(root, rel), "rb") as log:
            try:
                events = sum(1 for line in log if line.strip() and json.loads(line) is not None)
            except ValueError:
                die(f"{rel}: a line is not JSON; the server would refuse to start on it")
        say(f"{rel}: {events} hub events parse")
    for rel in [r for r in files if META_JSON.match(r)]:
        try:
            with open(os.path.join(root, rel), "rb") as meta:
                json.load(meta)
        except ValueError:
            say(f"WARNING {rel}: not valid JSON (archived as it was on disk)")
    say(f"client={manifest['client']} created={manifest.get('created_utc')} files={len(files)}")
    return manifest


def expected_sha(archive: str, sha_fh) -> str | None:
    if sha_fh is None:
        say(f"no {os.path.basename(archive)}.sha256 beside the archive; outer checksum skipped "
            "(every file is still checked against the manifest)")
        return None
    with sha_fh:
        text = sha_fh.read().split()
    if not text or not re.fullmatch(r"[0-9a-f]{64}", text[0]):
        die("the .sha256 file is malformed")
    return text[0]


def open_archive(path: str):
    try:
        fh = open(path, "rb")
    except OSError as exc:
        die(f"cannot read {path}: {exc}")
    try:
        sha = open(path + ".sha256", encoding="utf-8")
    except FileNotFoundError:
        sha = None
    return fh, sha


def cmd_verify(args, fh, sha_fh) -> None:
    with tempfile.TemporaryDirectory(prefix="arco-verify.") as tmp, fh:
        read_archive(fh, expected_sha(args.archive, sha_fh), tmp, extract_all=False)
    say(f"verify ok: {args.archive}")


def content_entries(data: str) -> list[str]:
    return sorted(n for n in os.listdir(data) if not is_ops_entry(n))


def cmd_restore(args, fh, sha_fh) -> None:
    named = slug(args.confirm)
    check_env_client(named)
    data = data_dir()
    lock(data, SERVER_LOCK, SERVER_BUSY)
    lock(data, OPS_LOCK, OPS_BUSY)
    if os.path.lexists(os.path.join(data, WIPED)):
        die(f"{data} was wiped at offboarding ({WIPED}); use a new disk")
    disk = disk_client(data)
    epoch = purge_epoch(data)
    if epoch and args.purge_epoch is not None and epoch != args.purge_epoch:
        die("requested purge epoch conflicts with the disk")
    if not epoch:
        if args.purge_epoch == "none":
            epoch = None
        elif re.fullmatch("[a-f0-9]{32}", args.purge_epoch or ""):
            epoch = args.purge_epoch
        else:
            die("supply the latest --purge-epoch receipt, or 'none' if the client has never purged data")
    if disk is None and content_entries(data):
        die(f"{data} has files but no {MARKER}; refusing to restore over data of unknown owner")
    if disk is not None and disk != named:
        die(f"this disk belongs to client {disk!r}, not {named!r}")
    for name in os.listdir(data):      # leftovers of a killed restore
        if name.startswith(".arco-restore."):
            remove(os.path.join(data, name))
            say(f"removed leftover {name} from an interrupted restore")

    scratch = tempfile.mkdtemp(prefix=".arco-restore.", dir=data)
    try:
        with fh:
            manifest = read_archive(fh, expected_sha(args.archive, sha_fh), scratch, extract_all=True)
        if manifest["client"] != named:
            die(f"archive belongs to client {manifest['client']!r}, not {named!r}")
        incoming = manifest.get("purge_epoch")
        if incoming != epoch:
            die("archive does not match the latest purge epoch. Restore a verified post-purge backup")
        stamp, n = utc_stamp(), 0
        aside = os.path.join(data, f".arco-pre-restore-{stamp}")
        while os.path.lexists(aside):
            n += 1
            aside = os.path.join(data, f".arco-pre-restore-{stamp}-{n}")
        with open(os.path.join(data, RESTORING), "w", encoding="utf-8") as fh_flag:
            fh_flag.write(f"archive={os.path.basename(args.archive)}\nprevious={os.path.basename(aside)}\n")
        os.mkdir(aside, 0o700)
        try:
            for name in content_entries(data):
                os.rename(os.path.join(data, name), os.path.join(aside, name))
            for name in os.listdir(scratch):
                os.rename(os.path.join(scratch, name), os.path.join(data, name))
        except OSError as exc:
            die(f"restore stopped half-way ({exc}). The server will not start while {RESTORING} "
                f"exists. Previous data is in {aside}: run the restore again, or move it back by hand.")
        if disk is None or (incoming and not purge_epoch(data)):
            with open(os.path.join(data, MARKER), "w" if disk is None else "a", encoding="utf-8") as mk:
                if disk is None:
                    mk.write(f"client={named}\ncreated={dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}\n"
                             f"restored_from={os.path.basename(args.archive)}\n")
                if incoming:
                    mk.write(f"\npurge_epoch={incoming}\n")
                mk.flush()
                os.fsync(mk.fileno())
        fsync_dir(data)
        os.unlink(os.path.join(data, RESTORING))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    say(f"restored {os.path.basename(args.archive)} into {data}. Previous contents: {aside} "
        "(delete it once the app checks out; a wipe deletes it too)")


# -- wipe -------------------------------------------------------------------------------------

def cmd_wipe(args) -> None:
    named = slug(args.confirm)
    check_env_client(named)
    data = data_dir()
    lock(data, SERVER_LOCK, SERVER_BUSY)
    lock(data, OPS_LOCK, OPS_BUSY)
    disk = disk_client(data)
    if disk is None:
        die(f"no {MARKER} in {data}" + (" (already wiped)" if os.path.exists(os.path.join(data, WIPED)) else ""))
    if disk != named:
        die(f"--confirm {named!r} does not match this disk's client {disk!r}")
    backups = os.path.join(data, "backups")
    if not args.no_backup_check:
        latest = complete_archives(backups, named)[-1:] if os.path.isdir(backups) else []
        if not latest:
            die("no complete backup on this disk. Run 'arco-data backup' and copy it off first, or pass "
                "--no-backup-check if the contract says no copy is kept")
        age_h = (time.time() - os.path.getmtime(os.path.join(backups, latest[0]))) / 3600
        if age_h > MAX_BACKUP_AGE_H:
            die(f"newest backup {latest[0]} is {age_h:.0f} h old; take a fresh one (or --no-backup-check)")
        say(f"final backup: {latest[0]} (make sure a copy is OFF this disk: the wipe deletes it too)")

    keep = {SERVER_LOCK, OPS_LOCK, MARKER, WIPED, "lost+found"}
    targets = [n for n in sorted(os.listdir(data)) if n not in keep]
    files = size = 0
    for n in targets:
        p = os.path.join(data, n)
        paths = ([os.path.join(r, f) for r, _, fs in os.walk(p) for f in fs]
                 if os.path.isdir(p) and not os.path.islink(p) else [p])
        files += len(paths)
        size += sum(os.lstat(x).st_size for x in paths)
    if not args.yes:
        say(f"DRY RUN: would delete {files} files ({size / 1e6:.1f} MB) under {data} for client "
            f"{named!r}, on-disk backups included. Re-run with --yes to delete.")
        return
    with open(os.path.join(data, WIPED), "w", encoding="utf-8") as fh:
        fh.write(f"wiped_client={named}\nwiped_at={dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}\n"
                 f"files_removed={files}\n")
    fsync_dir(data)
    for n in targets:
        remove(os.path.join(data, n))
    os.unlink(os.path.join(data, MARKER))
    fsync_dir(data)
    say(f"wiped {files} files ({size / 1e6:.1f} MB) under {data}; only {WIPED} and the lock files remain")


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))     # run cleanup on docker stop / kill
    os.umask(0o077)
    p = argparse.ArgumentParser(prog="arco-data", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("backup", help="archive the data dir into <data>/backups (server may run)")
    v = sub.add_parser("verify", help="check an archive (read-only)")
    v.add_argument("archive")
    r = sub.add_parser("restore", help="replace the data dir with an archive (server stopped)")
    r.add_argument("archive")
    r.add_argument("--confirm", required=True, metavar="CLIENT")
    r.add_argument("--purge-epoch", help="latest receipt, or none if never purged. Required on disks without a receipt")
    w = sub.add_parser("wipe", help="offboarding erase (server stopped); dry run unless --yes")
    w.add_argument("--confirm", required=True, metavar="CLIENT")
    w.add_argument("--yes", action="store_true")
    w.add_argument("--no-backup-check", action="store_true")
    args = p.parse_args()
    started = time.monotonic()

    if args.cmd in ("verify", "restore"):
        fh, sha_fh = open_archive(args.archive)   # opened before dropping root (e.g. an scp'd file)
        drop_root()
        (cmd_verify if args.cmd == "verify" else cmd_restore)(args, fh, sha_fh)
    else:
        drop_root()
        {"backup": cmd_backup, "wipe": cmd_wipe}[args.cmd](args)
    if args.cmd != "wipe":
        say(f"{args.cmd} elapsed_ms={(time.monotonic() - started) * 1000:.1f}")


if __name__ == "__main__":
    main()
