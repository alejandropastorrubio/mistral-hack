"""SQLite store for the Spain law audit (§3.1): normalised graph, WAL, FTS5 with a LIKE fallback.

The §3.1 tables and columns are created exactly as specified so every stage can share the file. Stage 1 adds
four support tables that do not alter the specified ones:

* ``norma_analisis``   raw /analisis payload per norm (lets relacion/materia be re-derived without refetching);
* ``norma_diario``     S10 ``xml.php`` fields (``estatus_legislativo``, ``url_pdf_*`` relative paths, R11);
* ``relacion_codigo``  the S8 relation-code dictionary (R9: loaded at build, never hard-coded alone);
* ``ingest_error``     per-norm sweep/texts failures, so a long sweep continues and reports what failed.

Stages 3–7 add two more (see ``ledger`` and ``novelty``):

* ``finding_record``   append-only finding records per run, lane, item, stage and attempt (the §3.1 ``finding``
                       row is keyed by the stable finding_id and only holds the latest record across runs);
* ``corrigenda_cache`` successful S9 sumario / per-item S3 responses of the Stage 6 corrigenda sweep.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config

log = logging.getLogger(__name__)

__all__ = ["SCHEMA_SQL", "Store", "connect", "norma_row_from_list", "titulo_norm"]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS norma (
  identificador TEXT PRIMARY KEY,
  fecha_actualizacion TEXT,
  fecha_actualizacion_ymd TEXT,
  fecha_disposicion TEXT, fecha_publicacion TEXT, fecha_vigencia TEXT,
  numero_oficial TEXT,
  titulo TEXT, diario TEXT, diario_numero TEXT,
  ambito_codigo TEXT, ambito_texto TEXT,
  departamento_codigo TEXT, departamento_texto TEXT,
  rango_codigo TEXT, rango_texto TEXT,
  vigencia_agotada TEXT CHECK (vigencia_agotada IN ('S','N')),
  estado_consolidacion_codigo TEXT, estado_consolidacion_texto TEXT,
  url_eli TEXT, url_html_consolidada TEXT,
  estatus_derogacion TEXT CHECK (estatus_derogacion IN ('S','N')),
  estatus_anulacion  TEXT CHECK (estatus_anulacion  IN ('S','N')),
  list_json TEXT NOT NULL, metadatos_json TEXT, fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS materia   (identificador TEXT, materia_json TEXT);
CREATE TABLE IF NOT EXISTS relacion  (
  identificador TEXT NOT NULL, direction TEXT CHECK (direction IN ('anterior','posterior')),
  id_norma TEXT NOT NULL,
  relacion_codigo TEXT NOT NULL, relacion_texto TEXT, texto TEXT,
  scope_json TEXT,
  por_resolucion INT
);
CREATE TABLE IF NOT EXISTS bloque (
  identificador TEXT, id_bloque TEXT, ordinal INTEGER, titulo TEXT,
  titulo_norm TEXT,
  parent_heading TEXT,
  fecha_actualizacion TEXT,
  fecha_caducidad TEXT,
  url TEXT, PRIMARY KEY (identificador, id_bloque)
);
CREATE TABLE IF NOT EXISTS version (
  identificador TEXT, id_bloque TEXT,
  seq INTEGER NOT NULL,
  id_norma TEXT, fecha_publicacion TEXT,
  fecha_vigencia TEXT,
  tipo TEXT,
  raw_xml TEXT NOT NULL,
  text TEXT NOT NULL,
  notas TEXT,
  text_sha256 TEXT NOT NULL,
  PRIMARY KEY (identificador, id_bloque, seq)
);
CREATE VIEW IF NOT EXISTS version_en_vigor_hoy AS
  SELECT v.* FROM version v JOIN bloque b USING (identificador, id_bloque)
  WHERE v.fecha_vigencia IS NOT NULL AND v.fecha_vigencia <= strftime('%Y%m%d','now')
    AND (b.fecha_caducidad IS NULL OR b.fecha_caducidad > strftime('%Y%m%d','now'))
    AND NOT EXISTS (SELECT 1 FROM version w
                    WHERE w.identificador = v.identificador AND w.id_bloque = v.id_bloque
                      AND w.fecha_vigencia IS NOT NULL AND w.fecha_vigencia <= strftime('%Y%m%d','now')
                      AND (w.fecha_vigencia, w.fecha_publicacion, w.seq)
                        > (v.fecha_vigencia, v.fecha_publicacion, v.seq));
CREATE TABLE IF NOT EXISTS xref (
  src_identificador TEXT, src_bloque TEXT, src_seq INT, span TEXT, char_start INT, char_end INT,
  tgt_identificador TEXT, tgt_bloque TEXT, tgt_apartado TEXT,
  resolution TEXT
);
CREATE TABLE IF NOT EXISTS external_doc (
  doc_id TEXT PRIMARY KEY, lane TEXT, source TEXT, url TEXT, lang TEXT, fetched_at TEXT,
  segment_id TEXT, text TEXT, attribution TEXT, escape_depth INT);
CREATE TABLE IF NOT EXISTS flag    (flag_id TEXT PRIMARY KEY, lane TEXT, detector TEXT, tier TEXT, payload_json TEXT);
CREATE TABLE IF NOT EXISTS finding (finding_id TEXT PRIMARY KEY, lane TEXT, stage INT, status TEXT, finding_json TEXT);
CREATE TABLE IF NOT EXISTS stage_event (
  run_id TEXT NOT NULL,
  attempt INT NOT NULL DEFAULT 1,
  lane TEXT NOT NULL CHECK (lane IN ('statute','detector','bill')),
  stage INT NOT NULL CHECK (stage BETWEEN 2 AND 7),
  item_id TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK (outcome IN ('survived','discarded','confirmed','rejected','possibly_fixed')),
  reason TEXT, reviewer TEXT,
  model TEXT, input_tokens INT, output_tokens INT, cost_usd REAL, at TEXT,
  CHECK ((stage = 7) = (outcome IN ('confirmed','rejected'))),
  PRIMARY KEY (run_id, attempt, lane, stage, item_id));
CREATE TABLE IF NOT EXISTS snapshot (run_id TEXT PRIMARY KEY, started_at TEXT, corpus_count INT, list_sha256 TEXT,
  flagship_blocks INT, flagship_expired_blocks INT);

-- Stage 1 support tables (do not alter the §3.1 tables above)
CREATE TABLE IF NOT EXISTS norma_analisis (
  identificador TEXT PRIMARY KEY, analisis_json TEXT NOT NULL, fetched_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS norma_diario (
  identificador TEXT PRIMARY KEY, estatus_legislativo TEXT, fecha_derogacion TEXT, judicialmente_anulada TEXT,
  url_pdf TEXT, url_pdf_catalan TEXT, url_pdf_euskera TEXT, url_pdf_gallego TEXT, url_pdf_valenciano TEXT,
  fields_json TEXT NOT NULL, fetched_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS relacion_codigo (
  direction TEXT NOT NULL CHECK (direction IN ('anterior','posterior')), codigo TEXT NOT NULL, texto TEXT,
  entry_json TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (direction, codigo));
CREATE TABLE IF NOT EXISTS ingest_error (
  run_id TEXT, step TEXT NOT NULL, identificador TEXT, error TEXT NOT NULL, at TEXT NOT NULL);

-- Stages 3–7 support tables (do not alter the §3.1 tables above). The §3.1 ``finding`` row is keyed by the stable
-- finding_id, so a later run that re-finds the same defect overwrites it: it is only the latest view. Every saved
-- record is also appended here, scoped to its run, lane, item, stage and attempt, and never changed or deleted.
-- A stage 7 row is the record the lawyer signed for (``review_json``: the signed CSV's digest and provenance).
CREATE TABLE IF NOT EXISTS finding_record (
  record_id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL, lane TEXT NOT NULL, item_id TEXT NOT NULL,
  stage INT NOT NULL CHECK (stage BETWEEN 2 AND 7), attempt INT NOT NULL, status TEXT NOT NULL,
  finding_id TEXT NOT NULL, item_key TEXT,
  finding_json TEXT NOT NULL, record_sha256 TEXT NOT NULL,
  review_json TEXT,
  origin TEXT NOT NULL CHECK (origin IN ('saved','legacy')),
  saved_at TEXT NOT NULL,
  CHECK (stage < 7 OR status IN ('confirmed','rejected')));
CREATE UNIQUE INDEX IF NOT EXISTS finding_record_reviewed ON finding_record(run_id, lane, item_id, attempt)
  WHERE stage = 7;
CREATE INDEX IF NOT EXISTS finding_record_by_item ON finding_record(run_id, item_id, record_id);
CREATE INDEX IF NOT EXISTS finding_record_by_key ON finding_record(item_key);
CREATE TRIGGER IF NOT EXISTS finding_record_no_update BEFORE UPDATE ON finding_record
  BEGIN SELECT RAISE(ABORT, 'finding_record is append-only'); END;
CREATE TRIGGER IF NOT EXISTS finding_record_no_delete BEFORE DELETE ON finding_record
  BEGIN SELECT RAISE(ABORT, 'finding_record is append-only'); END;
-- Stage 6 corrigenda sweep (S9 + S3 per item): past BOE issues and the analyses of their items do not change, so
-- successful (200/404) responses are cached across resumed runs. Failures are never cached.
CREATE TABLE IF NOT EXISTS corrigenda_cache (
  kind TEXT NOT NULL CHECK (kind IN ('sumario','analisis')), key TEXT NOT NULL,
  status INT NOT NULL, body BLOB NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (kind, key));

CREATE INDEX IF NOT EXISTS relacion_by_norma ON relacion(identificador, direction);
CREATE INDEX IF NOT EXISTS relacion_by_target ON relacion(id_norma);
CREATE INDEX IF NOT EXISTS relacion_by_code ON relacion(relacion_codigo);
CREATE INDEX IF NOT EXISTS materia_by_norma ON materia(identificador);
CREATE INDEX IF NOT EXISTS bloque_by_titulo ON bloque(identificador, titulo_norm);
CREATE INDEX IF NOT EXISTS norma_by_numero ON norma(numero_oficial);
CREATE INDEX IF NOT EXISTS xref_by_src ON xref(src_identificador, src_bloque, src_seq);
CREATE INDEX IF NOT EXISTS external_doc_by_source ON external_doc(source);
"""

