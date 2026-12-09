"""The statute and Bill index: a SQLite file of raw, dated observations, gated against `as_of` at read time.

One file (`_local/statute/index.sqlite3`, WAL, `busy_timeout`) is shared by the web server and a fact-check worker
running as a separate OS process. Nothing is stripped or decided at write time: a print, a publication, an
amendment and its decision are stored as observed, with the date we first saw them, and every read gates each row
against the asking claim's `as_of`. A preload for one sitting therefore never leaks into the replay of another.

Manual (operator-uploaded) prints are scoped to the session they were uploaded to; Bills API prints and amendments
are public data shared by every session, admitted per sitting date. A generation counter bumped by every write
keys the per-process LRU, so a delete in one process is never served stale from another process's memory.

Everything here is synchronous; async callers run it in `asyncio.to_thread`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from contextlib import suppress as contextlib_suppress
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from despatch.factcheck.asof import AsOf, iso_date
from despatch.factcheck.cache import ByteLRU
from despatch.live.sessions import ROOT

logger = logging.getLogger("despatch.factcheck.statute")

INDEX_PATH = Path(os.getenv("DESPATCH_STATUTE_INDEX") or ROOT / "_local/statute/index.sqlite3")
BUSY_TIMEOUT_MS = 2000
CACHE_MB = float(os.getenv("DESPATCH_STATUTE_CACHE_MB", "8"))
LEASE_S = 150.0          # a preload holds its lease at most this long (its own budget is 90 s)
RECENT_PRELOAD_S = 900.0  # `ensure` does not start another preload this soon after one finished
MAX_ALL_PROVISIONS = 2_000  # heading matches scan at most this many provisions of one print

# Per-process hot set of Bill lookups, keyed by (index generation, ...): never stale across processes.
lru = ByteLRU(max_bytes=int(CACHE_MB * 2**20), ttl_s=600)
_ready: set[str] = set()
_ready_lock = threading.Lock()
_generation_lock = threading.Lock()
_generation_reader: sqlite3.Connection | None = None
_reader_key: tuple | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS provision (
  jurisdiction TEXT, instrument TEXT,
  instrument_key TEXT NOT NULL DEFAULT '',
  print_id TEXT NOT NULL DEFAULT '',
  ref TEXT NOT NULL DEFAULT '',
  as_of TEXT NOT NULL DEFAULT '',
  heading TEXT, text TEXT, url TEXT, publisher TEXT,
  valid_from TEXT, valid_to TEXT, status TEXT, flags TEXT,
  first_seen_utc TEXT, sha256 TEXT, ord INTEGER NOT NULL DEFAULT 0, context TEXT,
  PRIMARY KEY (instrument_key, print_id, ref, as_of)
);
CREATE INDEX IF NOT EXISTS provision_lookup ON provision (instrument_key, ref, as_of);
CREATE INDEX IF NOT EXISTS provision_print ON provision (print_id);
CREATE TABLE IF NOT EXISTS print (
  print_id TEXT NOT NULL DEFAULT '' PRIMARY KEY,
  bill_key TEXT NOT NULL DEFAULT '',
  jurisdiction TEXT, house TEXT, label TEXT,
  scope_session TEXT NOT NULL DEFAULT '',
  source TEXT, format TEXT,
  publication_id TEXT NOT NULL DEFAULT '', document_id TEXT NOT NULL DEFAULT '',
  group_key TEXT NOT NULL DEFAULT '',
  display_date TEXT, frbr_date TEXT, published_on TEXT,
  first_seen_utc TEXT, url TEXT, sha256 TEXT, doc_id TEXT, title TEXT, provisions INTEGER NOT NULL DEFAULT 0,
  binding TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS print_bill ON print (bill_key);
CREATE TABLE IF NOT EXISTS publication (
  bill_key TEXT NOT NULL DEFAULT '', publication_id TEXT NOT NULL DEFAULT '',
  house TEXT, type_id INTEGER, title TEXT, display_date TEXT, links TEXT, files TEXT, first_seen_utc TEXT,
  PRIMARY KEY (bill_key, publication_id)
);
CREATE TABLE IF NOT EXISTS amendment (
  bill_id TEXT NOT NULL DEFAULT '', amendment_id TEXT NOT NULL DEFAULT '', observed_as_of TEXT NOT NULL DEFAULT '',
  stage_id TEXT, target_ref TEXT, text TEXT, url TEXT, number TEXT, house TEXT, stage_label TEXT,
  stage_last_sitting TEXT, paper_date TEXT, first_seen_utc TEXT,
  decision TEXT, decision_sitting_date TEXT, print_group TEXT,
  PRIMARY KEY (bill_id, amendment_id, observed_as_of)
);
CREATE INDEX IF NOT EXISTS amendment_target ON amendment (bill_id, target_ref);
CREATE TABLE IF NOT EXISTS session_bill (
  session TEXT NOT NULL DEFAULT '', bill_key TEXT NOT NULL DEFAULT '',
  print_id TEXT, title TEXT, house TEXT, stage TEXT,
  source TEXT, status TEXT, lease_utc TEXT, jurisdiction TEXT, detail TEXT,
  via_upload INTEGER NOT NULL DEFAULT 0, via_manual INTEGER NOT NULL DEFAULT 0, via_auto INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (session, bill_key)
);
CREATE TABLE IF NOT EXISTS lease (
  session TEXT NOT NULL DEFAULT '' PRIMARY KEY,
  owner TEXT, state TEXT, lease_utc TEXT, expires_utc TEXT, finished_utc TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT NOT NULL DEFAULT '' PRIMARY KEY, value TEXT);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def path() -> Path:
    return Path(INDEX_PATH)


def exists() -> bool:
    return path().is_file()


def _open(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    return conn


def connect(*, create: bool = True) -> sqlite3.Connection | None:
    """A connection in WAL mode with `busy_timeout`, or None when the file is absent and `create` is false."""
    db = path()
    existed = db.is_file()
    if not existed:
        if not create:
            return None
        db.parent.mkdir(parents=True, exist_ok=True)
    conn = _open(db)
    key = str(db.resolve())
    with _ready_lock:
        fresh = not existed or key not in _ready
    if fresh:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        _migrate(conn)
        with _ready_lock:
            _ready.add(key)
    return conn


# Columns added after the first schema: an index file written by an older build gains them in place.
_ADDED_COLUMNS = {
    "session_bill": (("via_upload", "INTEGER NOT NULL DEFAULT 0"), ("via_manual", "INTEGER NOT NULL DEFAULT 0"),
                     ("via_auto", "INTEGER NOT NULL DEFAULT 0")),
    "print": (("binding", "TEXT NOT NULL DEFAULT ''"),),
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns:
            if name not in have:
                with contextlib_suppress(sqlite3.OperationalError):   # another process added it first
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def reset_schema_cache() -> None:
    """Forget which files were initialised (a deleted file is rebuilt on the next write)."""
    with _ready_lock:
        _ready.clear()
    with _generation_lock:
        _close_generation_reader()


@contextmanager
def write(*, bump: bool = True):
    """One immediate (write-locked) transaction; rolled back on any error.

    `bump` advances the Bill generation that keys every process's Bill LRU. Statute write-backs (Acts, SIs, BOE
    blocks) never touch Bill data, so they commit without it and never invalidate Bill lookups."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        if bump:
            conn.execute("UPDATE meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key = 'gen'")
            conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('gen', '1')")
        conn.execute("COMMIT")
    finally:
        conn.close()


