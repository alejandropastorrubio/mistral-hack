"""Stage 6: corrigenda, pending bills, duplicate collapse, the final adversary and Negative Findings (§3.7).

Order inside the stage (each item still gets exactly one Stage 6 outcome):

1. Integrity: a record whose quotes no longer match its Stage 5 receipts is sent back to Stage 5 (a new
   attempt), never published.
2. Corrigenda sweep (S9): every publication day from the snapshot to the day before launch, normalised with
   ``as_list`` (R10). Every legislative item of every day is read through its ``/analisis`` ``anteriores``
   (titles are not evidence of what an item amends). A correction whose analysis corrects the finding's norm and
   names the defective article → ``discarded: already_corrected`` (T08). Any other correction or a modifying item
   that touches the norm → ``possibly_fixed`` (survives, flagged for the reviewer). Only Sundays' 404 is
   "no issue"; any transport error, unexpected 404 or exceeded bound leaves the items incomplete. Successful
   responses are cached in ``corrigenda_cache`` so a resumed run does not fetch them again.
3. Pending bills (Lane D, Week 2): a bill that amends the defective provision annotates the card; never discards.
4. Duplicates: one root cause, one finding. The key is ``evidence.root_cause`` when the detector sets it, else the
   first target block, else the normalised defective quote. Current Stage 6 survivors are representatives first,
   so a resumed run never publishes two cards for one cause. Others → ``discarded: duplicate_of:<finding_id>``.
5. Adversary (model stage 6, ``agents.run_adversary``): survives only if the best argument that the text is
   correct fails, backed by a verbatim quote of the live text Stage 5 fetched.

Network or provider failures leave the item incomplete; ``BudgetExceeded`` stops the stage (hard cap).
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Protocol

from . import agents, ledger
from .models import SEVERITY_RANK, FindingRecord
from .verify import (LiveDoc, LiveSourceError, analisis_anteriores, as_list, madrid_now, verify_receipts, ymd8)

CORRECTION_TITLE_RE = re.compile(r"^\s*Correcci[oó]n de (errores|erratas)", re.IGNORECASE)
CORRECTION_CODES = {"201", "202", "203", "204"}
TEXT_CHANGING_CODES = {"210", "211", "212", "213", "214", "215", "216", "217", "220", "231", "230", "235", "245",
                       "270", "272", "404", "406", "407", "408"}


class CorrigendaSource(Protocol):
    def sumario(self, yyyymmdd: str) -> LiveDoc: ...
    def analisis(self, identificador: str) -> LiveDoc: ...


@dataclass(frozen=True)
class Corrigendum:
    identificador: str        # the finding's norm
    day: str                  # YYYYMMDD of the BOE issue
    boe_item: str             # identificador of the correcting / modifying item
    titulo: str
    kind: str                 # correction | modification | title_match
    relacion_codigo: str | None
    texto: str | None

    def as_dict(self) -> dict:
        return {"identificador": self.identificador, "day": self.day, "boe_item": self.boe_item, "titulo": self.titulo,
                "kind": self.kind, "relacion_codigo": self.relacion_codigo, "texto": self.texto}


def sumario_entries(payload) -> list[tuple[dict, dict]]:
    """Every ``item`` of a sumario with the ``seccion`` it was published in (``{}`` if the shape has none),
    whatever the dict/list shape of each container (R10). The first occurrence of an identificador wins."""
    found: list[tuple[dict, dict]] = []

    def walk(node, seccion: dict):
        for value in as_list(node):
            if isinstance(value, dict):
                if value.get("identificador") and "titulo" in value:
                    found.append((value, seccion))
                for key, child in value.items():
                    if isinstance(child, (dict, list)):
                        if key == "seccion":
                            for sec in as_list(child):
                                walk(sec, sec if isinstance(sec, dict) else seccion)
                        else:
                            walk(child, seccion)
            elif isinstance(value, list):
                walk(value, seccion)
    walk(payload, {})
    unique: dict[str, tuple[dict, dict]] = {}
    for item, seccion in found:
        unique.setdefault(item["identificador"], (item, seccion))
    return list(unique.values())


def sumario_items(payload) -> list[dict]:
    """Every ``item`` of a sumario, whatever the dict/list shape of each container (R10)."""
    return [item for item, _seccion in sumario_entries(payload)]


def days_between(since: str, until: str) -> list[str]:
    start, end = datetime.strptime(since, "%Y%m%d"), datetime.strptime(until, "%Y%m%d")
    return [(start + timedelta(days=n)).strftime("%Y%m%d") for n in range((end - start).days + 1)]


# §3.7.1 bounds: the sweep covers the snapshot → launch window (days, not months), and the number of uncached
# /analisis requests per call is capped. Over a cap the sweep raises LiveSourceError (the items stay incomplete);
# what was fetched is cached, so the next resumed run continues instead of starting over.
MAX_SWEEP_DAYS = 92
MAX_SWEEP_FETCHES = 3000
# Section II (Autoridades y personal: appointments, competitions) never amends a norm. Every other BOE-A item
# (I disposiciones generales, III otras disposiciones, T Tribunal Constitucional, or an unknown section) is
# legislative enough to be inspected: titles do not say reliably what an item amends (a regulation on prizes
# can amend a tax law in a final provision), only its /analisis ``anteriores`` does.
_PERSONNEL_CODE_RE = re.compile(r"^\s*2[AB]?\s*$", re.IGNORECASE)
_PERSONNEL_NAME_RE = re.compile(r"^\s*II\b", re.IGNORECASE)
LEGISLATIVE_PREFIX = "BOE-A-"


def is_legislative_item(item: dict, seccion: dict) -> bool:
    """Whether a sumario item can amend or correct a consolidated norm, so its /analisis must be read."""
    ident = str(item.get("identificador") or "")
    if not ident.startswith(LEGISLATIVE_PREFIX):
        return False
    if CORRECTION_TITLE_RE.match(str(item.get("titulo") or "")):
        return True
    code, name = str(seccion.get("codigo") or ""), str(seccion.get("nombre") or "")
    return not (_PERSONNEL_CODE_RE.match(code) or (not code and _PERSONNEL_NAME_RE.match(name)))


class SweepCache(Protocol):
    def get(self, kind: str, key: str) -> tuple[int, bytes] | None: ...
    def put(self, kind: str, key: str, status: int, body: bytes, fetched_at: str) -> None: ...


class MemorySweepCache:
    def __init__(self):
        self.entries: dict[tuple[str, str], tuple[int, bytes]] = {}

    def get(self, kind, key):
        return self.entries.get((kind, key))

    def put(self, kind, key, status, body, fetched_at):
        self.entries[(kind, key)] = (status, body)


class DbSweepCache:
    """``corrigenda_cache`` (store.SCHEMA_SQL): survives resumed runs. Each put is committed on its own."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def get(self, kind, key):
        row = self.conn.execute("SELECT status, body FROM corrigenda_cache WHERE kind = ? AND key = ?",
                                (kind, key)).fetchone()
        return (int(row[0]), bytes(row[1])) if row else None

    def put(self, kind, key, status, body, fetched_at):
        if self.conn.in_transaction:
            return   # never commit someone else's open transaction; the response is simply not cached
        self.conn.execute("INSERT OR REPLACE INTO corrigenda_cache (kind, key, status, body, fetched_at) "
                          "VALUES (?,?,?,?,?)", (kind, key, status, body, fetched_at))
        self.conn.commit()


