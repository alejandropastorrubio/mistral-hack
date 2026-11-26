"""One-shot import of the existing logs (JSONL and/or SQLite) into the Postgres event log (A4).

    uv run --no-sync python -m despatch.hub.migrate _local/live/hub-8080.sqlite3
    uv run --no-sync python -m despatch.hub.migrate --to postgresql://… old.jsonl hub-8097.sqlite3
    uv run --no-sync python -m despatch.hub.migrate --dry-run _local/live/hub-8080.sqlite3

`--to` defaults to DESPATCH_DATABASE_URL. Sources are read in the order given, each in its own seq
order, and never modified. Every imported event gets the key `import:<file name>:<seq or line>`, so
running the command again (after an interruption, or by mistake) stores nothing twice. At the end
each sitting gets a snapshot. Sittings with the same id in two sources would be interleaved into one
history: import one server's log per database unless that is what you want.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from .store import Hub


def read_source(path: Path) -> list[tuple[str, dict]]:
    """(key, event) in the source's own order."""
    if path.suffix == ".jsonl":
        out = []
        for n, line in enumerate(path.read_text().splitlines(), start=1):
            if line.strip():
                out.append((f"import:{path.name}:{n}", json.loads(line)))
        return out
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)      # read-only: the source is never touched
    try:
        return [(f"import:{path.name}:{seq}", json.loads(body))
                for seq, body in db.execute("SELECT seq, body FROM events ORDER BY seq")]
    finally:
        db.close()


def migrate(sources: list[Path], url: str | None, dry_run: bool = False, log=print) -> dict:
    report = {"sources": {}, "stored": 0}
    hub = None if dry_run else Hub(database_url=url)
    try:
        for path in sources:
            rows = read_source(path)
            sessions = Counter(e.get("session") for _, e in rows)
            started = time.perf_counter()
            stored = 0 if dry_run else hub.import_events([e for _, e in rows], [k for k, _ in rows])
            report["sources"][str(path)] = {"events": len(rows), "stored": stored, "sessions": dict(sessions),
                                            "seconds": round(time.perf_counter() - started, 2)}
            report["stored"] += stored
            log(f"{path}: {len(rows)} events in {len(sessions)} sittings, {stored} stored "
                f"({len(rows) - stored} already there) in {report['sources'][str(path)]['seconds']} s")
        if hub:
            for session in list(hub.sessions):
                hub.snapshot(session)
            report["seq"] = hub.seq
    finally:
        if hub:
            hub.close()
    return report


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    p = argparse.ArgumentParser(prog="python -m despatch.hub.migrate", description=__doc__.splitlines()[0])
    p.add_argument("sources", nargs="+", type=Path, help=".jsonl or SQLite hub logs, imported in this order")
    p.add_argument("--to", default=os.getenv("DESPATCH_DATABASE_URL"), help="Postgres URL (default: DESPATCH_DATABASE_URL)")
    p.add_argument("--dry-run", action="store_true", help="read and count only")
    args = p.parse_args(argv)
    missing = [s for s in args.sources if not s.exists()]
    if missing:
        p.error(f"not found: {', '.join(map(str, missing))}")
    if not args.to and not args.dry_run:
        p.error("no database: pass --to or set DESPATCH_DATABASE_URL")
    report = migrate(args.sources, args.to, args.dry_run)
    print(json.dumps({k: v for k, v in report.items() if k != "sources"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