_FTS_SQL = """CREATE VIRTUAL TABLE IF NOT EXISTS version_fts USING fts5(
  identificador UNINDEXED, id_bloque UNINDEXED, seq UNINDEXED, text,
  tokenize = 'unicode61 remove_diacritics 2')"""
_FTS_FALLBACK_SQL = """CREATE TABLE IF NOT EXISTS version_fts (
  identificador TEXT, id_bloque TEXT, seq INTEGER, text TEXT)"""

# The in-force rule (R7) with D bound by the caller instead of date('now').
IN_FORCE_SQL = """
SELECT v.* FROM version v JOIN bloque b USING (identificador, id_bloque)
WHERE v.fecha_vigencia IS NOT NULL AND v.fecha_vigencia <= :d
  AND (b.fecha_caducidad IS NULL OR b.fecha_caducidad > :d)
  AND NOT EXISTS (SELECT 1 FROM version w
                  WHERE w.identificador = v.identificador AND w.id_bloque = v.id_bloque
                    AND w.fecha_vigencia IS NOT NULL AND w.fecha_vigencia <= :d
                    AND (w.fecha_vigencia, COALESCE(w.fecha_publicacion, ''), w.seq)
                      > (v.fecha_vigencia, COALESCE(v.fecha_publicacion, ''), v.seq))
"""