def _payload(doc_status: int, body: bytes, what: str):
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LiveSourceError(f"{what}: HTTP {doc_status} with an unparseable body") from exc


def _sumario(source: CorrigendaSource, cache: SweepCache, day: str):
    """The day's payload, or None when there was no issue. A 404 is "no issue" on Sundays only (R10: BOE publishes
    Monday to Saturday, holidays included); on any other day it is not evidence of an empty issue."""
    hit = cache.get("sumario", day)
    if hit is None:
        doc = source.sumario(day)
        sunday = datetime.strptime(day, "%Y%m%d").weekday() == 6
        if doc.status == 404 and not sunday:
            raise LiveSourceError(f"sumario {day}: HTTP 404 on a {datetime.strptime(day, '%Y%m%d'):%A}; BOE publishes "
                                  "Monday to Saturday, so this is not taken as 'no issue'")
        if doc.status not in (200, 404):
            raise LiveSourceError(f"sumario {day}: HTTP {doc.status}")
        payload = _payload(doc.status, doc.body, f"sumario {day}") if doc.status == 200 else None
        cache.put("sumario", day, doc.status, doc.body if doc.status == 200 else b"", doc.fetched_at)
        return payload
    status, body = hit
    return _payload(status, body, f"sumario {day} (cached)") if status == 200 else None