def read(fn, default=None):
    """`fn(conn)` on a read connection; `default` when the index does not exist (never creates it)."""
    try:
        conn = connect(create=False)
    except sqlite3.Error as error:
        logger.warning("Statute index unreadable (%s)", type(error).__name__)
        return default
    if conn is None:
        return default
    with closing(conn):
        try:
            if not _has_schema(conn):
                return default
            return fn(conn)
        except sqlite3.Error as error:
            logger.warning("Statute index read failed (%s)", type(error).__name__)
            return default


def _has_schema(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None


def _close_generation_reader() -> None:
    global _generation_reader, _reader_key
    if _generation_reader is not None:
        _generation_reader.close()
    _generation_reader = _reader_key = None


def generation() -> str:
    """Read the last committed Bill generation without reopening SQLite on every LRU hit."""
    global _generation_reader, _reader_key
    db = path()
    with _generation_lock:
        try:
            stat = db.stat()
            key = (os.getpid(), db, stat.st_dev, stat.st_ino)
            if _reader_key != key:
                _close_generation_reader()
                # Read-only mode avoids creating an empty index if it disappears between stat and connect.
                _generation_reader = sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True,
                                                     timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None,
                                                     check_same_thread=False)
                _reader_key = key
            # Autocommit gives each SELECT a fresh snapshot, including commits from another process.
            with closing(_generation_reader.execute("SELECT value FROM meta WHERE key='gen'")) as cursor:
                row = cursor.fetchone()
            return f"{stat.st_dev}:{stat.st_ino}:{row[0]}" if row else "none"
        except (OSError, sqlite3.Error):
            _close_generation_reader()
            return "none"


# ---------------------------------------------------------------------------------------------------------------
# Keys


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").casefold()).strip("-")[:80]


def bill_key(jurisdiction: str, bill_id=None, title: str | None = None) -> str:
    """'bill:uk:4125' for a Bills API id, 'bill:es:title:...' for a Bill known only by title."""
    jurisdiction = (jurisdiction or "uk").lower()
    if bill_id not in (None, ""):
        return f"bill:{jurisdiction}:{slug(str(bill_id)) or 'x'}"
    return f"bill:{jurisdiction}:title:{slug(title or '') or 'untitled'}"


def statute_key(*parts) -> str:
    """Exact cold-cache key for an Act/SI/BOE provision: instrument, full cited path, as_passed and spoken title."""
    return "|".join(str(part) for part in parts)