_LIST_SCALARS = ("fecha_disposicion", "fecha_publicacion", "fecha_vigencia", "numero_oficial", "titulo", "diario",
                 "diario_numero", "url_eli", "url_html_consolidada")
_LIST_PAIRS = ("ambito", "departamento", "rango", "estado_consolidacion")
_NORMA_LIST_COLUMNS = (
    "identificador", "fecha_actualizacion", "fecha_actualizacion_ymd", *_LIST_SCALARS,
    "ambito_codigo", "ambito_texto", "departamento_codigo", "departamento_texto", "rango_codigo", "rango_texto",
    "vigencia_agotada", "estado_consolidacion_codigo", "estado_consolidacion_texto", "list_json", "fetched_at",
)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return _dumps(value)
    text = str(value).strip()
    return text or None


def _sn(value: Any) -> str | None:
    """Map BOE "S"/"N" flags (and booleans) onto the CHECK-constrained 'S'/'N'; anything else is NULL."""
    if value is True:
        return "S"
    if value is False:
        return "N"
    text = str(value or "").strip().upper()
    return text if text in ("S", "N") else None


def _pair(value: Any) -> tuple[str | None, str | None]:
    if isinstance(value, dict):
        return _str_or_none(value.get("codigo")), _str_or_none(value.get("texto"))
    return None, _str_or_none(value)


def titulo_norm(titulo: str | None) -> str | None:
    """R6: whitespace-trimmed (runs collapsed) and casefolded, so ``"Artículo 249 quater "`` matches."""
    if titulo is None:
        return None
    return " ".join(titulo.split()).casefold()