def corrigenda_sweep(source: CorrigendaSource, *, since: str, until: str, norms: dict[str, dict],
                     cache: SweepCache | None = None, max_days: int = MAX_SWEEP_DAYS,
                     max_fetches: int = MAX_SWEEP_FETCHES) -> dict[str, list[Corrigendum]]:
    """``{identificador: [Corrigendum]}`` for the given norms (``{identificador: {"numero_oficial", "titulo"}}``).

    §3.7.1: every sumario day from ``since`` to ``until``; every legislative item of each day
    (``is_legislative_item``, whatever its title says) is checked through its /analisis ``anteriores``:
    a correction code (or a ``Corrección de errores|erratas`` item) that targets a finding's norm is a
    ``correction``, a text-changing code is a ``modification``. When an item has no analysis yet (404: not
    consolidated), the only evidence left is its title naming a norm's ``numero_oficial`` (``title_match``); a
    correction whose analysis exists but omits a norm its title names is also flagged ``title_match``.

    Raises ``LiveSourceError`` on infrastructure failure, an unexpected 404, an unparseable body or an exceeded
    bound: the caller marks the items incomplete, never "no correction found". 200 responses (and Sunday 404s) are
    cached in ``cache``; failures and missing analyses are not, so they are asked again next time."""
    cache = cache if cache is not None else MemorySweepCache()
    days = days_between(since, until)
    if len(days) > max_days:
        raise LiveSourceError(f"corrigenda window {since}–{until} is {len(days)} days, over the {max_days}-day bound")
    hits: dict[str, list[Corrigendum]] = {}
    numeros = {i: (m.get("numero_oficial") or "").strip() for i, m in norms.items()}
    analysed: dict[str, list[dict] | None] = {}
    fetches = 0

    def anteriores(ident: str) -> list[dict] | None:
        nonlocal fetches
        if ident in analysed:
            return analysed[ident]
        hit = cache.get("analisis", ident)
        if hit is not None:
            analysed[ident] = analisis_anteriores(_payload(hit[0], hit[1], f"analisis {ident} (cached)"))
            return analysed[ident]
        if fetches >= max_fetches:
            raise LiveSourceError(f"corrigenda sweep reached its bound of {max_fetches} /analisis requests; rerun to "
                                  "continue from the cache")
        fetches += 1
        an = source.analisis(ident)
        if an.status == 404:
            analysed[ident] = None
        elif an.status != 200:
            raise LiveSourceError(f"analisis {ident}: HTTP {an.status}")
        else:
            analysed[ident] = analisis_anteriores(_payload(an.status, an.body, f"analisis {ident}"))
            cache.put("analisis", ident, 200, an.body, an.fetched_at)
        return analysed[ident]

    for day in days:
        payload = _sumario(source, cache, day)
        if payload is None:
            continue
        for item, seccion in sumario_entries(payload):
            if not norms or not is_legislative_item(item, seccion):
                continue
            ident = item["identificador"]
            titulo = str(item.get("titulo") or "")
            is_correction = bool(CORRECTION_TITLE_RE.match(titulo))
            named = [i for i, n in numeros.items() if n and re.search(rf"(?<![\d/]){re.escape(n)}(?![\d/])", titulo)]
            refs = anteriores(ident)
            matched = set()
            for ref in refs or []:
                target = ref.get("id_norma")
                if target not in norms:
                    continue
                code = ref.get("relacion_codigo") or ""
                if code in CORRECTION_CODES or is_correction:
                    kind = "correction"
                elif code in TEXT_CHANGING_CODES:
                    kind = "modification"
                else:
                    continue
                matched.add(target)
                hits.setdefault(target, []).append(Corrigendum(target, day, ident, titulo, kind, code, ref.get("texto")))
            if is_correction or refs is None:
                for target in named:
                    if target not in matched:
                        hits.setdefault(target, []).append(Corrigendum(target, day, ident, titulo, "title_match", None, None))
    return hits