# ---------------------------------------------------------------------------------------------------------------
# Read-time gates (pure)


def _date(value) -> str | None:
    return iso_date(value, prefix=True)


DEFAULT_TZ = {"uk": "Europe/London", "es": "Europe/Madrid"}


def sitting_end_utc(as_of: AsOf, tz: str | None = None, *, now: str | None = None) -> str:
    """The last moment our own observation still counts for a live sitting: now while it runs, and never later than
    the end of the sitting's own calendar day in its timezone (a live sitting replayed weeks later admits nothing we
    first saw after it ended)."""
    current = now or now_utc()
    if not as_of.date:
        return current
    try:
        zone = ZoneInfo(tz or "Europe/London")
    except Exception:  # noqa: BLE001 - an unknown zone falls back to London, never to "no bound"
        zone = ZoneInfo("Europe/London")
    end = datetime.combine(date.fromisoformat(as_of.date) + timedelta(days=1), dtime.min, zone)
    return min(current, end.astimezone(timezone.utc).isoformat(timespec="microseconds"))


def print_admitted(row: dict, as_of: AsOf, *, session: str, bound: str | None = None) -> bool:
    """A print (stored raw) is evidence for `as_of` only under the publication rules of plan 1.3.

    `bound` is `sitting_end_utc` for the sitting (computed by the caller once per lookup)."""
    if row.get("scope_session") and row["scope_session"] != session:
        return False
    cutoff = as_of.date
    if not cutoff:
        return False
    source = row.get("source")
    if source in {"manual", "operator_file"}:
        published = _date(row.get("published_on"))
        frbr = row.get("frbr_date")
        return bool(published and published <= cutoff and (not frbr or (_date(frbr) or "9999") <= cutoff))
    display = _date(row.get("display_date"))
    strict = bool(display and display <= cutoff)
    if row.get("format") == "akn":
        frbr = _date(row.get("frbr_date"))
        strict = strict and bool(frbr and frbr <= cutoff)
    if strict:
        return True
    if as_of.live:
        # The Bills API was seen dating a print one day ahead (and its AKN FRBR date a day after that). On a live
        # sitting our own observation of the print also counts, only when we first saw it before the sitting's day
        # ended (`bound`) and every date it carries is at most one day ahead: never a later edition seen weeks on.
        seen = row.get("first_seen_utc")
        skew = (date.fromisoformat(cutoff) + timedelta(days=1)).isoformat()
        dates_ok = bool(display and display <= skew)
        if row.get("format") == "akn":
            frbr = _date(row.get("frbr_date"))
            dates_ok = dates_ok and bool(frbr and frbr <= skew)
        return bool(seen and bound and seen <= bound and dates_ok)
    return False


def amendment_admitted(row: dict, as_of: AsOf, *, bound: str | None = None) -> bool:
    cutoff = as_of.date
    if not cutoff:
        return False
    last = _date(row.get("stage_last_sitting"))
    paper = _date(row.get("paper_date"))
    if (last and last <= cutoff) or (paper and paper <= cutoff):
        return True
    if as_of.live:
        seen = row.get("first_seen_utc")
        return bool(seen and bound and seen <= bound)
    return False


def decision_visible(row: dict, as_of: AsOf) -> bool:
    """A decision is shown only when it is a known decisive outcome and its own sitting is known and strictly
    precedes the claim's day. `NoDecision`, `QuestionProposed` and unknown values stay undecided."""
    from .bills import decision_label

    when = _date(row.get("decision_sitting_date"))
    return bool(decision_label(row.get("decision")) and when and as_of.date and when < as_of.date)


def merge_observations(rows: list[dict], as_of_date: str | None) -> dict:
    """One amendment seen by several preloads: the observation for this `as_of`, else the latest one; the earliest
    `first_seen_utc` for the same wording and target."""
    chosen = next((row for row in rows if row.get("observed_as_of") == as_of_date), None)
    if chosen is None:
        chosen = max(rows, key=lambda row: row.get("observed_as_of") or "")
    seen = [row["first_seen_utc"] for row in rows if row.get("first_seen_utc")
            and all(row.get(field) == chosen.get(field) for field in PROOF_FIELDS)]
    return {**chosen, "first_seen_utc": min(seen) if seen else None}


# ---------------------------------------------------------------------------------------------------------------
# Writers


VIA = ("upload", "manual", "auto")