def norma_row_from_list(row: Mapping[str, Any], fetched_at: str) -> dict[str, Any]:
    """Map one S1 list row (or an S2 metadatos object) onto the ``norma`` list columns (R5, verbatim names)."""
    from .boe_client import ymd

    out: dict[str, Any] = {
        "identificador": _str_or_none(row.get("identificador")),
        "fecha_actualizacion": _str_or_none(row.get("fecha_actualizacion")),
        "fecha_actualizacion_ymd": ymd(row.get("fecha_actualizacion")),
        "vigencia_agotada": _sn(row.get("vigencia_agotada")),
        "list_json": _dumps(dict(row)),
        "fetched_at": fetched_at,
    }
    for name in _LIST_SCALARS:
        out[name] = _str_or_none(row.get(name))
    for name in _LIST_PAIRS:
        out[f"{name}_codigo"], out[f"{name}_texto"] = _pair(row.get(name))
    if not out["identificador"]:
        raise ValueError(f"list row without identificador: {row!r}")
    return out


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open the audit database (WAL on files) without creating the schema; most callers want ``Store``."""
    path = config.DB_PATH if path is None else path
    if str(path) == ":memory:":
        conn = sqlite3.connect(":memory:", check_same_thread=False)
    else:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), check_same_thread=False)
        with contextlib.suppress(sqlite3.DatabaseError):
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    return conn


class Store:
    """The audit database. Thread-safe for simple use (one RLock); every write method is one transaction."""

    def __init__(self, path: Path | str | None = None):
        self.path = config.DB_PATH if path is None else path
        self.conn = connect(self.path)
        self._lock = threading.RLock()
        self.fts = False
        self._create_schema()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self.conn:
            yield self.conn

    def _create_schema(self) -> None:
        with self.transaction() as db:
            db.executescript(SCHEMA_SQL)
            existing = db.execute("SELECT sql FROM sqlite_master WHERE name='version_fts'").fetchone()
            if existing is not None:
                self.fts = "fts5" in (existing["sql"] or "").lower()
                return
            try:
                db.execute(_FTS_SQL)
                self.fts = True
            except sqlite3.OperationalError as error:
                log.info("FTS5 unavailable, version search falls back to LIKE: %s", error)
                db.execute(_FTS_FALLBACK_SQL)

    # -- norma (S1, S2) ------------------------------------------------------------------------------------------
    def upsert_norma_list_rows(self, rows: Iterable[Mapping[str, Any]], fetched_at: str | None = None) -> int:
        """Insert or update the list columns; metadatos-derived columns are kept. Returns the row count."""
        fetched_at = fetched_at or now_iso()
        cols = _NORMA_LIST_COLUMNS
        updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c != "identificador")
        sql = (f"INSERT INTO norma ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)}) "
               f"ON CONFLICT(identificador) DO UPDATE SET {updates}")
        n = 0
        with self.transaction() as db:
            for row in rows:
                db.execute(sql, norma_row_from_list(row, fetched_at))
                n += 1
        return n

    def set_metadatos(self, identificador: str, metadatos: Mapping[str, Any], fetched_at: str | None = None) -> None:
        """Store S2. ``estatus_derogacion``/``estatus_anulacion`` exist only here (R5). A norm absent from the list
        is inserted from the metadatos object itself (its fields use the same verbatim names)."""
        fetched_at = fetched_at or now_iso()
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM norma WHERE identificador=?", (identificador,)).fetchone() is None:
                base = dict(metadatos)
                base.setdefault("identificador", identificador)
                row = norma_row_from_list(base, fetched_at)
                db.execute(f"INSERT INTO norma ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                           tuple(row.values()))
            db.execute("UPDATE norma SET estatus_derogacion=?, estatus_anulacion=?, metadatos_json=? "
                       "WHERE identificador=?",
                       (_sn(metadatos.get("estatus_derogacion")), _sn(metadatos.get("estatus_anulacion")),
                        _dumps(dict(metadatos)), identificador))

    def norma(self, identificador: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM norma WHERE identificador=?", (identificador,)).fetchone()

    def norma_ids(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT identificador FROM norma ORDER BY identificador")]

    # -- /analisis (S3) ------------------------------------------------------------------------------------------
    def replace_analisis(self, identificador: str, analisis: Mapping[str, Any], relaciones: Sequence[Mapping],
                         materias: Sequence[Any], fetched_at: str | None = None) -> None:
        fetched_at = fetched_at or now_iso()
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO norma_analisis VALUES (?,?,?)",
                       (identificador, _dumps(dict(analisis)), fetched_at))
            db.execute("DELETE FROM relacion WHERE identificador=?", (identificador,))
            db.execute("DELETE FROM materia WHERE identificador=?", (identificador,))
            db.executemany(
                "INSERT INTO relacion (identificador, direction, id_norma, relacion_codigo, relacion_texto, texto, "
                "scope_json, por_resolucion) VALUES (?,?,?,?,?,?,?,?)",
                [(identificador, r["direction"], r["id_norma"], r["relacion_codigo"], r.get("relacion_texto"),
                  r.get("texto"), _dumps(list(r.get("scope") or [])), int(bool(r.get("por_resolucion"))))
                 for r in relaciones])
            db.executemany("INSERT INTO materia VALUES (?,?)", [(identificador, _dumps(m)) for m in materias])

    def relaciones(self, identificador: str | None = None, codigo: str | None = None) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM relacion WHERE 1=1", []
        if identificador is not None:
            sql += " AND identificador=?"
            args.append(identificador)
        if codigo is not None:
            sql += " AND relacion_codigo=?"
            args.append(codigo)
        return self.conn.execute(sql + " ORDER BY rowid", args).fetchall()

    # -- S8 dictionary -------------------------------------------------------------------------------------------
    def replace_relation_codes(self, direction: str, entries: Sequence[Mapping[str, Any]],
                               fetched_at: str | None = None) -> None:
        fetched_at = fetched_at or now_iso()
        with self.transaction() as db:
            db.execute("DELETE FROM relacion_codigo WHERE direction=?", (direction,))
            db.executemany("INSERT OR REPLACE INTO relacion_codigo VALUES (?,?,?,?,?)",
                           [(direction, e["codigo"], e.get("texto"), _dumps(e.get("entry", e)), fetched_at)
                            for e in entries])

    def relation_codes(self, direction: str | None = None) -> list[sqlite3.Row]:
        if direction is None:
            return self.conn.execute("SELECT * FROM relacion_codigo ORDER BY direction, codigo").fetchall()
        return self.conn.execute("SELECT * FROM relacion_codigo WHERE direction=? ORDER BY codigo",
                                 (direction,)).fetchall()

    # -- S10 -----------------------------------------------------------------------------------------------------
    def set_diario(self, identificador: str, fields: Mapping[str, Any], fetched_at: str | None = None) -> None:
        fetched_at = fetched_at or now_iso()
        keys = ("estatus_legislativo", "fecha_derogacion", "judicialmente_anulada", "url_pdf", "url_pdf_catalan",
                "url_pdf_euskera", "url_pdf_gallego", "url_pdf_valenciano")
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO norma_diario VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (identificador, *(fields.get(k) for k in keys), _dumps(dict(fields)), fetched_at))

    # -- texts (S4 + S5) -----------------------------------------------------------------------------------------
    def replace_texto(self, identificador: str, bloques: Sequence[Mapping[str, Any]],
                      versions: Sequence[Mapping[str, Any]]) -> None:
        """Replace every bloque/version (and FTS row) of one norm in a single transaction.

        ``bloques``: dicts with the ``bloque`` columns (minus identificador). ``versions``: dicts with the
        ``version`` columns (minus identificador).
        """
        with self.transaction() as db:
            db.execute("DELETE FROM version_fts WHERE identificador=?", (identificador,))
            db.execute("DELETE FROM version WHERE identificador=?", (identificador,))
            db.execute("DELETE FROM bloque WHERE identificador=?", (identificador,))
            db.executemany(
                "INSERT INTO bloque (identificador, id_bloque, ordinal, titulo, titulo_norm, parent_heading, "
                "fecha_actualizacion, fecha_caducidad, url) VALUES (?,?,?,?,?,?,?,?,?)",
                [(identificador, b["id_bloque"], b.get("ordinal"), b.get("titulo"), titulo_norm(b.get("titulo")),
                  b.get("parent_heading"), b.get("fecha_actualizacion"), b.get("fecha_caducidad"), b.get("url"))
                 for b in bloques])
            rows = [(identificador, v["id_bloque"], v["seq"], v.get("id_norma"), v.get("fecha_publicacion"),
                     v.get("fecha_vigencia"), v.get("tipo"), v["raw_xml"], v["text"], v.get("notas"),
                     v["text_sha256"]) for v in versions]
            db.executemany("INSERT INTO version VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
            db.executemany("INSERT INTO version_fts (identificador, id_bloque, seq, text) VALUES (?,?,?,?)",
                           [(r[0], r[1], r[2], r[8]) for r in rows])

    def bloques(self, identificador: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM bloque WHERE identificador=? ORDER BY ordinal",
                                 (identificador,)).fetchall()

    def versions(self, identificador: str, id_bloque: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM version WHERE identificador=? AND id_bloque=? ORDER BY seq",
                                 (identificador, id_bloque)).fetchall()

    def versions_in_force(self, on: str, identificador: str | None = None,
                          id_bloque: str | None = None) -> list[sqlite3.Row]:
        """R7 in-force versions on ``on`` (YYYYMMDD): one per block at most; expired blocks excluded."""
        sql = f"SELECT * FROM ({IN_FORCE_SQL}) WHERE 1=1"
        args: dict[str, Any] = {"d": on}
        if identificador is not None:
            sql += " AND identificador=:i"
            args["i"] = identificador
        if id_bloque is not None:
            sql += " AND id_bloque=:b"
            args["b"] = id_bloque
        return self.conn.execute(sql + " ORDER BY identificador, id_bloque", args).fetchall()

    def version_in_force(self, identificador: str, id_bloque: str, on: str) -> sqlite3.Row | None:
        rows = self.versions_in_force(on, identificador, id_bloque)
        return rows[0] if rows else None

    def search_text(self, query: str, limit: int = 20) -> list[sqlite3.Row]:
        """Full-text search over version text (FTS5 MATCH, or a diacritic-sensitive LIKE fallback)."""
        if self.fts:
            terms = " ".join('"' + t.replace('"', '""') + '"' for t in query.split())
            if not terms:
                return []
            return self.conn.execute(
                "SELECT identificador, id_bloque, seq, text FROM version_fts WHERE version_fts MATCH ? LIMIT ?",
                (terms, limit)).fetchall()
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        return self.conn.execute(
            "SELECT identificador, id_bloque, seq, text FROM version_fts WHERE text LIKE ? ESCAPE '\\' LIMIT ?",
            (pattern, limit)).fetchall()

    # -- external docs (AEAT) ------------------------------------------------------------------------------------
    def replace_external_docs(self, source: str, rows: Sequence[Mapping[str, Any]]) -> None:
        cols = ("doc_id", "lane", "source", "url", "lang", "fetched_at", "segment_id", "text", "attribution",
                "escape_depth")
        with self.transaction() as db:
            db.execute("DELETE FROM external_doc WHERE source=?", (source,))
            db.executemany(f"INSERT OR REPLACE INTO external_doc ({', '.join(cols)}) VALUES ({', '.join('?' * 10)})",
                           [tuple(r.get(c) for c in cols) for r in rows])

    def external_docs(self, source: str | None = None) -> list[sqlite3.Row]:
        if source is None:
            return self.conn.execute("SELECT * FROM external_doc ORDER BY rowid").fetchall()
        return self.conn.execute("SELECT * FROM external_doc WHERE source=? ORDER BY rowid", (source,)).fetchall()

    # -- snapshot and errors -------------------------------------------------------------------------------------
    def write_snapshot(self, run_id: str, *, started_at: str, corpus_count: int | None = None,
                       list_sha256: str | None = None) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO snapshot (run_id, started_at, corpus_count, list_sha256) VALUES (?,?,?,?) "
                       "ON CONFLICT(run_id) DO UPDATE SET started_at=excluded.started_at, "
                       "corpus_count=excluded.corpus_count, list_sha256=excluded.list_sha256",
                       (run_id, started_at, corpus_count, list_sha256))

    def set_snapshot_blocks(self, run_id: str, flagship_blocks: int, flagship_expired_blocks: int) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO snapshot (run_id, started_at) VALUES (?,?) ON CONFLICT(run_id) DO NOTHING",
                       (run_id, now_iso()))
            db.execute("UPDATE snapshot SET flagship_blocks=?, flagship_expired_blocks=? WHERE run_id=?",
                       (flagship_blocks, flagship_expired_blocks, run_id))

    def latest_snapshot(self) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM snapshot ORDER BY started_at DESC, rowid DESC LIMIT 1").fetchone()

    def record_error(self, step: str, identificador: str | None, error: str, run_id: str | None = None) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO ingest_error VALUES (?,?,?,?,?)", (run_id, step, identificador, error, now_iso()))

    def count(self, table: str) -> int:
        if not table.replace("_", "").isalnum():
            raise ValueError(f"bad table name {table!r}")
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