def _block_titulo(conn: sqlite3.Connection, ident: str, bloque: str | None) -> str | None:
    if not bloque:
        return None
    row = conn.execute("SELECT titulo FROM bloque WHERE identificador = ? AND id_bloque = ?", (ident, bloque)).fetchone()
    return row[0] if row else None


def corrigenda_outcome(conn: sqlite3.Connection, record: FindingRecord,
                       hits: dict[str, list[Corrigendum]]) -> tuple[str | None, list[dict]]:
    """``("already_corrected", …)`` to discard, ``(None, [..])`` to flag possibly_fixed, ``(None, [])`` otherwise."""
    flagged: list[dict] = []
    for meta in record.source_meta.values():
        if not meta.get("defective") or not meta.get("identificador"):
            continue
        titulo = _block_titulo(conn, meta["identificador"], meta.get("id_bloque"))
        for c in hits.get(meta["identificador"], []):
            if c.kind == "correction" and c.texto and agents._block_mentioned(c.texto, titulo):
                return "already_corrected", [c.as_dict()]
            flagged.append(c.as_dict())
    return None, flagged


def pending_bill_for(record: FindingRecord, bills: Iterable[dict]) -> dict | None:
    """Lane D: ``bills`` are ``{bill_id, title, bocg_date, stage, source_url, targets: [{identificador, id_bloque?}]}``."""
    defective = {(m.get("identificador"), m.get("id_bloque")) for m in record.source_meta.values()
                 if m.get("defective") and m.get("identificador")}
    for bill in bills:
        for t in bill.get("targets") or []:
            if any(t.get("identificador") == i and (not t.get("id_bloque") or t.get("id_bloque") == b) for i, b in defective):
                return {k: bill.get(k) for k in ("bill_id", "title", "bocg_date", "stage", "source_url")}
    return None


def root_cause_key(conn: sqlite3.Connection, record: FindingRecord) -> tuple:
    row = conn.execute("SELECT payload_json FROM flag WHERE flag_id = ?", (record.item_id,)).fetchone()
    payload = json.loads(row[0] or "{}") if row else {}
    detector = record.finding.detector
    root = (payload.get("evidence") or {}).get("root_cause")
    if root:
        return ("root", detector, json.dumps(root, sort_keys=True, ensure_ascii=False))
    targets = [t for t in payload.get("targets") or [] if t.get("identificador")]
    if targets:
        return ("target", detector, record.finding.category, targets[0]["identificador"], targets[0].get("id_bloque"))
    defective = [q for q in record.finding.quotes if record.source_meta.get(q.url, {}).get("defective")]
    text = " ".join((defective[0].text if defective else record.finding.quotes[0].text).split()).casefold()
    return ("text", detector, text)


def _rank(record: FindingRecord) -> tuple:
    return (SEVERITY_RANK[record.finding.severity], record.finding.finding_id)


def _snapshot_day(conn: sqlite3.Connection, run_id: str) -> str | None:
    row = conn.execute("SELECT started_at FROM snapshot WHERE run_id = ?", (run_id,)).fetchone()
    return ymd8(row[0]) if row and row[0] else None


