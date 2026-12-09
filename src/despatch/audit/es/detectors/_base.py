"""Shared types and helpers for the Stage 2 detectors (§3.3). Stdlib only; reads the §3.1 tables."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Iterable

from .. import xrefs
from ..xrefs import Resolver, XrefRow, fold

# The 20 flagship statutes (plan §4.1). Used for P2 ranking ("flagship weight") and coverage scope.
FLAGSHIP_IDS: tuple[str, ...] = (
    "BOE-A-1978-31229", "BOE-A-1889-4763", "BOE-A-1995-25444", "BOE-A-2006-20764", "BOE-A-1992-28740",
    "BOE-A-2014-12328", "BOE-A-2003-23186", "BOE-A-2015-11430", "BOE-A-2015-11724", "BOE-A-2015-10565",
    "BOE-A-2015-10566", "BOE-A-2017-12902", "BOE-A-2023-12203", "BOE-A-2018-16673", "BOE-A-2000-323",
    "BOE-A-1882-6036", "BOE-A-2000-544", "BOE-A-2015-11722", "BOE-A-1994-26003", "BOE-A-2010-10544",
)

# R9 relation codes the detectors depend on (labels come from S8 at build; relations.py checks presence).
REPEAL_CODES = frozenset({"210", "211", "212", "214", "215", "216", "220", "231"})
REPEAL_NEVER_ALONE = frozenset({"213", "217"})  # en cuanto se oponga / tácitamente (T01)
STALE_CODES = frozenset({"270", "245", "272", "404", "406", "407", "408", "235"})
MAND_FULFIL_CODES = frozenset({"490", "440", "693", "420", "426", "427", "331", "270"})
# Codes that evidence development of a mandate. ``270`` (SE MODIFICA) is not among them: an amendment of the mandating
# norm fulfils nothing unless it is scoped to the mandate's own block (mand.py).
MAND_DEVELOP_CODES = MAND_FULFIL_CODES - {"270"}
REGL_FULFIL_CODES = frozenset({"490", "420", "426", "427"})
CODE_CONVALIDACION = "301"
CODE_TC = "470"
CODE_MODIFICA = "270"


@dataclass
class Flag:
    """One Stage 2 flag. ``payload()`` follows the contract documented in ``packages.py``.

    ``flag_id`` is stable across runs: a hash of the detector and the flag's identity (source block and
    character span, target, relation or sub-case) — never of the run, the date or a version ``seq``.
    """

    detector: str
    family: str
    lane: str
    tier: str
    source: dict | None
    targets: list[dict] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    spans: list[dict] = field(default_factory=list)
    external: dict | None = None
    defective: str | None = None
    identity: tuple = ()
    dedup: tuple = ()
    rank_identificador: str | None = None
    rank_date: str = ""
    flag_id: str = ""

    def __post_init__(self) -> None:
        if not self.flag_id:
            ident = json.dumps([self.detector, list(self.identity)], ensure_ascii=False, sort_keys=True, default=str)
            self.flag_id = f"{self.detector}-{hashlib.sha256(ident.encode('utf-8')).hexdigest()[:16]}"
        if not self.dedup:
            self.dedup = (self.detector, *self.identity)
        if self.defective is None:
            self.defective = "external" if self.external else ("source" if self.source and self.source.get("id_bloque") else "targets")

    @property
    def flagship(self) -> bool:
        return (self.rank_identificador or (self.source or {}).get("identificador")) in FLAGSHIP_IDS

    def payload(self) -> dict:
        out = {
            "detector": self.detector, "family": self.family, "lane": self.lane, "tier": self.tier,
            "source": self.source, "targets": self.targets, "defective": self.defective,
            "spans": self.spans, "evidence": self.evidence,
        }
        if self.external:
            out["external"] = self.external
        out["dedup_key"] = list(self.dedup)
        out["rank"] = {"flagship": self.flagship, "date": self.rank_date}
        return out

    def row(self) -> tuple[str, str, str, str, str]:
        return (self.flag_id, self.lane, self.detector, self.tier,
                json.dumps(self.payload(), ensure_ascii=False, sort_keys=True, default=str))


class Context:
    """Per-run caches shared by the detectors. ``inspected[code]`` records the norms a detector actually read."""

    def __init__(self, conn: sqlite3.Connection, as_of: str, options: dict | None = None):
        self.conn = conn
        self.as_of = as_of
        self.options = dict(options or {})
        self.resolver = Resolver(conn, as_of)
        self.inspected: dict[str, set[str]] = {}
        self._xrefs: list[XrefRow] | None = None
        self._versions: list[dict] | None = None
        self._relations: list[dict] | None = None
        self._norma: dict[str, dict | None] = {}

    def mark(self, code: str, identificadores: Iterable[str]) -> None:
        self.inspected.setdefault(code, set()).update(i for i in identificadores if i)

    def xrefs(self) -> list[XrefRow]:
        if self._xrefs is None:
            self._xrefs = xrefs.extract(self.conn, self.as_of, resolver=self.resolver)
        return self._xrefs

    def versions(self) -> list[dict]:
        """In-force versions on D of non-expired blocks (R7), with bloque columns."""
        if self._versions is None:
            self._versions = list(xrefs.in_force_versions(self.conn, self.as_of))
        return self._versions

    def norma(self, identificador: str | None) -> dict | None:
        if not identificador:
            return None
        if identificador not in self._norma:
            cur = self.conn.execute("SELECT * FROM norma WHERE identificador = ?", (identificador,))
            row = cur.fetchone()
            self._norma[identificador] = {d[0]: row[i] for i, d in enumerate(cur.description)} if row else None
        return self._norma[identificador]

    def relations(self) -> list[dict]:
        """Every ``relacion`` row with ``scope`` / ``por_resolucion`` filled (computed when NULL) and its edge."""
        if self._relations is None:
            cur = self.conn.execute(
                "SELECT rowid, identificador, direction, id_norma, relacion_codigo, relacion_texto, texto, scope_json, "
                "por_resolucion FROM relacion ORDER BY identificador, direction, id_norma, relacion_codigo, rowid")
            out = []
            for rowid, ident, direction, id_norma, codigo, rtexto, texto, scope_json, por_res in cur.fetchall():
                try:
                    scope = json.loads(scope_json) if scope_json is not None else None
                except ValueError:
                    scope = None
                if not scope:
                    # NULL, or an empty scope stored by an older grammar: re-derive it, so wording the grammar now
                    # reads as partial ("lo indicado", "la DA 3ª") is never taken for a whole-norm act
                    scope = xrefs.scope_from_texto(texto)
                actor, obj = (ident, id_norma) if direction == "anterior" else (id_norma, ident)
                out.append({
                    "identificador": ident, "direction": direction, "id_norma": id_norma,
                    "codigo": str(codigo), "relacion_texto": rtexto, "texto": texto or "", "scope": list(scope),
                    "por_resolucion": bool(por_res) if por_res is not None else xrefs.por_resolucion(texto),
                    "actor": actor, "object": obj,
                })
            self._relations = out
        return self._relations

    def relations_on(self, obj: str, codes: Iterable[str] | None = None) -> list[dict]:
        wanted = set(codes) if codes is not None else None
        return [r for r in self.relations() if r["object"] == obj and (wanted is None or r["codigo"] in wanted)]


# ---------------------------------------------------------------------------------------------
# Small helpers


def block_source(v: dict) -> dict:
    return {"identificador": v["identificador"], "id_bloque": v["id_bloque"]}


def block_span(v: dict, start: int, end: int) -> dict:
    return {"identificador": v["identificador"], "id_bloque": v["id_bloque"], "seq": v["seq"],
            "char_start": start, "char_end": end, "text": (v.get("text") or "")[start:end]}


def version_meta(v: dict | None) -> dict | None:
    if not v:
        return None
    return {k: v.get(k) for k in ("seq", "id_norma", "fecha_vigencia", "fecha_publicacion", "text_sha256")}


_SENT_SPLIT = re.compile(r"\n|(?<=[.;:])\s+(?=[A-ZÁÉÍÓÚÑ¿«\"(0-9])")


def sentences(text: str) -> list[tuple[int, int]]:
    """Sentence-ish spans (newline or ``.``/``;``/``:`` followed by a capital or digit)."""
    out, pos = [], 0
    for m in _SENT_SPLIT.finditer(text or ""):
        if m.start() > pos:
            out.append((pos, m.start()))
        pos = m.end()
    if pos < len(text or ""):
        out.append((pos, len(text)))
    return [(s, e) for s, e in out if text[s:e].strip()]


def sentence_at(text: str, pos: int) -> tuple[int, int]:
    for s, e in sentences(text):
        if s <= pos < e:
            return s, e
    return 0, len(text or "")


def norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


def parse_ymd(s: str | None) -> date | None:
    if not s or len(s) < 8 or not s[:8].isdigit():
        return None
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return None


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, min(d.day, day))
        except ValueError:
            continue
    raise ValueError(d)


def working_days_between(start: date, end: date) -> int:
    """Monday–Friday days strictly after ``start`` up to and including ``end`` (no holiday calendar)."""
    if end <= start:
        return 0
    days, n = (end - start).days, 0
    full, rem = divmod(days, 7)
    n = full * 5
    d = start + timedelta(days=full * 7)
    for _ in range(rem):
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


NUM_WORDS = {
    "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8,
    "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15, "dieciseis": 16,
    "diecisiete": 17, "dieciocho": 18, "diecinueve": 19, "veinte": 20, "veintiuno": 21, "veintiuna": 21,
    "veintidos": 22, "veintitres": 23, "veinticuatro": 24, "veinticinco": 25, "treinta": 30, "cuarenta": 40,
    "cuarenta y cinco": 45, "cincuenta": 50, "sesenta": 60, "noventa": 90, "cien": 100, "ciento veinte": 120,
    "ciento ochenta": 180, "trescientos sesenta y cinco": 365,
}
NUM_WORD_RE = r"(?:" + "|".join(sorted(NUM_WORDS, key=len, reverse=True)) + r")"


def number_value(token: str) -> Decimal | None:
    """Spanish number token to a Decimal (``1.500`` → 1500, ``0,5`` → 0.5, ``cinco`` → 5)."""
    t = fold(token.strip())
    if t in NUM_WORDS:
        return Decimal(NUM_WORDS[t])
    t = t.replace(" ", "")
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", t):
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+(?:,\d+)?", t):
        t = t.replace(",", ".")
    elif re.fullmatch(r"\d+\.\d{1,2}", t):
        pass
    else:
        return None
    try:
        return Decimal(t).normalize()
    except InvalidOperation:
        return None


def now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = [
    "CODE_CONVALIDACION", "CODE_MODIFICA", "CODE_TC", "Context", "FLAGSHIP_IDS", "Flag", "MAND_DEVELOP_CODES",
    "MAND_FULFIL_CODES",
    "NUM_WORDS", "NUM_WORD_RE", "REGL_FULFIL_CODES", "REPEAL_CODES", "REPEAL_NEVER_ALONE", "STALE_CODES",
    "add_months", "block_source", "block_span", "norm_ws", "now_iso", "number_value", "parse_ymd", "sentence_at",
    "sentences", "version_meta", "working_days_between", "ymd",
]