def upsert_session_bill(session: str, key: str, *, title: str, source: str, status: str, jurisdiction: str,
                        house: str | None = None, stage: str | None = None, print_id: str | None = None,
                        detail: dict | None = None, via: str | None = None,
                        conn: sqlite3.Connection | None = None) -> None:
    """Insert or update one binding. Each origin (`upload`, an explicit `manual` Desk binding, `auto` resolution) is
    its own flag, so a preload never erases the fact that the operator uploaded or bound the Bill, and removing one
    origin never removes the others. `detail` keys are merged (a later writer never drops another writer's keys)."""
    via = via or ("auto" if source == "auto" else "manual")
    if via not in VIA:
        raise ValueError(f"unknown binding origin {via!r}")

    def run(c):
        row = c.execute("SELECT * FROM session_bill WHERE session=? AND bill_key=?", (session or "", key or "")).fetchone()
        old = _row(row) if row is not None else {}
        flags = {name: int(old.get(f"via_{name}") or 0) for name in VIA}
        flags[via] = 1
        merged = {**(old.get("detail") or {}), **(detail or {})}
        merged.pop("via", None)   # the origin lives in the flags, never in a detail another writer can overwrite
        c.execute(
            "INSERT OR REPLACE INTO session_bill (session, bill_key, print_id, title, house, stage, source, status, "
            "lease_utc, jurisdiction, detail, via_upload, via_manual, via_auto) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (session or "", key or "", print_id if print_id is not None else old.get("print_id"),
             title or old.get("title"), house if house is not None else old.get("house"),
             stage if stage is not None else old.get("stage"),
             "manual" if flags["upload"] or flags["manual"] else "auto", status, old.get("lease_utc"), jurisdiction,
             json.dumps(merged, ensure_ascii=False), flags["upload"], flags["manual"], flags["auto"]))

    if conn is not None:
        run(conn)
        return
    with write() as c:
        run(c)


def drop_binding_origin(session: str, key: str, via: str) -> bool:
    """Remove one origin of a binding; the row goes only when no origin is left. True when the row was removed."""
    if via not in VIA or not exists():
        return False
    removed = False
    with write() as c:
        row = c.execute("SELECT * FROM session_bill WHERE session=? AND bill_key=?", (session, key)).fetchone()
        if row is None:
            return False
        flags = {name: int(row[f"via_{name}"] or 0) for name in VIA}
        flags[via] = 0
        if not any(flags.values()):
            c.execute("DELETE FROM session_bill WHERE session=? AND bill_key=?", (session, key))
            removed = True
        else:
            c.execute("UPDATE session_bill SET via_upload=?, via_manual=?, via_auto=?, source=? WHERE session=? AND "
                      "bill_key=?", (flags["upload"], flags["manual"], flags["auto"],
                                     "manual" if flags["upload"] or flags["manual"] else "auto", session, key))
    lru.clear()
    return removed


def session_bills(session: str) -> list[dict]:
    def run(conn):
        return [_row(row) for row in conn.execute("SELECT * FROM session_bill WHERE session=? ORDER BY bill_key",
                                                  (session or "",))]
    return read(run, [])


def _row(row) -> dict:
    found = dict(row)
    if "detail" in found:
        try:
            found["detail"] = json.loads(found.get("detail") or "{}")
        except ValueError:
            found["detail"] = {}
    return found


def record_publications(key: str, publications: list[dict], *, seen: str | None = None,
                        conn: sqlite3.Connection | None = None) -> None:
    """Raw publication observations; `first_seen_utc` keeps its earliest value."""
    seen = seen or now_utc()
    sql = ("INSERT INTO publication (bill_key, publication_id, house, type_id, title, display_date, links, files, "
           "first_seen_utc) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(bill_key, publication_id) DO UPDATE SET "
           "house=excluded.house, type_id=excluded.type_id, title=excluded.title, display_date=excluded.display_date, "
           "links=excluded.links, files=excluded.files")
    rows = [(key, str(pub["id"]), pub.get("house"), pub.get("type_id"), pub.get("title"), pub.get("display_date"),
             json.dumps(pub.get("links") or []), json.dumps(pub.get("files") or []), seen) for pub in publications]

    def run(c):
        c.executemany(sql, rows)
    if conn is not None:
        run(conn)
    else:
        with write() as c:
            run(c)


def publications(key: str) -> list[dict]:
    def run(conn):
        found = []
        for row in conn.execute("SELECT * FROM publication WHERE bill_key=?", (key,)):
            item = dict(row)
            item["links"] = json.loads(item.get("links") or "[]")
            item["files"] = json.loads(item.get("files") or "[]")
            found.append(item)
        return found
    return read(run, [])