def run_stage6(conn: sqlite3.Connection, run_id: str, *, caller: agents.ModelCaller,
               corrigenda: CorrigendaSource | None = None, since: str | None = None, until: str | None = None,
               bills: Iterable[dict] = (), now: datetime | None = None, lane: str | None = None,
               limit: int | None = None) -> agents.StageSummary:
    """Stage 6 for every Stage 5 survivor without a valid Stage 6 outcome. ``corrigenda=None`` skips the S9
    sweep (offline runs); a live run passes the ``LiveSource``. ``since`` defaults to the run's snapshot day and
    ``until`` to yesterday (Europe/Madrid)."""
    summary = agents.StageSummary(6)
    items = ledger.pending(conn, run_id, 6, lane=lane)
    if limit is not None:
        items = items[:limit]
    records: dict[str, tuple[str, FindingRecord]] = {}
    for item in items:
        record = ledger.finding_for_item(conn, run_id, item.item_id)
        if record is None or record.verification is None:
            agents.write_incomplete(conn, summary, caller, run_id=run_id, lane=item.lane, stage=6,
                                    item_id=item.item_id, detail="no verified finding record", spend=agents.Spend())
            continue
        if not verify_receipts(record):
            ledger.invalidate(conn, run_id=run_id, lane=item.lane, item_id=item.item_id, from_stage=5,
                              why="receipts_mismatch")
            summary.rerun += 1
            summary.reasons["rerun"] += 1
            continue
        records[item.item_id] = (item.lane, record)

    if corrigenda is not None and records:
        since = since or _snapshot_day(conn, run_id)
        until = until or (madrid_now(now) - timedelta(days=1)).strftime("%Y%m%d")
        norms = {}
        for _lane, record in records.values():
            for meta in record.source_meta.values():
                if meta.get("defective") and meta.get("identificador"):
                    row = conn.execute("SELECT numero_oficial, titulo FROM norma WHERE identificador = ?",
                                       (meta["identificador"],)).fetchone()
                    norms[meta["identificador"]] = {"numero_oficial": row[0] if row else None,
                                                    "titulo": row[1] if row else None}
        try:
            if not since:
                raise LiveSourceError("no snapshot day for the corrigenda sweep (pass since=)")
            hits = corrigenda_sweep(corrigenda, since=since, until=until, norms=norms,
                                    cache=DbSweepCache(conn)) if since <= until else {}
        except LiveSourceError as exc:
            for item_id, (item_lane, _record) in records.items():
                agents.write_incomplete(conn, summary, caller, run_id=run_id, lane=item_lane, stage=6, item_id=item_id,
                                        detail=f"infra:corrigenda:{exc}", spend=agents.Spend())
            return summary
        for item_id in list(records):
            item_lane, record = records[item_id]
            reason, flagged = corrigenda_outcome(conn, record, hits)
            if reason:
                record = record.model_copy(update={"possibly_fixed": record.possibly_fixed + flagged})
                agents.write_outcome(conn, summary, caller, run_id=run_id, lane=item_lane, stage=6, item_id=item_id,
                                     outcome="discarded", reason=reason, spend=agents.Spend(), record=record)
                del records[item_id]
            elif flagged:
                records[item_id] = (item_lane, record.model_copy(update={"possibly_fixed": record.possibly_fixed + flagged}))

    bills = list(bills)
    if bills:
        for item_id, (item_lane, record) in records.items():
            bill = pending_bill_for(record, bills)
            if bill:
                records[item_id] = (item_lane, record.model_copy(update={"pending_bill": bill}))

    # Representatives: existing Stage 6 survivors first, then the best-ranked pending record per root cause.
    groups: dict[tuple, list[str]] = {}
    existing: dict[tuple, FindingRecord] = {}
    for _lane, item_id in ledger.survivors(conn, run_id, 6, lane=lane):
        rec = ledger.finding_for_item(conn, run_id, item_id)
        if rec is not None:
            existing.setdefault(root_cause_key(conn, rec), rec)
    for item_id, (_item_lane, record) in sorted(records.items(), key=lambda kv: _rank(kv[1][1])):
        groups.setdefault(root_cause_key(conn, record), []).append(item_id)

    try:
        for key, members in groups.items():
            rep_id = None
            if key in existing:
                rep_finding = existing[key].finding.finding_id
                dups = members
            else:
                rep_id, dups = members[0], members[1:]
                item_lane, record = records[rep_id]
                spend = agents.Spend.for_item(conn, run_id, item_lane, 6, rep_id)
                try:
                    outcome, reason, detail = agents.run_adversary(record, caller, spend=spend)
                except (agents.InfraError, agents.ModelOutputError) as exc:
                    agents.write_incomplete(conn, summary, caller, run_id=run_id, lane=item_lane, stage=6,
                                            item_id=rep_id, detail=f"{type(exc).__name__}:{exc}", spend=spend)
                    continue   # its duplicates wait for it
                record = record.model_copy(update={"adversary": detail,
                                                   "other_occurrences": sorted(set(record.other_occurrences) | set(dups))})
                if outcome == "survived" and record.possibly_fixed:
                    outcome = "possibly_fixed"
                if outcome != "discarded" and not verify_receipts(record):
                    raise RuntimeError(f"{rep_id}: quotes changed after Stage 5")
                agents.write_outcome(conn, summary, caller, run_id=run_id, lane=item_lane, stage=6, item_id=rep_id,
                                     outcome=outcome, reason=reason, spend=spend, record=record)
                rep_finding = record.finding.finding_id
            for dup_id in dups:
                dup_lane, dup = records[dup_id]
                dup = dup.model_copy(update={"duplicate_of": rep_finding})
                agents.write_outcome(conn, summary, caller, run_id=run_id, lane=dup_lane, stage=6, item_id=dup_id,
                                     outcome="discarded", reason=f"duplicate_of:{rep_finding}", spend=agents.Spend(),
                                     record=dup)
    except agents.BudgetExceeded as exc:
        exc.summary = summary.to_dict()
        raise
    return summary


