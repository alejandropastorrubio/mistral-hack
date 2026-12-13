"""Offline, single-sitting purge for a marked pilot disk. Preview by default."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from .accounts import Accounts
from .sessions import BUILT_IN
from .storage import safe_session_slug

PENDING = ".arco-purge-in-progress"
MARKER = ".arco-pilot-data"
ARCHIVE = {table: "session_id=?" for table in ("session_meta", "session_summary", "search_docs", "search_items")}
STATUTE = {
    "provision": "print_id IN (SELECT print_id FROM print WHERE scope_session=?)",
    "print": "scope_session=?", "session_bill": "session=?", "lease": "session=?",
}


def checked(root: Path, rel: str) -> Path:
    path = root / rel
    if Path(rel).is_absolute() or any(p in {"", ".", ".."} for p in rel.split("/")):
        raise ValueError("Path outside the pilot disk")
    part = root
    for name in path.relative_to(root).parts:
        part = part / name
        if part.is_symlink():
            raise ValueError(f"Refusing symlink {part}")
    return path


def sync(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def replacement(path: Path):
    """Never leave a partial log or marker at the live path. The lock excludes other operators."""
    tmp = path.parent / ".arco-purge.tmp"
    if tmp.is_symlink():
        raise ValueError("Unexpected purge staging link")
    tmp.unlink(missing_ok=True)
    try:
        with tmp.open("xb") as out:
            yield out
            out.flush()
            os.fsync(out.fileno())
        tmp.replace(path)
        sync(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def events(path: Path, sid: str, out=None) -> int:
    count = 0
    with path.open("rb") as stream:
        for line in stream:
            if line.strip():
                event = json.loads(line)
                if not isinstance(event, dict) or not isinstance(event.get("session"), str):
                    raise ValueError(f"Malformed event in {path.name}")
                if event["session"] == sid:
                    count += 1
                    continue
            if out is not None:
                out.write(line)
    return count


def database(path: Path, sid: str, *, apply=False) -> dict[str, int]:
    """Inspect without creating WAL/SHM files on the pilot disk, even for an interrupted writer."""
    statute = path.name == "index.sqlite3"
    predicates = STATUTE if statute else ARCHIVE
    journals = [checked(path.parent, path.name + suffix) for suffix in ("-wal", "-journal")]
    checked(path.parent, path.name + "-shm")
    with ExitStack() as stack:
        if not apply and any(p.exists() for p in journals):
            scratch = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            for file in (path, *journals):
                if file.exists():
                    shutil.copyfile(file, scratch / file.name)
            uri = (scratch / path.name).as_uri() + "?mode=rw"
        else:
            uri = path.as_uri() + ("?mode=rw" if apply else "?mode=ro&immutable=1")
        db = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
        counts = {table: db.execute(f"SELECT count(*) FROM {table} WHERE {predicate}", (sid,)).fetchone()[0]
                  for table, predicate in predicates.items()}
        if apply:
            db.execute("PRAGMA secure_delete=ON")
            with db:
                if statute:
                    db.execute("UPDATE session_bill SET print_id=NULL WHERE print_id IN "
                               "(SELECT print_id FROM print WHERE scope_session=?)", (sid,))
                for table, predicate in predicates.items():
                    db.execute(f"DELETE FROM {table} WHERE {predicate}", (sid,))
                if not statute:
                    schema = db.execute("SELECT sql FROM sqlite_master WHERE name='search_docs'").fetchone()[0]
                    if "fts5" in schema.lower():
                        db.execute("INSERT INTO search_docs(search_docs) VALUES('rebuild')")
            db.execute("VACUUM")
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise ValueError(f"Database still in use: {path.name}")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError(f"Database integrity check failed: {path.name}")
        return counts


def owned_paths(root: Path, sid: str) -> tuple[list[str], list[str]]:
    """Keep shared recordings, including clips borrowed for voice identification."""
    slug = safe_session_slug(sid)
    faces = sid.replace("_", "")
    owners = {cfg.id: {cfg.video, *(v[0] for v in cfg.voice_refs.values())} for cfg in BUILT_IN.values()}
    video = ""
    session_dir = checked(root, "sessions")
    for path in session_dir.glob("*.json"):
        cfg = json.loads(checked(session_dir, path.name).read_bytes())
        if not isinstance(cfg, dict) or cfg.get("id") != path.stem:
            raise ValueError(f"Unclear session ownership: {path.name}")
        owners[path.stem] = {cfg.get("video") or "", *(v[0] for v in (cfg.get("voice_refs") or {}).values())}
        if path.stem == sid:
            video = cfg.get("video") or ""
    # A previously removed sitting can still have documents, events and media after failed cleanup.
    if video and (Path(video).name != video or video in {".", ".."}):
        raise ValueError("Unsafe recording name")
    videos = {video} if video else set()
    folder = checked(root, "video")
    if folder.exists():
        generated = {f"import_{sid}.mp4", f"url_{sid}.mp4"}
        generated.update(f"upload_{sid}.{ext}" for ext in ("mp4", "webm", "mp3", "wav", "m4a", "ogg", "opus"))
        candidates = {name for name in generated if checked(folder, name).exists()}
        if sid in owners and candidates - videos:
            raise ValueError("Ambiguous recording ownership. Review generated files first")
        videos.update(candidates)
    owners.pop(sid, None)
    shared = set().union(*owners.values()) - {""}
    paths = [f"docs/{slug}", f"statute/uploads/{slug}", f"thumbs/{slug}.jpg", f"thumbs/.{slug}.jpg.part",
             f".import-{sid}", f"sessions/overrides/{sid}.json", f"sessions/overrides/.{sid}.json.tmp",
             f"sessions/.{sid}.json.tmp"]
    if any(safe_session_slug(other) == slug for other in owners):
        raise ValueError("Ambiguous document directory")
    if checked(root, f"faces/{faces}").exists() and any(other.replace("_", "") == faces for other in owners):
        raise ValueError("Ambiguous face directory")
    paths.append(f"faces/{faces}")
    if any(checked(root, f"video/{name}").is_dir() for name in videos):
        raise ValueError("Expected a recording file")
    reserved = set(owners) | {Path(name).stem for name in shared}
    for stem in sorted(({sid} | {Path(name).stem for name in videos}) - reserved):
        paths.append(f"voices/{stem}")
    paths.extend(f"video/{name}" for name in sorted(videos - shared))
    # The config is last so a retry after interruption can still resolve arbitrary recording names.
    paths.append(f"sessions/{sid}.json")
    return [rel for rel in paths if checked(root, rel).exists()], sorted(videos & shared)


def inventory(root: Path, sid: str) -> dict:
    operator = checked(root, "statute/es_bills.json")
    if operator.exists():
        source = json.loads(operator.read_bytes())
        entries = source.get("bills") if isinstance(source, dict) else source
        if not isinstance(entries, list):
            raise ValueError("Invalid operator Bill registry")
        for entry in entries:
            scopes = entry.get("sessions") if isinstance(entry, dict) else None
            if isinstance(scopes, list) and sid in map(str, scopes):
                raise ValueError("Remove the sitting binding from the operator Bill registry first")
    paths, shared = owned_paths(root, sid)
    files = []
    for rel in paths:
        path = root / rel
        for item in [path, *path.rglob("*")] if path.is_dir() else [path]:
            if item.is_symlink() or not (item.is_dir() or item.is_file()):
                raise ValueError(f"Unexpected file in {rel}")
            if item.is_file():
                files.append(str(item.relative_to(root)))
    logs, rows = {}, {}
    for item in sorted(checked(root, "live").glob("*")):
        rel = f"live/{item.name}"
        if re.fullmatch(r"hub-\d+\.jsonl\.pending", item.name):
            raise ValueError("Resolve the pending hub write before purge")
        if re.fullmatch(r"(hub|pitch-snapshot)-\d+\.jsonl", item.name):
            logs[rel] = events(checked(root, rel), sid)
        elif re.fullmatch(r"archive-\d+\.db", item.name):
            rows[rel] = database(checked(root, rel), sid)
    statute = checked(root, "statute/index.sqlite3")
    if statute.exists():
        rows["statute/index.sqlite3"] = database(statute, sid)
    retained = {"recordings": shared, "backups": sorted(p.name for p in checked(root, "backups").glob("*.tar.gz")),
                "previous_restores": sorted(p.name for p in root.glob(".arco-pre-restore-*"))}
    return {"paths": paths, "files": sorted(files), "events": logs, "rows": rows, "retained": retained}


def present(plan: dict) -> bool:
    return bool(plan["paths"] or any(plan["events"].values()) or any(any(v.values()) for v in plan["rows"].values()))


def execute(root: Path, sid: str, client: str, apply: bool) -> dict:
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,159}", sid) or sid in BUILT_IN:
        raise ValueError("Expected an imported sitting ID")
    if client != os.environ.get("ARCO_CLIENT") or not re.fullmatch("[a-z0-9][a-z0-9-]{0,39}", client):
        raise ValueError("Confirm the current ARCO_CLIENT")
    if os.getenv("ARCO_REQUIRE_PERSISTENT_DISK", "1") != "0" and not root.is_mount():
        # Same-device Docker bind mounts are visible only in Linux mountinfo.
        mounts = Path("/proc/self/mountinfo")
        if not mounts.exists() or not any(line.split()[4] == str(root) for line in mounts.read_text().splitlines()):
            raise ValueError("Expected a mounted pilot disk")
    if root == Path("/") or not root.is_dir():
        raise ValueError("Invalid pilot disk")
    configured = os.getenv("DESPATCH_STATUTE_INDEX")
    if configured and Path(configured).resolve() != root / "statute/index.sqlite3":
        raise ValueError("Purge requires the pilot statute index path")
    marker = checked(root, MARKER)
    checked(root, ".arco-access.jsonl")
    with ExitStack() as locks:
        for name in (".arco-server.lock", ".arco-ops.lock"):
            handle = locks.enter_context(checked(root, name).open("rb"))
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        accounts = Accounts(root, client)
        if any(checked(root, name).exists() for name in (".arco-wiped", ".arco-restore-in-progress")):
            raise ValueError("Disk was wiped or restore is incomplete")
        pending = checked(root, PENDING)
        target = hashlib.sha256(f"{client}/{sid}".encode()).hexdigest()
        resume = pending.exists()
        if resume:
            saved = json.loads(pending.read_bytes())
            if saved["target"] != target:
                raise ValueError("Complete the interrupted purge first")
            epoch = saved["epoch"]
            if not re.fullmatch("[a-f0-9]{32}", epoch):
                raise ValueError("Invalid pending purge epoch")
        else:
            epoch = secrets.token_hex(16)
        plan = inventory(root, sid)
        report = {"client": client, "session": sid, "dry_run": not apply, "resuming": resume, **plan}
        if not apply:
            return report
        if not resume and not present(plan):
            raise ValueError("No remaining sitting data found")
        if not resume:
            with replacement(pending) as out:
                out.write(json.dumps({"target": target, "epoch": epoch}).encode())
        for rel, counts in plan["rows"].items():
            if resume or any(counts.values()):
                database(root / rel, sid, apply=True)
        for rel, count in plan["events"].items():
            if count:
                with replacement(root / rel) as out:
                    events(root / rel, sid, out)
        for rel in plan["paths"]:
            path = checked(root, rel)
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            sync(path.parent)
        if present(inventory(root, sid)):
            raise ValueError("Verification found residual sitting data")
        lines = [s for s in marker.read_text().splitlines() if not s.startswith("purge_epoch=")]
        with replacement(marker) as out:
            out.write(("\n".join([*lines, f"purge_epoch={epoch}"]) + "\n").encode())
        accounts.record("purge", "operator", target=target, purge_epoch=epoch)
        pending.unlink()
        sync(root)
        return {**report, "verified": True, "purge_epoch": epoch}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session")
    parser.add_argument("--confirm", required=True, metavar="CLIENT")
    parser.add_argument("--yes", action="store_true", help="irreversibly purge this sitting from active data")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        root = Path(os.getenv("ARCO_DATA_DIR", "/app/_local")).resolve()
        print(json.dumps(execute(root, args.session, args.confirm, args.yes), indent=2))
    except BlockingIOError:
        parser.error("Stop the server and wait for other disk operations")
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
