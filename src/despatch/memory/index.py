"""The index of every sitting: full-text search with filters.

`Backend` is what the rest of the memory code relies on. `SqliteIndex` implements it with SQLite FTS5
(porter stemming, bm25 ranking, highlighted snippets). A Postgres backend would keep the same
methods with one table `memory_docs` holding the same columns plus
`tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', text || ' ' || speaker || ' ' || topic)) STORED`
(GIN index, `ts_rank_cd` for ranking, `ts_headline` for snippets) and `embedding vector(1024)`
(pgvector, HNSW index) so that semantic ranking happens in the database instead of in Python.

Filters are the same everywhere: speaker, topic, verdict, evasion, commitment, kind, date range,
sitting, chapter, member id.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Protocol

from despatch.live.feeds import key

from .records import Doc

HIT_OPEN, HIT_CLOSE = "\x02", "\x03"
STOP = set("a an and are as at be but by did do does for from had has have he her his how i if in into is it its "
           "me my no not of on or our she so that the their them then there they this to was we were what when "
           "where which who why will with would you your about any were been said say says".split())


@dataclass
class Filters:
    speaker: str | None = None          # a speaker key ('andyburnham') or a name
    member_id: int | None = None
    topic: str | None = None            # topic id ('europe') or label ('Europe')
    verdict: list[str] = field(default_factory=list)
    evasion: bool | None = None         # True: only answers that were not clear replies
    commitment: bool | None = None      # True: only promises (and the speeches that made them)
    kind: list[str] = field(default_factory=list)
    date_from: str | None = None        # YYYY-MM-DD, inclusive
    date_to: str | None = None
    session: list[str] = field(default_factory=list)
    chapter: str | None = None
    before: str | None = None           # YYYY-MM-DD: only sittings on earlier days (same-day order is unknown)

    @classmethod
    def from_params(cls, p: dict) -> "Filters":
        def many(name):
            v = p.get(name)
            if not v:
                return []
            items = v if isinstance(v, list) else str(v).split(",")
            return [x.strip() for x in items if x and str(x).strip()]

        def flag(name):
            v = p.get(name)
            if v in (None, "", "any"):
                return None
            return str(v).lower() in ("1", "true", "yes", "on")

        mid = p.get("member_id")
        return cls(speaker=p.get("speaker") or None, member_id=int(mid) if mid not in (None, "") else None,
                   topic=p.get("topic") or None, verdict=many("verdict"), evasion=flag("evasion"),
                   commitment=flag("commitment"), kind=many("kind"),
                   date_from=p.get("from") or p.get("date_from") or None,
                   date_to=p.get("to") or p.get("date_to") or None,
                   session=many("session") or many("sitting"), chapter=p.get("chapter") or None)

    def sql(self, alias: str = "d") -> tuple[str, list]:
        where, args = [], []
        a = f"{alias}."
        if self.speaker:
            k = self.speaker if re.fullmatch(r"[a-z]+", self.speaker) else key(self.speaker)
            where.append(f"({a}speaker_key = ? OR {a}asker_key = ?)")
            args += [k, k]
        if self.member_id:
            where.append(f"{a}member_id = ?")
            args.append(self.member_id)
        if self.topic:
            where.append(f"({a}topic_id = ? OR lower({a}topic) = lower(?))")
            args += [self.topic, self.topic]
        if self.verdict:
            where.append(f"{a}verdict IN ({','.join('?' * len(self.verdict))})")
            args += self.verdict
        if self.evasion is not None:
            where.append(f"{a}kind = 'qa' AND {a}evasion = ?")
            args.append(int(self.evasion))
        if self.commitment is not None:
            where.append(f"{a}commitment = ?")
            args.append(int(self.commitment))
        if self.kind:
            where.append(f"{a}kind IN ({','.join('?' * len(self.kind))})")
            args += self.kind
        if self.date_from:
            where.append(f"{a}date >= ?")
            args.append(self.date_from)
        if self.date_to:
            where.append(f"{a}date <= ?")
            args.append(self.date_to)
        if self.session:
            where.append(f"{a}session IN ({','.join('?' * len(self.session))})")
            args += self.session
        if self.chapter:
            where.append(f"{a}chapter_id = ?")
            args.append(self.chapter)
        if self.before:
            where.append(f"{a}date < ?")
            args.append(self.before)
        return (" AND ".join(where) or "1"), args


@dataclass
class Hit:
    doc: Doc
    score: float
    snippet: list[dict]                 # [{"text": str, "hit": bool}]

    def as_dict(self) -> dict:
        d = self.doc.as_dict()
        return {**d, "score": round(self.score, 4), "snippet": self.snippet, "link": self.doc.link()}


def to_fts(query: str, mode: str = "and") -> str:
    """User words -> a safe FTS5 query: "phrases" kept, every word quoted (no operators get through),
    the last word as a prefix. `mode='or'` drops stop words and ORs the rest (a looser second try)."""
    phrases = re.findall(r'"([^"]+)"', query)
    rest = re.sub(r'"[^"]*"', " ", query)
    words = re.findall(r"[\w'’-]+", rest.lower())
    words = [w.strip("'’-") for w in words if w.strip("'’-")]
    if mode == "or":
        words = [w for w in words if w not in STOP] or words
    parts = [f'"{p.replace(chr(34), "")}"' for p in phrases if p.strip()]
    for i, w in enumerate(words):
        last = i == len(words) - 1 and not phrases and len(w) >= 3 and mode == "and"
        parts.append(f'"{w}"' + ("*" if last else ""))
    return (" OR " if mode == "or" else " ").join(parts)


def split_snippet(s: str) -> list[dict]:
    out, hit = [], False
    for piece in re.split(f"([{HIT_OPEN}{HIT_CLOSE}])", s or ""):
        if piece == HIT_OPEN:
            hit = True
        elif piece == HIT_CLOSE:
            hit = False
        elif piece:
            out.append({"text": piece, "hit": hit})
    return out


class Backend(Protocol):
    def replace_session(self, session: str, docs: list[Doc], meta: dict, signature: str) -> None: ...
    def remove_session(self, session: str) -> None: ...
    def signatures(self) -> dict[str, str]: ...
    def search(self, query: str, filters: Filters, limit: int = 20, offset: int = 0) -> tuple[list[Hit], int]: ...
    def docs(self, filters: Filters, limit: int = 500, order: str = "date") -> list[Doc]: ...
    def get(self, doc_ids: list[str]) -> list[Doc]: ...
    def sittings(self) -> list[dict]: ...
    def facets(self, filters: Filters | None = None) -> dict: ...


_DOC_FIELDS = [f.name for f in fields(Doc)]
_COLS = [c for c in _DOC_FIELDS if c != "extra"] + ["extra"]


class SqliteIndex:
    """SQLite + FTS5. One file (`_local/memory/index-<port>.sqlite3`); rebuilt from the hub any time."""

    VERSION = 1

    def __init__(self, path: Path | str = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        if str(path) != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version != self.VERSION:
            for t in ("docs", "docs_fts", "sittings"):
                self.db.execute(f"DROP TABLE IF EXISTS {t}")
            self.db.execute(f"PRAGMA user_version={self.VERSION}")
        self.db.execute(f"""CREATE TABLE IF NOT EXISTS docs (
            rowid INTEGER PRIMARY KEY, doc_id TEXT UNIQUE NOT NULL, session TEXT NOT NULL, kind TEXT NOT NULL,
            ref TEXT, date TEXT, title TEXT, speaker TEXT, speaker_key TEXT, t REAL, text TEXT, quote TEXT,
            member_id INTEGER, party TEXT, role TEXT, department TEXT, topic TEXT, topic_id TEXT, verdict TEXT,
            quality TEXT, evasion INTEGER, evasion_type TEXT, commitment INTEGER, asker TEXT, asker_key TEXT,
            turn_id TEXT, chapter_id TEXT, extra TEXT)""")
        for col in ("session", "speaker_key", "asker_key", "date", "topic_id", "kind", "member_id"):
            self.db.execute(f"CREATE INDEX IF NOT EXISTS docs_{col} ON docs({col})")
        self.db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
            text, speaker, topic, title, tokenize = 'porter unicode61 remove_diacritics 2')""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS sittings (
            session TEXT PRIMARY KEY, date TEXT, title TEXT, house TEXT, signature TEXT, docs INTEGER,
            indexed_at REAL, meta TEXT)""")

    # -- writing ------------------------------------------------------------------------------
    def replace_session(self, session: str, docs: list[Doc], meta: dict, signature: str) -> None:
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self._delete(session)
                for d in docs:
                    row = d.as_dict()
                    row["extra"] = json.dumps(row["extra"], ensure_ascii=False)
                    row["evasion"], row["commitment"] = int(row["evasion"]), int(row["commitment"])
                    cur = self.db.execute(f"INSERT INTO docs({','.join(_COLS)}) VALUES ({','.join('?' * len(_COLS))})",
                                          [row[c] for c in _COLS])
                    self.db.execute("INSERT INTO docs_fts(rowid, text, speaker, topic, title) VALUES (?,?,?,?,?)",
                                    (cur.lastrowid, d.text, d.speaker or "", d.topic or "", d.title or ""))
                self.db.execute("INSERT OR REPLACE INTO sittings VALUES (?,?,?,?,?,?,?,?)",
                                (session, meta.get("date") or (docs[0].date if docs else ""), meta.get("title") or session,
                                 meta.get("house"), signature, len(docs), time.time(), json.dumps(meta, ensure_ascii=False)))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    def _delete(self, session: str) -> None:
        self.db.execute("DELETE FROM docs_fts WHERE rowid IN (SELECT rowid FROM docs WHERE session = ?)", (session,))
        self.db.execute("DELETE FROM docs WHERE session = ?", (session,))
        self.db.execute("DELETE FROM sittings WHERE session = ?", (session,))

    def remove_session(self, session: str) -> None:
        with self.lock:
            self.db.execute("BEGIN")
            self._delete(session)
            self.db.execute("COMMIT")

    def signatures(self) -> dict[str, str]:
        with self.lock:
            return {r["session"]: r["signature"] for r in self.db.execute("SELECT session, signature FROM sittings")}

    # -- reading ------------------------------------------------------------------------------
    @staticmethod
    def _doc(row: sqlite3.Row) -> Doc:
        d = {c: row[c] for c in _COLS}
        d["extra"] = json.loads(d["extra"] or "{}")
        d["evasion"], d["commitment"] = bool(d["evasion"]), bool(d["commitment"])
        return Doc(**d)

    def search(self, query: str, filters: Filters, limit: int = 20, offset: int = 0) -> tuple[list[Hit], int]:
        """Best matches first (bm25: the text counts most, then speaker and topic); no query = newest first."""
        where, args = filters.sql()
        with self.lock:
            if not query.strip():
                total = self.db.execute(f"SELECT count(*) FROM docs d WHERE {where}", args).fetchone()[0]
                rows = self.db.execute(f"SELECT d.* FROM docs d WHERE {where} ORDER BY d.date DESC, d.session, d.t "
                                       f"LIMIT ? OFFSET ?", [*args, limit, offset]).fetchall()
                return [Hit(self._doc(r), 0.0, split_snippet(_short(r["text"]))) for r in rows], total
            for mode in ("and", "or"):
                fts = to_fts(query, mode)
                if not fts:
                    return [], 0
                sql = (f"FROM docs_fts f JOIN docs d ON d.rowid = f.rowid WHERE docs_fts MATCH ? AND {where}")
                try:
                    total = self.db.execute(f"SELECT count(*) {sql}", [fts, *args]).fetchone()[0]
                except sqlite3.OperationalError:
                    return [], 0
                if total or mode == "or":
                    rows = self.db.execute(
                        f"SELECT d.*, bm25(docs_fts, 1.0, 0.6, 0.4, 0.2) AS score, "
                        f"snippet(docs_fts, 0, '{HIT_OPEN}', '{HIT_CLOSE}', '…', 24) AS snip {sql} "
                        f"ORDER BY score LIMIT ? OFFSET ?", [fts, *args, limit, offset]).fetchall()
                    return [Hit(self._doc(r), -float(r["score"]), split_snippet(r["snip"])) for r in rows], total
        return [], 0

    def docs(self, filters: Filters, limit: int = 500, order: str = "date") -> list[Doc]:
        where, args = filters.sql()
        by = {"date": "d.date, d.session, d.t", "recent": "d.date DESC, d.session DESC, d.t"}.get(order, "d.date, d.t")
        with self.lock:
            rows = self.db.execute(f"SELECT d.* FROM docs d WHERE {where} ORDER BY {by} LIMIT ?", [*args, limit])
            return [self._doc(r) for r in rows]

    def get(self, doc_ids: list[str]) -> list[Doc]:
        if not doc_ids:
            return []
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM docs WHERE doc_id IN ({','.join('?' * len(doc_ids))})", doc_ids)
            found = {r["doc_id"]: self._doc(r) for r in rows}
        return [found[i] for i in doc_ids if i in found]

    def sittings(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT session, date, title, house, docs, indexed_at FROM sittings ORDER BY date DESC, session")
            return [dict(r) for r in rows]

    def facets(self, filters: Filters | None = None) -> dict:
        where, args = (filters or Filters()).sql()
        with self.lock:
            q = lambda sql: self.db.execute(sql, args).fetchall()  # noqa: E731
            speakers = q(f"SELECT speaker_key, max(speaker) AS name, max(party) AS party, count(*) AS n FROM docs d "
                         f"WHERE {where} AND speaker_key != 'unknown' GROUP BY speaker_key ORDER BY n DESC")
            topics = q(f"SELECT topic_id, max(topic) AS label, count(*) AS n FROM docs d WHERE {where} AND topic_id IS NOT NULL "
                       f"GROUP BY topic_id ORDER BY n DESC")
            verdicts = q(f"SELECT verdict, count(*) AS n FROM docs d WHERE {where} AND verdict IS NOT NULL GROUP BY verdict")
            kinds = q(f"SELECT kind, count(*) AS n FROM docs d WHERE {where} GROUP BY kind")
            sittings = q(f"SELECT d.session, max(d.date) AS date, max(d.title) AS title, count(*) AS n FROM docs d "
                         f"WHERE {where} GROUP BY d.session ORDER BY date DESC")
            dates = self.db.execute(f"SELECT min(date), max(date) FROM docs d WHERE {where}", args).fetchone()
        return {"speakers": [{"key": r["speaker_key"], "name": r["name"], "party": r["party"], "n": r["n"]} for r in speakers],
                "topics": [{"id": r["topic_id"], "label": r["label"], "n": r["n"]} for r in topics],
                "verdicts": {r["verdict"]: r["n"] for r in verdicts},
                "kinds": {r["kind"]: r["n"] for r in kinds},
                "sittings": [{"session": r["session"], "date": r["date"], "title": r["title"], "n": r["n"]} for r in sittings],
                "dates": {"from": dates[0], "to": dates[1]}}

    def stats(self) -> dict:
        with self.lock:
            kinds = dict(self.db.execute("SELECT kind, count(*) FROM docs GROUP BY kind").fetchall())
            n_sittings = self.db.execute("SELECT count(*) FROM sittings").fetchone()[0]
            people = self.db.execute("SELECT count(DISTINCT speaker_key) FROM docs WHERE speaker_key != 'unknown'").fetchone()[0]
        return {"sittings": n_sittings, "docs": sum(kinds.values()), "by_kind": kinds, "people": people}

    def close(self) -> None:
        self.db.close()


def _short(text: str, n: int = 220) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"