# ---------------------------------------------------------------- Negative Findings (§3.7.5)


def negative_findings(conn: sqlite3.Connection, run_id: str, *, coverage: Iterable[dict] = ()) -> dict:
    """What was checked and came back clean, per detector and norm, plus discards per trap and the reviewer's
    rejections. ``coverage`` lists what actually ran: ``{detector, identificador, checked_at}`` — a negative is
    only ever stated for that (§3.7), and only when every flag of this run on that detector and norm was refuted
    on the merits (``ledger.coverage_claims``). Pairs whose flags did not proceed (triage cap, packaging, quotes,
    duplicates, already corrected, still open) are listed in ``flags_not_examined`` instead, never as clean."""
    states = ledger.item_states(conn, run_id)
    reviewed = any(s.stages.get(7) and s.stages[7].status in {"confirmed", "rejected"} for s in states.values())
    stage = 7 if reviewed else 6
    traps: Counter = Counter()
    rejected = []
    for (lane, item_id), state in states.items():
        s4 = state.stages.get(4)
        if s4 and s4.status == "discarded" and s4.row and re.match(r"^T\d{2}$", s4.row.reason or ""):
            traps[s4.row.reason] += 1
        s7 = state.stages.get(7)
        if s7 and s7.status == "rejected" and s7.row:
            stored = ledger.reviewed_record(conn, run_id, lane, item_id, s7.attempt)
            record = stored.record if stored else ledger.finding_for_item(conn, run_id, item_id)
            rejected.append({"item_id": item_id, "lane": lane, "finding_id": record.finding.finding_id if record else None,
                             "reason": s7.row.reason, "reviewer": s7.row.reviewer, "at": s7.row.at})
    claims = ledger.coverage_claims(conn, run_id, coverage, published_stage=stage)
    return {"run_id": run_id, "basis": "stage7_confirmed" if reviewed else "stage6_survived",
            "zero_survivor_checks": claims["clean"], "flags_not_examined": claims["not_examined"],
            "discards_per_trap": dict(sorted(traps.items())), "rejected": sorted(rejected, key=lambda r: r["item_id"])}


__all__ = [
    "CORRECTION_TITLE_RE", "Corrigendum", "CorrigendaSource", "DbSweepCache", "MAX_SWEEP_DAYS", "MAX_SWEEP_FETCHES",
    "MemorySweepCache", "SweepCache",
    "corrigenda_outcome", "corrigenda_sweep", "days_between", "is_legislative_item", "sumario_entries", "negative_findings", "pending_bill_for",
    "root_cause_key", "run_stage6", "sumario_items",
]
