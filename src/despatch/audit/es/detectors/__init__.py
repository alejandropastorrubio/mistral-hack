"""Stage 2: the deterministic detector families (plan §3.3). No LLM runs here.

Entry points
------------
``run(conn, as_of, *, codes=None, run_id=None, options=None) -> list[Flag]``
    Runs the active v1 detectors (or ``codes``) on the §3.1 tables for audit date ``as_of`` (``YYYYMMDD``) and
    returns the flags in a deterministic order. Every flag has a stable ``flag_id`` and a ``payload()`` in the
    ``packages.py`` contract: ``source`` / ``targets`` / ``external`` / ``defective`` / ``spans`` (character
    offsets into the in-force text or the manual section) / ``evidence`` (machine-readable). With ``run_id`` it
    also records, after every requested detector finished, the ``coverage`` rows for the text detectors (below).

``triage(flags, *, p2_cap=150, lane_capacity=None) -> list[Triage]``
    Tier semantics: P1 always survives; P2 survives up to ``p2_cap`` per detector, ranked by flagship weight then
    recency; P3 survives only while its lane has Stage 3 capacity left (default: the §5.1 planning volumes),
    otherwise ``discarded/tier_cap``. Duplicate flags (same source span, same target) are ``discarded/duplicate``.

``run_stage2(conn, as_of, run_id, ...) -> Stage2Result``
    ``run`` + ``triage`` + ``persist``: writes the ``flag`` rows and the stage 2 ``stage_event`` rows, so
    ``in == survived + discarded`` holds by construction for every lane.

Coverage (Negative Findings, §3.7)
----------------------------------
``coverage(run_id, detector, identificador, checked_at)`` lists which text detector actually read which
explicitly ingested flagship text. Rows are written only for detectors in ``COVERAGE_DETECTORS`` that completed,
only for norms the detector inspected (``Context.inspected``), and only for identificadores in
``options["coverage_scope"]`` (default: the 20 flagship IDs) that have ``bloque`` rows. Metadata sweeps,
uninspected norms and detectors that had nothing to check (e.g. ``TEXT-ORG`` without a ministry dictionary)
never produce a row.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Iterable

from ._base import FLAGSHIP_IDS, Context, Flag, now_iso
from .graph import DETECTORS as _GRAPH
from .guia import DETECTORS as _GUIA
from .mand import DETECTORS as _MAND
from .ref import DETECTORS as _REF
from .text import DETECTORS as _TEXT


@dataclass(frozen=True)
class DetectorSpec:
    code: str
    family: str
    lane: str
    tier: str
    phase: str  # "mvp" | "week2"
    fn: object | None = None

    @property
    def active(self) -> bool:
        return self.phase == "mvp" and self.fn is not None


_SPECS = [
    ("REF-NULL", "REF", "statute", "P1"), ("REF-DER", "REF", "statute", "P1"),
    ("REF-EXT", "REF", "statute", "P2"), ("REF-STALE", "REF", "statute", "P2"),
    ("GRAPH-DEROG", "GRAPH", "detector", "P2"), ("GRAPH-TC", "GRAPH", "detector", "P3"),
    ("GRAPH-STATE", "GRAPH", "detector", "P3"), ("GRAPH-RDL", "GRAPH", "detector", "P2"),
    ("MAND-OVERDUE", "MAND", "detector", "P1"), ("MAND-REGL", "MAND", "detector", "P3"),
    ("TEXT-DUP", "TEXT", "statute", "P3"), ("TEXT-NUM", "TEXT", "statute", "P3"),
    ("TEXT-DATE", "TEXT", "statute", "P3"), ("TEXT-PTA", "TEXT", "statute", "P2"),
    ("TEXT-ORG", "TEXT", "statute", "P2"),
    ("GUIA-NUM", "GUIA", "statute", "P1"), ("GUIA-REF", "GUIA", "statute", "P2"),
    ("GUIA-PAIR", "GUIA", "statute", "P2"),
]
_FNS = {**_REF, **_GRAPH, **_MAND, **_TEXT, **_GUIA}

REGISTRY: dict[str, DetectorSpec] = {code: DetectorSpec(code, fam, lane, tier, "mvp", _FNS[code]) for code, fam, lane, tier in _SPECS}
# Week 2 (registered, not active): REF-AMEND (bill lane, P1) and F6 LANG (P1 for DOGC, P2 otherwise).
REGISTRY["REF-AMEND"] = DetectorSpec("REF-AMEND", "REF", "bill", "P1", "week2")
for _code in ("LANG-NUM", "LANG-NEG", "LANG-REF", "LANG-MISS"):
    REGISTRY[_code] = DetectorSpec(_code, "LANG", "statute", "P1", "week2")

ACTIVE_CODES: tuple[str, ...] = tuple(code for code, *_ in _SPECS)
COVERAGE_DETECTORS = frozenset({
    "REF-NULL", "REF-DER", "REF-EXT", "REF-STALE", "MAND-OVERDUE", "MAND-REGL",
    "TEXT-DUP", "TEXT-NUM", "TEXT-DATE", "TEXT-PTA", "TEXT-ORG",
})
P2_CAP = 150
LANE_CAPACITY = {"statute": 750, "detector": 500, "bill": 150}  # §5.1 Stage 2 → 3 planning volumes
_TIER_ORDER = {"P1": 0, "P2": 1, "P3": 2}

COVERAGE_SQL = """CREATE TABLE IF NOT EXISTS coverage (
  run_id TEXT NOT NULL, detector TEXT NOT NULL, identificador TEXT NOT NULL, checked_at TEXT NOT NULL,
  PRIMARY KEY (run_id, detector, identificador))"""


class DetectorError(RuntimeError):
    pass


def run(conn: sqlite3.Connection, as_of: str, *, codes: Iterable[str] | None = None, run_id: str | None = None,
        options: dict | None = None, context: Context | None = None, checked_at: str | None = None) -> list[Flag]:
    """Run detectors and return their flags (deterministic order, unique ``flag_id``)."""
    wanted = list(codes) if codes is not None else list(ACTIVE_CODES)
    for code in wanted:
        spec = REGISTRY.get(code)
        if spec is None or not spec.active:
            raise DetectorError(f"{code} is not an active v1 detector")
    ctx = context or Context(conn, as_of, options)
    flags: list[Flag] = []
    seen: set[str] = set()
    for code in wanted:
        for flag in REGISTRY[code].fn(ctx):
            if flag.flag_id in seen:
                continue
            seen.add(flag.flag_id)
            flags.append(flag)
    if run_id:
        record_coverage(conn, run_id, ctx, [c for c in wanted if c in COVERAGE_DETECTORS], checked_at=checked_at)
    return flags


def record_coverage(conn: sqlite3.Connection, run_id: str, ctx: Context, codes: Iterable[str], *,
                    checked_at: str | None = None) -> int:
    scope = set(ctx.options.get("coverage_scope") or FLAGSHIP_IDS)
    ingested = {r[0] for r in conn.execute("SELECT DISTINCT identificador FROM bloque")}
    at = checked_at or now_iso()
    rows = sorted((run_id, code, ident, at) for code in codes
                  for ident in ctx.inspected.get(code, ()) if ident in scope and ident in ingested)
    with conn:
        conn.execute(COVERAGE_SQL)
        conn.executemany("INSERT OR REPLACE INTO coverage (run_id, detector, identificador, checked_at) VALUES (?,?,?,?)", rows)
    return len(rows)


@dataclass(frozen=True)
class Triage:
    flag_id: str
    lane: str
    detector: str
    tier: str
    outcome: str  # survived | discarded
    reason: str | None  # None | duplicate | tier_cap

    def ledger_row(self) -> tuple[str, str, str, str | None]:
        return (self.flag_id, self.lane, self.outcome, self.reason)


def _rank_key(f: Flag) -> tuple:
    # flagship first, then most recent; flag_id breaks ties deterministically
    return (0 if f.flagship else 1, _neg(f.rank_date or ""), f.flag_id)


def _neg(s: str) -> str:
    return "".join(chr(0x10FFFF - ord(c)) for c in s)


def triage(flags: Iterable[Flag], *, p2_cap: int = P2_CAP, lane_capacity: dict[str, int] | None = None) -> list[Triage]:
    """Stage 2 triage. Returns exactly one outcome per input flag (``in == survived + discarded``)."""
    flags = list(flags)
    capacity = dict(LANE_CAPACITY if lane_capacity is None else lane_capacity)
    order = sorted(flags, key=lambda f: (_TIER_ORDER[f.tier], *_rank_key(f)))
    outcome: dict[str, tuple[str, str | None]] = {}
    kept_keys: set[tuple] = set()
    per_code: dict[str, int] = {}
    survivors: dict[str, int] = {}
    for f in order:
        if f.dedup in kept_keys:
            outcome[f.flag_id] = ("discarded", "duplicate")
            continue
        kept_keys.add(f.dedup)
        if f.tier == "P1":
            ok = True
        elif f.tier == "P2":
            ok = per_code.get(f.detector, 0) < p2_cap
        else:
            ok = survivors.get(f.lane, 0) < capacity.get(f.lane, 0)
        if ok:
            per_code[f.detector] = per_code.get(f.detector, 0) + 1
            survivors[f.lane] = survivors.get(f.lane, 0) + 1
            outcome[f.flag_id] = ("survived", None)
        else:
            outcome[f.flag_id] = ("discarded", "tier_cap")
    return [Triage(f.flag_id, f.lane, f.detector, f.tier, *outcome[f.flag_id]) for f in flags]


def persist_flags(conn: sqlite3.Connection, flags: Iterable[Flag]) -> int:
    rows = [f.row() for f in flags]
    with conn:
        conn.executemany("INSERT OR REPLACE INTO flag (flag_id, lane, detector, tier, payload_json) VALUES (?,?,?,?,?)", rows)
    return len(rows)


def persist_triage(conn: sqlite3.Connection, run_id: str, outcomes: Iterable[Triage]) -> int:
    rows = [t.ledger_row() for t in outcomes]
    try:
        from ..ledger import record_triage
    except ImportError:  # pragma: no cover - ledger is a sibling module
        record_triage = None
    if record_triage is not None:
        return record_triage(conn, run_id, rows)
    with conn:  # pragma: no cover
        conn.executemany(
            "INSERT INTO stage_event (run_id, attempt, lane, stage, item_id, outcome, reason, at) VALUES (?,1,?,2,?,?,?,?)",
            [(run_id, lane, item, out, reason, now_iso()) for item, lane, out, reason in rows])
    return len(rows)


@dataclass
class Stage2Result:
    flags: list[Flag]
    triage: list[Triage]

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for t in self.triage:
            c = out.setdefault(t.lane, {"in": 0, "survived": 0, "discarded": 0})
            c["in"] += 1
            c[t.outcome] += 1
        return out


def run_stage2(conn: sqlite3.Connection, as_of: str, run_id: str, *, codes: Iterable[str] | None = None,
               options: dict | None = None, p2_cap: int = P2_CAP, lane_capacity: dict[str, int] | None = None,
               checked_at: str | None = None) -> Stage2Result:
    flags = run(conn, as_of, codes=codes, run_id=run_id, options=options, checked_at=checked_at)
    outcomes = triage(flags, p2_cap=p2_cap, lane_capacity=lane_capacity)
    persist_flags(conn, flags)
    persist_triage(conn, run_id, outcomes)
    return Stage2Result(flags, outcomes)


__all__ = [
    "ACTIVE_CODES", "COVERAGE_DETECTORS", "COVERAGE_SQL", "Context", "DetectorError", "DetectorSpec", "FLAGSHIP_IDS",
    "Flag", "LANE_CAPACITY", "P2_CAP", "REGISTRY", "Stage2Result", "Triage", "persist_flags", "persist_triage",
    "record_coverage", "run", "run_stage2", "triage",
]