def store_print(print_row: dict, provisions: list[dict], *, conn: sqlite3.Connection | None = None) -> None:
    """Write one print and its provisions (whole clauses, schedule paragraphs, articles) in one transaction.

    It never removes another print: a manual upload that replaces an older one deletes the old print only after the
    new one (and its reference record and binding) has committed."""
    def run(c):
        first_seen = print_row.get("first_seen_utc") or now_utc()
        existing = c.execute("SELECT first_seen_utc FROM print WHERE print_id=?", (print_row["print_id"],)).fetchone()
        if existing and existing["first_seen_utc"]:
            first_seen = min(first_seen, existing["first_seen_utc"])
        c.execute("DELETE FROM provision WHERE print_id=?", (print_row["print_id"],))
        columns = ("print_id", "bill_key", "jurisdiction", "house", "label", "scope_session", "source", "format",
                   "publication_id", "document_id", "group_key", "display_date", "frbr_date", "published_on",
                   "first_seen_utc", "url", "sha256", "doc_id", "title", "provisions", "binding")
        values = {**{name: "" for name in ("scope_session", "publication_id", "document_id", "group_key", "binding")},
                  **{name: value for name, value in print_row.items() if value is not None},
                  "first_seen_utc": first_seen, "provisions": len(provisions)}
        c.execute(f"INSERT OR REPLACE INTO print ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                  tuple(values.get(name) for name in columns))
        c.executemany(
            "INSERT OR REPLACE INTO provision (jurisdiction, instrument, instrument_key, print_id, ref, as_of, heading, "
            "text, url, publisher, valid_from, valid_to, status, flags, first_seen_utc, sha256, ord, context) "
            "VALUES (?,?,?,?,?,'',?,?,?,?,NULL,NULL,?,?,?,?,?,?)",
            [(print_row.get("jurisdiction"), "bill", print_row["bill_key"], print_row["print_id"], item["ref"],
              item.get("heading") or "", item["text"], item.get("url") or "", item.get("publisher") or "",
              "printed", json.dumps(item.get("flags") or {}), first_seen, item.get("sha256") or "",
              int(item.get("ord") or number), item.get("context") or "")
             for number, item in enumerate(provisions)])

    if conn is not None:
        run(conn)
    else:
        with write() as c:
            run(c)


def set_print_doc(print_id: str, doc_id: str) -> None:
    with write() as c:
        c.execute("UPDATE print SET doc_id=? WHERE print_id=?", (doc_id, print_id))


def has_print(print_id: str) -> bool:
    return bool(read(lambda conn: conn.execute("SELECT 1 FROM print WHERE print_id=?", (print_id,)).fetchone(), None))


def _delete_print(c: sqlite3.Connection, print_id: str) -> None:
    c.execute("DELETE FROM provision WHERE print_id=?", (print_id,))
    c.execute("DELETE FROM print WHERE print_id=?", (print_id,))
    c.execute("UPDATE session_bill SET print_id=NULL WHERE print_id=?", (print_id,))


def delete_print(print_id: str, *, session: str | None = None) -> bool:
    """Remove a print and its provisions. With `session`, only a print scoped to that session."""
    if not exists():
        return False
    with write() as c:
        row = c.execute("SELECT scope_session FROM print WHERE print_id=?", (print_id,)).fetchone()
        if row is None or (session is not None and row["scope_session"] != session):
            return False
        _delete_print(c, print_id)
    lru.clear()
    return True


def prints_for(key: str) -> list[dict]:
    return read(lambda conn: [dict(row) for row in conn.execute("SELECT * FROM print WHERE bill_key=?", (key,))], [])


def session_prints(session: str) -> list[dict]:
    return read(lambda conn: [dict(row) for row in conn.execute(
        "SELECT * FROM print WHERE scope_session=?", (session or "",))], [])


def forget_session(session: str) -> list[str]:
    """Everything scoped to a deleted session: its bindings, lease and manual prints (with their provisions)."""
    if not exists():
        return []
    with write() as c:
        ids = [row["print_id"] for row in c.execute("SELECT print_id FROM print WHERE scope_session=?", (session,))]
        for print_id in ids:
            _delete_print(c, print_id)
        c.execute("DELETE FROM session_bill WHERE session=?", (session,))
        c.execute("DELETE FROM lease WHERE session=?", (session,))
    lru.clear()
    return ids


# What a paper proof was verified against: a refresh keeps the proof only while all of these are unchanged.
PROOF_FIELDS = ("text", "stage_id", "print_group", "number", "target_ref")


def store_amendments(rows: list[dict], *, conn: sqlite3.Connection | None = None) -> None:
    """Raw amendment observations, keyed by (bill, amendmentId, observed_as_of); the earliest first_seen kept.

    A refresh of the same observation keeps its verified amendment-paper date only when the amendment's text, stage,
    print, number and target are exactly the ones that paper was matched against; any change drops it."""
    columns = ("bill_id", "amendment_id", "observed_as_of", "stage_id", "target_ref", "text", "url", "number", "house",
               "stage_label", "stage_last_sitting", "paper_date", "first_seen_utc", "decision", "decision_sitting_date",
               "print_group")

    def run(c):
        for row in rows:
            existing = c.execute(
                "SELECT MIN(first_seen_utc) AS seen FROM amendment WHERE bill_id=? AND amendment_id=? AND "
                + " AND ".join(f"COALESCE({field}, '')=?" for field in PROOF_FIELDS),
                (row["bill_id"], row["amendment_id"], *(str(row.get(field) or "") for field in PROOF_FIELDS)),
            ).fetchone()
            seen = row.get("first_seen_utc") or now_utc()
            if existing and existing["seen"]:
                seen = min(seen, existing["seen"])
            paper = row.get("paper_date") or ""
            if not paper:
                same = c.execute("SELECT * FROM amendment WHERE bill_id=? AND amendment_id=? AND observed_as_of=?",
                                 (row["bill_id"], row["amendment_id"], row.get("observed_as_of") or "")).fetchone()
                if same is not None and same["paper_date"] and all(
                        str(same[name] or "") == str(row.get(name) or "") for name in PROOF_FIELDS):
                    paper = same["paper_date"]
            values = {**row, "paper_date": paper, "first_seen_utc": seen}
            c.execute(f"INSERT OR REPLACE INTO amendment ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                      tuple(values.get(name) if values.get(name) is not None else "" for name in columns))

    if conn is not None:
        run(conn)
    else:
        with write() as c:
            run(c)


def record_paper_membership(proofs: list[dict]) -> int:
    """Explicit amendment-paper membership verified by `papers.member`, recorded on exactly one observation each.

    Each proof names the observation (`bill_id`, `amendment_id`, `observed_as_of`) and the `PROOF_FIELDS` it was
    verified against, plus `paper_date`. The date is written only when that observation still carries exactly those
    values and the paper is dated on or before the observation's own sitting; it never reaches another observation
    (another sitting's preload, or a different text of the same amendment). The earliest proven date is kept.
    Returns the number of observations updated."""
    valid = []
    for proof in proofs:
        when = _date(proof.get("paper_date"))
        observed = _date(proof.get("observed_as_of"))
        if when and observed and when <= observed:
            valid.append((when, str(proof["bill_id"]), str(proof["amendment_id"]), observed,
                          *(str(proof.get(name) or "") for name in PROOF_FIELDS), when))
    if not valid or not exists():
        return 0
    with write() as c:
        changed = 0
        for values in valid:
            changed += c.execute(
                "UPDATE amendment SET paper_date=? WHERE bill_id=? AND amendment_id=? AND observed_as_of=? AND "
                + " AND ".join(f"COALESCE({name}, '')=?" for name in PROOF_FIELDS)
                + " AND (paper_date='' OR paper_date IS NULL OR paper_date>?)", values).rowcount
    return changed


# ---------------------------------------------------------------------------------------------------------------
# Lease (one preload per session across processes)


def acquire_lease(session: str, owner: str, *, ttl_s: float = LEASE_S, recent_s: float | None = None) -> bool:
    """Take the session's preload lease. False when another live lease holds it, or (with `recent_s`) when a
    preload finished that recently."""
    now = datetime.now(timezone.utc)
    with write(bump=False) as c:
        row = c.execute("SELECT * FROM lease WHERE session=?", (session,)).fetchone()
        if row is not None:
            expires = row["expires_utc"] or ""
            if row["state"] == "loading" and row["owner"] != owner and expires > now.isoformat():
                return False
            if recent_s is not None and row["state"] in {"done", "partial"} and row["finished_utc"]:
                finished = datetime.fromisoformat(row["finished_utc"])
                if (now - finished).total_seconds() < recent_s:
                    return False
        c.execute("INSERT OR REPLACE INTO lease (session, owner, state, lease_utc, expires_utc, finished_utc, detail) "
                  "VALUES (?,?,?,?,?,NULL,NULL)",
                  (session, owner, "loading", now.isoformat(), (now + timedelta(seconds=ttl_s)).isoformat()))
    return True


def release_lease(session: str, owner: str, state: str, detail: dict | None = None) -> None:
    if not exists():
        return
    with write(bump=False) as c:
        c.execute("UPDATE lease SET state=?, finished_utc=?, detail=? WHERE session=? AND owner=?",
                  (state, now_utc(), json.dumps(detail or {}), session, owner))


def lease(session: str) -> dict | None:
    found = read(lambda conn: conn.execute("SELECT * FROM lease WHERE session=?", (session,)).fetchone())
    return dict(found) if found else None


def new_owner() -> str:
    return f"{os.getpid()}:{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------------------------------------------
# Live lookup


def _bill_snapshot(conn, session: str, key: str) -> dict:
    prints = [dict(row) for row in conn.execute(
        "SELECT * FROM print WHERE bill_key=? AND (scope_session='' OR scope_session=?)", (key, session))]
    pubs = []
    for row in conn.execute("SELECT * FROM publication WHERE bill_key=? AND type_id=5", (key,)):
        item = dict(row)
        item["links"] = json.loads(item.get("links") or "[]")
        item["files"] = json.loads(item.get("files") or "[]")
        pubs.append(item)
    return {"prints": prints, "publications": pubs}


def _pub_group(pub: dict) -> str:
    from .bills import group_key

    return group_key({**pub, "id": pub.get("publication_id", pub.get("id"))})


def _pub_info(pub: dict) -> dict:
    return {"publication_id": str(pub.get("publication_id") or pub.get("id") or ""), "title": pub.get("title"),
            "display_date": _date(pub.get("display_date")), "house": pub.get("house"),
            "url": next(iter(pub.get("links") or []), None)}


def select_print(snapshot: dict, as_of: AsOf, *, session: str, bound: str | None = None,
                 house: str | None = None) -> dict:
    """The latest print admissible on `as_of`: {"print": row | None, "reason", "group", "needs": [publication...]}.

    Print groups (one official print number and version of one house and day, `bills.group_key`) are the unit of
    choice. Observed Bills API print publications count even when not indexed (a Commons print behind a bot
    challenge): when the latest admissible group is one we do not hold, there is no Bill evidence at all, never an
    older print whose clause numbers may no longer match. A group whose own AKN dates it after `as_of` is not
    admissible at all (the latest *actually* admissible group is used). Two distinct groups on the latest day are
    never chosen between by date: only an operator's explicit binding to one of them, or the sitting's own house
    when they belong to different houses, decides; otherwise the choice fails closed (`ambiguous_print`)."""
    from .bills import group_date

    groups: dict[str, dict] = {}   # group -> {"date", "rows": [...], "pubs": [...], "blocked", "explicit", "house"}

    def entry(group: str, day: str, group_house: str | None) -> dict:
        found = groups.setdefault(group, {"date": day, "rows": [], "pubs": [], "blocked": False, "explicit": False,
                                          "house": group_house})
        if day and (not found["date"] or day > found["date"]):
            found["date"] = day
        return found

    for row in snapshot["prints"]:
        operator = row.get("source") in {"manual", "operator_file"}
        group = row.get("group_key") or f"print|{row['print_id']}"
        admitted = print_admitted(row, as_of, session=session, bound=bound)
        if not admitted:
            if not operator and row.get("format") == "akn" and row.get("group_key"):
                entry(group, group_date(group), row.get("house"))["blocked"] = True   # its own FRBR date is later
            continue
        own = _date(row.get("published_on") if operator else row.get("display_date")) or ""
        # An operator print bound to an API group is that group; dated by its own publication date when the API's
        # (sometimes a day ahead) is not admissible yet.
        found = entry(group, own if operator else (group_date(group) or own), row.get("house"))
        if operator and row.get("binding") == "explicit":
            found["explicit"] = True
        found["rows"].append(row)
    for pub in snapshot["publications"]:
        group = _pub_group(pub)
        pseudo = {"source": "api", "format": "", "display_date": pub.get("display_date"),
                  "first_seen_utc": pub.get("first_seen_utc"), "scope_session": ""}
        covered = group in groups and groups[group]["rows"]
        if not covered and not print_admitted(pseudo, as_of, session=session, bound=bound):
            continue
        entry(group, groups.get(group, {}).get("date") or _date(pub.get("display_date")) or "", pub.get("house"))[
            "pubs"].append(pub)
    live = {key: value for key, value in groups.items() if not value["blocked"] and (value["rows"] or value["pubs"])}
    if not live:
        return {"print": None, "reason": "no_admissible_print", "group": None, "needs": []}
    latest = max(value["date"] for value in live.values())
    tied = [key for key, value in live.items() if value["date"] == latest]
    if len(tied) > 1:
        explicit = [key for key in tied if live[key]["explicit"]]
        houses = {live[key]["house"] for key in tied}
        in_house = [key for key in tied if house and live[key]["house"] == house]
        if len(explicit) == 1:
            tied = explicit
        elif house and len(houses) == len(tied) and len(in_house) == 1:
            tied = in_house
        else:
            return {"print": None, "reason": "ambiguous_print", "group": None,
                    "needs": [_pub_info(pub) for key in sorted(tied) for pub in live[key]["pubs"][:1]]}
    group = tied[0]
    chosen = live[group]
    if not chosen["rows"]:
        return {"print": None, "reason": "latest_print_not_indexed", "group": group,
                "needs": [_pub_info(pub) for pub in chosen["pubs"][:1]]}
    rows = sorted(chosen["rows"], key=lambda row: (row.get("source") == "api", row.get("first_seen_utc") or ""))
    return {"print": rows[-1], "reason": "ok", "group": group, "needs": []}


def lookup(session: str, key: str, refs: list[str], as_of: AsOf, *, want_amendments: bool = True,
           want_all: bool = False, now: str | None = None, tz: str | None = None, house: str | None = None) -> dict:
    """Read-time gated Bill data for one session and Bill: the selected print, the provisions for `refs` (or, with
    `want_all`, every provision's ref, heading and the first 2,000 characters of its text, for heading matches) and
    the admitted amendments targeting them."""
    bound = sitting_end_utc(as_of, tz, now=now) if as_of.live else None
    cache_key = (generation(), session, key, tuple(refs), as_of.date, as_of.live, bound and bound[:16], want_amendments,
                 want_all, house)
    if cache_key[0] != "none":
        try:
            return lru[cache_key]
        except KeyError:
            pass

    def run(conn):
        snapshot = _bill_snapshot(conn, session, key)
        selected = select_print(snapshot, as_of, session=session, bound=bound, house=house)
        chosen = selected["print"]
        out = {"print": chosen, "reason": selected["reason"], "needs": selected["needs"], "provisions": [],
               "amendments": {}}
        if chosen is None:
            return out
        if want_all:
            rows = conn.execute("SELECT ref, heading, ord, substr(text, 1, 2000) AS text FROM provision "
                                "WHERE print_id=? ORDER BY ord LIMIT ?", (chosen["print_id"], MAX_ALL_PROVISIONS))
        else:
            marks = ",".join("?" * len(refs)) or "''"
            rows = conn.execute(f"SELECT * FROM provision WHERE print_id=? AND ref IN ({marks}) ORDER BY ord",
                                (chosen["print_id"], *refs))
        out["provisions"] = [dict(row) for row in rows]
        if want_amendments and not want_all and chosen.get("group_key") and key.startswith("bill:uk:") \
                and ":title:" not in key:
            bill_id = key.split(":", 2)[2]
            targets = [row["ref"] for row in out["provisions"]]
            if targets:
                marks = ",".join("?" * len(targets))
                grouped: dict[str, list[dict]] = {}
                for row in conn.execute(f"SELECT * FROM amendment WHERE bill_id=? AND target_ref IN ({marks})",
                                        (bill_id, *targets)):
                    grouped.setdefault(row["amendment_id"], []).append(dict(row))
                for observations in grouped.values():
                    merged = merge_observations(observations, as_of.date)
                    if merged.get("print_group") != chosen["group_key"]:
                        continue  # tabled against another print: its page/line and clause numbers do not apply
                    if not amendment_admitted(merged, as_of, bound=bound):
                        continue
                    shown = dict(merged)
                    if not decision_visible(merged, as_of):
                        shown["decision"] = None
                    out["amendments"].setdefault(merged["target_ref"], []).append(shown)
                for found in out["amendments"].values():
                    found.sort(key=lambda row: (_number_key(row.get("number")), row.get("amendment_id")))
        return out

    result = read(run, {"print": None, "reason": "no_index", "needs": [], "provisions": [], "amendments": {}})
    if cache_key[0] != "none":
        lru[cache_key] = result
    return result


def print_provision(print_id: str, ref: str) -> tuple[dict, dict] | None:
    """(print row, provision row) for one provision of one already-selected print, read-only; None when the index,
    the print or the provision is missing. Never selects a print: the caller already admitted `print_id`."""
    def run(conn):
        printed = conn.execute("SELECT * FROM print WHERE print_id=?", (print_id,)).fetchone()
        if printed is None:
            return None
        provision = conn.execute("SELECT * FROM provision WHERE print_id=? AND ref=? ORDER BY ord LIMIT 1",
                                 (print_id, ref)).fetchone()
        return (dict(printed), dict(provision)) if provision is not None else None

    if not print_id or not ref:
        return None
    return read(run, None)


def _number_key(value) -> tuple:
    text = str(value or "")
    match = re.match(r"(\d+)", text)
    return (int(match.group(1)) if match else 10**9, text)


def provision_total(print_ids: list[str]) -> int:
    if not print_ids:
        return 0
    marks = ",".join("?" * len(print_ids))
    found = read(lambda conn: conn.execute(f"SELECT COUNT(*) AS n FROM provision WHERE print_id IN ({marks})",
                                           tuple(print_ids)).fetchone())
    return int(found["n"] or 0) if found else 0


# ---------------------------------------------------------------------------------------------------------------
# Cold statute write-back (Act sections, SI provisions, BOE blocks)


def get_statute(key: str, instrument_key: str, as_of: str) -> tuple[bool, dict | None]:
    """(hit, item): a previously resolved provision (`item`) or a recorded absence (`None`)."""
    def run(conn):
        return conn.execute("SELECT status, flags FROM provision WHERE instrument_key=? AND print_id='' AND ref=? AND "
                            "as_of=?", (instrument_key, key, as_of)).fetchone()
    row = read(run)
    if row is None:
        return False, None
    if row["status"] == "absent":
        return True, None
    try:
        item = json.loads(row["flags"] or "null")
    except ValueError:
        return False, None
    return (True, item) if isinstance(item, dict) and item.get("text") and item.get("url") else (False, None)


def put_statute(key: str, instrument_key: str, as_of: str, item: dict | None, *, jurisdiction: str) -> None:
    """Write a resolved provision (or its absence) back, exactly keyed: never another date, path or title."""
    try:
        with write(bump=False) as c:
            c.execute(
                "INSERT OR REPLACE INTO provision (jurisdiction, instrument, instrument_key, print_id, ref, as_of, "
                "heading, text, url, publisher, valid_from, valid_to, status, flags, first_seen_utc, sha256, ord, "
                "context) VALUES (?,?,?,'',?,?,?,?,?,?,?,?,?,?,?,'',0,'')",
                (jurisdiction, "statute", instrument_key, key, as_of, "", (item or {}).get("text") or "",
                 (item or {}).get("url") or "", (item or {}).get("publisher") or "",
                 ((item or {}).get("legal") or {}).get("valid_from"), None, "ok" if item else "absent",
                 json.dumps(item, ensure_ascii=False) if item else "null", now_utc()))
    except sqlite3.Error as error:
        logger.info("Statute write-back skipped (%s)", type(error).__name__)
