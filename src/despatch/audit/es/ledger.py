"""The funnel ledger (§3.1 ``stage_event``, §3.8, gate G1/G4).

Every stage outcome for every item is one ``stage_event`` row. The item identity is the Stage 2 ``flag_id``
and it never changes between stages 2 and 7, so the ledger can check closure by identity, not only by count:
the items that enter stage n+1 are exactly the items that survived stage n.

Attempts (§3.1 "Ledger semantics")
---------------------------------
- A rerun writes a new, higher ``attempt``. Earlier rows stay for audit; only the latest attempt of each
  ``(run_id, lane, stage, item_id)`` counts.
- A row is *valid* only if its attempt is ``>=`` the attempt of the item's valid row one stage up. A rerun at
  stage n therefore invalidates every downstream row written under an older attempt: those rows become
  ``stale`` and the item is pending there again until the stage is re-run.
- Infrastructure failures (a network error, a provider 5xx, an unparseable reply after the allowed retry) are
  **not outcomes**. They are recorded as ``incomplete`` markers so their spend still counts towards the budget,
  and the item stays pending. §3.1 has no outcome for this, so a marker is stored as
  ``outcome='discarded', reason='incomplete:<detail>'`` and is never counted as discarded. Stage 7 never has
  markers (its rows come only from the signed CSV).

Closure (G1, ``check_invariants``)
---------------------------------
For each run and lane: no orphans (a valid row whose item did not survive the stage above), no item in two
lanes, and, when ``complete=True``, no pending, incomplete or stale item anywhere from stage 3 to stage 7
(stage 7 only with ``full_review=True``, the MVP's 100 % review).

Signed review CSV (§3.8, G4)
---------------------------
``review_rows`` lists the Stage 6 survivors with the Stage 5 ``receipt_digest`` and the ``finding_digest`` of each
one (sha256 over the whole record: title, severity, explanation, quotes, receipts, annotations). The lawyer fills
``decision`` and ``reviewer``; ``sign_review_csv`` writes ``<csv>.sig.json`` (HMAC-SHA256 over the CSV bytes, key
from ``DESPATCH_AUDIT_REVIEW_KEY``) and ``import_review_csv`` refuses anything that is unsigned, altered,
for another run, for an item that is not a current Stage 6 survivor, or whose digests no longer match the
record. The import is all-or-nothing and appends, per item, an immutable stage 7 ``finding_record`` carrying the
signed digest and the CSV's provenance; the export publishes only that record, and only while it still hashes
to the signed digest.

Finding records are run-scoped
------------------------------
The finding_id is stable across runs (§3.4), so the §3.1 ``finding`` row (keyed by it) is only the latest view.
Every read, review, precision check and export for a run goes through ``finding_record`` (see below).
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import os
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from .models import FindingRecord, detector_family
from .store import SCHEMA_SQL
from .store import connect as _store_connect

STAGES = (2, 3, 4, 5, 6, 7)
SURVIVED = frozenset({"survived", "possibly_fixed"})
OUTCOMES_BY_STAGE = {
    2: {"survived", "discarded"},
    3: {"survived", "discarded"},
    4: {"survived", "discarded"},
    5: {"survived", "discarded", "possibly_fixed"},
    6: {"survived", "discarded", "possibly_fixed"},
    7: {"confirmed", "rejected"},
}
INCOMPLETE_PREFIX = "incomplete:"
REVIEW_KEY_ENV = "DESPATCH_AUDIT_REVIEW_KEY"
REVIEW_CSV_COLUMNS = ("run_id", "finding_id", "item_id", "lane", "attempt", "severity", "receipt_digest",
                      "finding_digest", "decision", "reviewer", "reason", "reviewed_at")
_INITIALS_RE = re.compile(r"^[A-ZÁÉÍÓÚÑÜÇ]{1,8}$")

# The §3.1 tables come from store.py (one schema for the whole package); nothing in Stages 3–7 needs FTS5.
SCHEMA = SCHEMA_SQL


class LedgerError(ValueError):
    """A write that would make the ledger inconsistent."""


class ReviewImportError(LedgerError):
    """The review CSV cannot be imported; nothing was written."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str | Path) -> sqlite3.Connection:
    """Opens (and creates) an audit database: ``store.connect`` (WAL, ``sqlite3.Row``) plus the §3.1 schema."""
    conn = _store_connect(path)
    ensure_schema(conn)
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    migrate_legacy_findings(conn)
    conn.commit()


# ---------------------------------------------------------------- effective state


@dataclass(frozen=True)
class Row:
    run_id: str
    attempt: int
    lane: str
    stage: int
    item_id: str
    outcome: str
    reason: str | None
    reviewer: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    at: str | None

    @property
    def incomplete(self) -> bool:
        return self.outcome == "discarded" and (self.reason or "").startswith(INCOMPLETE_PREFIX)


@dataclass
class StageState:
    """The effective state of one item at one stage."""
    status: str            # survived|possibly_fixed|discarded|confirmed|rejected|incomplete|pending|stale|absent
    attempt: int | None = None
    row: Row | None = None


@dataclass
class ItemState:
    lane: str
    item_id: str
    stages: dict[int, StageState] = field(default_factory=dict)
    orphans: list[int] = field(default_factory=list)


def _rows(conn: sqlite3.Connection, run_id: str) -> list[Row]:
    cur = conn.execute(
        "SELECT run_id, attempt, lane, stage, item_id, outcome, reason, reviewer, model, input_tokens, "
        "output_tokens, cost_usd, at FROM stage_event WHERE run_id = ?", (run_id,))
    return [Row(*r) for r in cur.fetchall()]


def item_states(conn: sqlite3.Connection, run_id: str) -> dict[tuple[str, str], ItemState]:
    """Walks every item from stage 2 to 7 and applies the attempt rules above."""
    latest: dict[tuple[str, str], dict[int, Row]] = defaultdict(dict)
    for row in _rows(conn, run_id):
        slot = latest[(row.lane, row.item_id)]
        if row.stage not in slot or row.attempt > slot[row.stage].attempt:
            slot[row.stage] = row
    states: dict[tuple[str, str], ItemState] = {}
    for (lane, item_id), by_stage in latest.items():
        state = ItemState(lane=lane, item_id=item_id)
        floor = 0              # attempt of the newest valid row above: older rows below it are superseded
        above = "survived"     # stage 2 is always open
        for stage in STAGES:
            row = by_stage.get(stage)
            open_above = above in SURVIVED
            if row is not None and row.attempt < floor:
                st = StageState("stale" if open_above else "absent", row.attempt, row)
            elif row is None:
                st = StageState("pending" if open_above and stage > 2 else "absent")
            elif not open_above:
                st = StageState("absent", row.attempt, row)
                state.orphans.append(stage)
            else:
                st = StageState("incomplete" if row.incomplete else row.outcome, row.attempt, row)
                floor = row.attempt
            state.stages[stage] = st
            above = st.status
        states[(lane, item_id)] = state
    return states


def next_attempt(conn: sqlite3.Connection, run_id: str, lane: str, stage: int, item_id: str) -> int:
    """The attempt for a new write at ``stage``: never below the item's valid attempt one stage up, and always
    above any earlier row at this stage (so a retry or a rerun supersedes it)."""
    own = conn.execute("SELECT MAX(attempt) FROM stage_event WHERE run_id=? AND lane=? AND stage=? AND item_id=?",
                       (run_id, lane, stage, item_id)).fetchone()[0]
    floor = 1
    if stage > 2:
        state = item_states(conn, run_id).get((lane, item_id))
        up = state.stages.get(stage - 1) if state else None
        if up is None or up.status not in SURVIVED:
            raise LedgerError(f"{item_id} ({lane}) has not survived stage {stage - 1}; cannot write stage {stage}")
        floor = up.attempt or 1
    return max(floor, (own or 0) + 1)


def record_event(conn: sqlite3.Connection, *, run_id: str, lane: str, stage: int, item_id: str, outcome: str,
                 reason: str | None = None, reviewer: str | None = None, model: str | None = None,
                 input_tokens: int | None = None, output_tokens: int | None = None, cost_usd: float | None = None,
                 attempt: int | None = None, at: str | None = None, commit: bool = True) -> int:
    """Writes one stage outcome and returns its attempt. Validates what the SQL CHECKs cannot."""
    if stage not in OUTCOMES_BY_STAGE:
        raise LedgerError(f"stage must be 2–7, got {stage}")
    if outcome not in OUTCOMES_BY_STAGE[stage]:
        raise LedgerError(f"outcome {outcome!r} is not valid at stage {stage}")
    if outcome == "discarded" and not reason:
        raise LedgerError("a discard needs a reason")
    if stage == 7 and not (reviewer and _INITIALS_RE.match(reviewer)):
        raise LedgerError("stage 7 rows need the reviewer's initials")
    if stage == 7 and (reason or "").startswith(INCOMPLETE_PREFIX):
        raise LedgerError("stage 7 has no incomplete markers")
    if (cost_usd or 0) > 0 and not model:
        raise LedgerError("spend must name the model that incurred it")
    if attempt is None:
        attempt = next_attempt(conn, run_id, lane, stage, item_id)
    conn.execute(
        "INSERT INTO stage_event (run_id, attempt, lane, stage, item_id, outcome, reason, reviewer, model, "
        "input_tokens, output_tokens, cost_usd, at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, attempt, lane, stage, item_id, outcome, reason, reviewer, model, input_tokens, output_tokens,
         cost_usd, at or utc_now()))
    if commit:
        conn.commit()
    return attempt


def record_incomplete(conn: sqlite3.Connection, *, run_id: str, lane: str, stage: int, item_id: str, detail: str,
                      model: str | None = None, input_tokens: int | None = None, output_tokens: int | None = None,
                      cost_usd: float | None = None, commit: bool = True) -> int:
    """Marks an infrastructure failure: the item stays pending, the spend stays counted."""
    if stage == 7:
        raise LedgerError("stage 7 has no incomplete markers")
    return record_event(conn, run_id=run_id, lane=lane, stage=stage, item_id=item_id, outcome="discarded",
                        reason=INCOMPLETE_PREFIX + (detail or "error")[:200], model=model, input_tokens=input_tokens,
                        output_tokens=output_tokens, cost_usd=cost_usd, commit=commit)


def invalidate(conn: sqlite3.Connection, *, run_id: str, lane: str, item_id: str, from_stage: int, why: str,
               commit: bool = True) -> int:
    """Forces a rerun from ``from_stage`` (e.g. Stage 5 saw ``fecha_actualizacion`` change, §3.6.1): writes an
    incomplete marker there under a new attempt, which makes every downstream row stale."""
    own = conn.execute("SELECT MAX(attempt) FROM stage_event WHERE run_id=? AND lane=? AND item_id=?",
                       (run_id, lane, item_id)).fetchone()[0] or 0
    return record_event(conn, run_id=run_id, lane=lane, stage=from_stage, item_id=item_id, outcome="discarded",
                        reason=f"{INCOMPLETE_PREFIX}rerun:{why}"[:200], attempt=own + 1, commit=commit)


def record_triage(conn: sqlite3.Connection, run_id: str, outcomes: Iterable[tuple[str, str, str, str | None]]) -> int:
    """Stage 2 (detectors): ``(flag_id, lane, outcome, reason)`` rows, e.g. reason ``tier_cap`` or ``duplicate``."""
    n = 0
    for flag_id, lane, outcome, reason in outcomes:
        record_event(conn, run_id=run_id, lane=lane, stage=2, item_id=flag_id, outcome=outcome, reason=reason,
                     commit=False)
        n += 1
    conn.commit()
    return n


# ---------------------------------------------------------------- durable spend reservations (§5.2)
#
# A model call is paid for before its outcome exists. So the item's own stage_event row is written *first*, as an
# incomplete marker carrying the worst-case cost, inside a ``BEGIN IMMEDIATE`` transaction that also checks the cap
# against every committed row. SQLite's write lock serialises reservations across connections and processes. After
# the call, ``settle`` swaps the estimate for the real usage; ``finalize`` turns the row into the stage outcome. A
# crash or an interrupted call leaves the worst case counted and the item incomplete (fail closed).

IN_FLIGHT = INCOMPLETE_PREFIX + "in_flight"


class BudgetCapReached(LedgerError):
    def __init__(self, message: str, *, spent: float, estimate: float, cap: float):
        super().__init__(message)
        self.spent, self.estimate, self.cap = spent, estimate, cap


def finite_amount(value: float, name: str) -> float:
    """Caps, rates and estimates must be finite and non-negative: NaN or inf would disable every comparison."""
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise LedgerError(f"{name} must be a number, got {value!r}") from exc
    if not math.isfinite(value) or value < 0:
        raise LedgerError(f"{name} must be finite and >= 0, got {value!r}")
    return value


def _key_where() -> str:
    return "run_id=? AND attempt=? AND lane=? AND stage=? AND item_id=?"


def _open_row(conn, key: tuple) -> sqlite3.Row | tuple | None:
    return conn.execute(f"SELECT outcome, reason, cost_usd FROM stage_event WHERE {_key_where()}", key).fetchone()


def reserve(conn: sqlite3.Connection, *, run_id: str, lane: str, stage: int, item_id: str, model: str,
            estimate_usd: float, cap_usd: float, run_like: str = "%", attempt: int | None = None,
            purpose: str = "") -> int:
    """Commits a worst-case reservation for one call and returns the item's attempt. ``attempt=None`` opens a new
    row (the item's first call at this stage); otherwise the reservation is added to that open row."""
    estimate_usd = finite_amount(estimate_usd, "estimate_usd")
    cap_usd = finite_amount(cap_usd, "cap_usd")
    if stage == 7:
        raise LedgerError("stage 7 makes no model calls")
    if conn.in_transaction:
        raise LedgerError("reserve() needs a connection without an open transaction (commit first)")
    conn.execute("BEGIN IMMEDIATE")
    try:
        spent = float(conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM stage_event WHERE run_id LIKE ?",
                                   (run_like,)).fetchone()[0])
        if spent + estimate_usd > cap_usd + 1e-9:
            raise BudgetCapReached(f"budget cap ${cap_usd:.2f} would be exceeded: committed ${spent:.4f} + worst case "
                                   f"${estimate_usd:.4f} ({purpose or 'call'} for {item_id})",
                                   spent=spent, estimate=estimate_usd, cap=cap_usd)
        reason = f"{IN_FLIGHT}:{purpose}"[:200]
        if attempt is None:
            attempt = next_attempt(conn, run_id, lane, stage, item_id)
            conn.execute(
                "INSERT INTO stage_event (run_id, attempt, lane, stage, item_id, outcome, reason, model, input_tokens, "
                "output_tokens, cost_usd, at) VALUES (?,?,?,?,?,'discarded',?,?,0,0,?,?)",
                (run_id, attempt, lane, stage, item_id, reason, model, estimate_usd, utc_now()))
        else:
            cur = conn.execute(
                f"UPDATE stage_event SET cost_usd = COALESCE(cost_usd, 0) + ?, reason = ?, model = ?, at = ? "
                f"WHERE {_key_where()} AND outcome = 'discarded' AND reason LIKE 'incomplete:%'",
                (estimate_usd, reason, model, utc_now(), run_id, attempt, lane, stage, item_id))
            if cur.rowcount != 1:
                raise LedgerError(f"no open row to reserve on for {item_id} stage {stage} attempt {attempt}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return attempt


def settle(conn: sqlite3.Connection, *, run_id: str, lane: str, stage: int, item_id: str, attempt: int,
           reserved_usd: float, actual_usd: float, input_tokens: int, output_tokens: int, model: str,
           note: str = "called") -> None:
    """Replaces one call's reservation with its real cost and usage. The row stays incomplete until finalize."""
    reserved_usd = finite_amount(reserved_usd, "reserved_usd")
    actual_usd = finite_amount(actual_usd, "actual_usd")
    if input_tokens < 0 or output_tokens < 0:
        raise LedgerError("token counts must be >= 0")
    cur = conn.execute(
        f"UPDATE stage_event SET cost_usd = MAX(0, COALESCE(cost_usd, 0) - ? + ?), "
        f"input_tokens = COALESCE(input_tokens, 0) + ?, output_tokens = COALESCE(output_tokens, 0) + ?, "
        f"model = ?, reason = ?, at = ? WHERE {_key_where()} AND outcome = 'discarded' AND reason LIKE 'incomplete:%'",
        (reserved_usd, actual_usd, int(input_tokens), int(output_tokens), model,
         f"{INCOMPLETE_PREFIX}{note}"[:200], utc_now(), run_id, attempt, lane, stage, item_id))
    if cur.rowcount != 1:
        conn.rollback()
        raise LedgerError(f"no open reservation for {item_id} stage {stage} attempt {attempt}")
    conn.commit()


def mark_open(conn: sqlite3.Connection, *, run_id: str, lane: str, stage: int, item_id: str, attempt: int,
              detail: str, commit: bool = True) -> None:
    """Keeps a reserved row incomplete with a reason (e.g. a provider failure): its cost stays counted."""
    cur = conn.execute(
        f"UPDATE stage_event SET reason = ?, at = ? WHERE {_key_where()} AND outcome = 'discarded' "
        "AND reason LIKE 'incomplete:%'",
        (f"{INCOMPLETE_PREFIX}{detail}"[:200], utc_now(), run_id, attempt, lane, stage, item_id))
    if cur.rowcount != 1:
        conn.rollback()
        raise LedgerError(f"no open row for {item_id} stage {stage} attempt {attempt}")
    if commit:
        conn.commit()


def finalize(conn: sqlite3.Connection, *, run_id: str, lane: str, stage: int, item_id: str, attempt: int,
             outcome: str, reason: str | None = None, commit: bool = True) -> None:
    """Turns the item's open (reserved and settled) row into its stage outcome. The spend on it is kept."""
    if outcome not in OUTCOMES_BY_STAGE.get(stage, set()) or stage == 7:
        raise LedgerError(f"outcome {outcome!r} is not valid at stage {stage}")
    if outcome == "discarded" and not reason:
        raise LedgerError("a discard needs a reason")
    if (reason or "").startswith(INCOMPLETE_PREFIX):
        raise LedgerError("finalize writes outcomes; use mark_open for incomplete")
    row = _open_row(conn, (run_id, attempt, lane, stage, item_id))
    if row is None or row[0] != "discarded" or not str(row[1] or "").startswith(INCOMPLETE_PREFIX):
        raise LedgerError(f"no open row for {item_id} stage {stage} attempt {attempt}")
    if str(row[1]).startswith(IN_FLIGHT):
        raise LedgerError(f"{item_id} stage {stage}: a call is still in flight (reserved, never settled)")
    conn.execute(f"UPDATE stage_event SET outcome = ?, reason = ?, at = ? WHERE {_key_where()}",
                 (outcome, reason, utc_now(), run_id, attempt, lane, stage, item_id))
    if commit:
        conn.commit()


@dataclass(frozen=True)
class PendingItem:
    lane: str
    item_id: str
    upstream_attempt: int | None
    status: str           # pending|incomplete|stale


def pending(conn: sqlite3.Connection, run_id: str, stage: int, *, lane: str | None = None) -> list[PendingItem]:
    """Items that must (re)run at ``stage``: they survived the stage above and have no valid outcome here.
    At stage 2 only incomplete markers are pending (Stage 2's input is the detector output, not the ledger)."""
    out = []
    for (item_lane, item_id), state in sorted(item_states(conn, run_id).items()):
        if lane and item_lane != lane:
            continue
        st = state.stages.get(stage)
        if st and st.status in {"pending", "incomplete", "stale"}:
            up = state.stages.get(stage - 1) if stage > 2 else None
            out.append(PendingItem(item_lane, item_id, up.attempt if up else None, st.status))
    return out


def survivors(conn: sqlite3.Connection, run_id: str, stage: int, *, lane: str | None = None) -> list[tuple[str, str]]:
    """``(lane, item_id)`` of the items whose valid outcome at ``stage`` is survived or possibly_fixed."""
    return sorted(key for key, state in item_states(conn, run_id).items()
                  if (lane is None or key[0] == lane) and state.stages.get(stage, StageState("absent")).status in SURVIVED)


# ---------------------------------------------------------------- funnel and invariants


def reason_key(reason: str | None) -> str:
    """Groups free-form reasons for counting: ``duplicate_of:ES-REF-0001`` → ``duplicate_of``."""
    reason = reason or "unspecified"
    return reason.split(":", 1)[0] if reason.startswith("duplicate_of:") else reason


def funnel(conn: sqlite3.Connection, run_id: str) -> dict:
    """The data behind ``funnel.json`` (§6.2): every site number comes from here (G1)."""
    states = item_states(conn, run_id)
    lanes: dict[str, dict[str, dict]] = defaultdict(dict)
    totals: dict[str, Counter] = defaultdict(Counter)
    reasons: dict[str, Counter] = defaultdict(Counter)
    for (lane, _item), state in states.items():
        for stage, st in state.stages.items():
            cell = lanes[lane].setdefault(str(stage), Counter())
            if st.status in {"survived", "possibly_fixed", "discarded", "confirmed", "rejected"}:
                cell["in"] += 1
            if st.status in SURVIVED:
                cell["survived"] += 1
            if st.status == "possibly_fixed":
                cell["possibly_fixed"] += 1
            if st.status in {"discarded", "confirmed", "rejected", "incomplete", "pending", "stale"}:
                cell[st.status] += 1
            if st.status in {"discarded", "rejected"} and st.row is not None:
                reasons[str(stage)][reason_key(st.row.reason)] += 1
    for lane, by_stage in lanes.items():
        for stage, cell in by_stage.items():
            totals[stage].update(cell)
    cost = defaultdict(float)
    tokens = defaultdict(lambda: [0, 0])
    models = defaultdict(set)
    for row in _rows(conn, run_id):
        cost[str(row.stage)] += row.cost_usd or 0.0
        tokens[str(row.stage)][0] += row.input_tokens or 0
        tokens[str(row.stage)][1] += row.output_tokens or 0
        if row.model:
            models[str(row.stage)].add(row.model)
    s7 = totals.get("7", Counter())
    reviewed = s7["confirmed"] + s7["rejected"]
    return {
        "run_id": run_id,
        "lanes": {lane: {s: dict(c) for s, c in sorted(by.items())} for lane, by in sorted(lanes.items())},
        "totals": {s: dict(c) for s, c in sorted(totals.items())},
        "review": {"reviewed": reviewed, "confirmed": s7["confirmed"], "rejected": s7["rejected"],
                   "precision": round(s7["confirmed"] / reviewed, 4) if reviewed else None},
        "discard_reasons": {s: dict(sorted(c.items())) for s, c in sorted(reasons.items())},
        "cost_usd": {s: round(v, 6) for s, v in sorted(cost.items())},
        "cost_usd_total": round(sum(cost.values()), 6),
        "tokens": {s: {"input": v[0], "output": v[1]} for s, v in sorted(tokens.items())},
        "models": {s: sorted(v) for s, v in sorted(models.items())},
    }


def check_invariants(conn: sqlite3.Connection, run_id: str, *, complete: bool = True, full_review: bool = True,
                     flag_ids: Iterable[str] | None = None) -> list[str]:
    """G1. Returns violations (empty = pass). ``complete=False`` tolerates pending work mid-run but never
    tolerates orphans, lane changes or inconsistent counts."""
    problems: list[str] = []
    states = item_states(conn, run_id)
    lanes_by_item: dict[str, set[str]] = defaultdict(set)
    for (lane, item_id), state in states.items():
        lanes_by_item[item_id].add(lane)
        for stage in state.orphans:
            problems.append(f"orphan: {item_id} ({lane}) has a stage {stage} outcome without surviving stage {stage - 1}")
        for stage, st in state.stages.items():
            if stage == 7 and not full_review:
                continue
            if complete and st.status in {"pending", "incomplete", "stale"}:
                problems.append(f"open: {item_id} ({lane}) is {st.status} at stage {stage}")
    for item_id, lanes in lanes_by_item.items():
        if len(lanes) > 1:
            problems.append(f"lane: {item_id} appears in lanes {sorted(lanes)}")
    if flag_ids is not None:
        flagged = set(flag_ids)
        triaged = {item for (_lane, item), s in states.items() if s.stages[2].status in {"survived", "discarded"}}
        for missing in sorted(flagged - triaged):
            problems.append(f"stage 2: flag {missing} has no triage outcome")
        for extra in sorted(triaged - flagged):
            problems.append(f"stage 2: {extra} is not a flag of this run")
    data = funnel(conn, run_id)
    for lane, by_stage in data["lanes"].items():
        for stage in STAGES[1:]:
            here, above = by_stage.get(str(stage), {}), by_stage.get(str(stage - 1), {})
            if stage == 7:
                if here.get("in", 0) != here.get("confirmed", 0) + here.get("rejected", 0):
                    problems.append(f"count: {lane} stage 7 reviewed != confirmed + rejected")
                if not full_review:
                    continue
            elif here.get("in", 0) != here.get("survived", 0) + here.get("discarded", 0):
                problems.append(f"count: {lane} stage {stage} in != survived + discarded")
            if complete and here.get("in", 0) != above.get("survived", 0):
                problems.append(f"count: {lane} stage {stage} in ({here.get('in', 0)}) != stage {stage - 1} "
                                f"survived ({above.get('survived', 0)})")
    return problems


def spent_usd(conn: sqlite3.Connection, run_like: str = "%") -> float:
    """Cumulative spend across every attempt of every matching run (the ``AUDIT_BUDGET_USD`` scope, §5.2)."""
    return float(conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM stage_event WHERE run_id LIKE ?",
                              (run_like,)).fetchone()[0])


# ---------------------------------------------------------------- finding records
#
# The §3.1 ``finding`` row is keyed by the stable finding_id (§3.4), so a later run that re-finds the same defect
# overwrites it. It is kept as the latest view only. What a run decided and what its lawyer reviewed live in
# ``finding_record``: one appended row per save, scoped to (run_id, lane, item_id, stage, attempt), never updated or
# deleted (SQLite triggers). Reads for a run go through it; databases written before it existed are backfilled
# from ``finding`` on connect (``origin='legacy'``), and a read-only legacy database falls back to ``finding``.


@dataclass(frozen=True)
class StoredRecord:
    """One ``finding_record`` row. ``review`` is set on stage 7 rows only (the signed review's provenance)."""
    record_id: int
    run_id: str
    lane: str
    item_id: str
    stage: int
    attempt: int
    status: str
    record: FindingRecord
    record_sha256: str
    review: dict | None
    origin: str
    saved_at: str
    intact: bool = True          # the stored JSON still hashes to ``record_sha256`` (nothing edited in place)


def _canonical(record: FindingRecord) -> bytes:
    return json.dumps(record.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def finding_digest(record: FindingRecord) -> str:
    """sha256 over the whole record: the public card (title, severity, category, explanation, quotes and their
    metadata, traps), its Stage 5 receipts and every Stage 4–6 annotation the site shows (possibly fixed, pending
    bill, duplicates). The review CSV carries it, so a decision applies to exactly this content (§3.8, G4)."""
    return hashlib.sha256(_canonical(record)).hexdigest()


def _has_record_table(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'finding_record'").fetchone() is not None


def _stored(row) -> StoredRecord:
    (record_id, run_id, lane, item_id, stage, attempt, status, raw, sha, review, origin, saved_at) = row
    return StoredRecord(int(record_id), run_id, lane, item_id, int(stage), int(attempt), status,
                        FindingRecord.model_validate_json(raw), sha, json.loads(review) if review else None, origin,
                        saved_at, hashlib.sha256(raw.encode("utf-8")).hexdigest() == sha)


_RECORD_COLUMNS = ("record_id, run_id, lane, item_id, stage, attempt, status, finding_json, record_sha256, review_json, "
                   "origin, saved_at")
_INSERT_RECORD = ("INSERT INTO finding_record (run_id, lane, item_id, stage, attempt, status, finding_id, item_key, "
                  "finding_json, record_sha256, review_json, origin, saved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)")


def migrate_legacy_findings(conn: sqlite3.Connection) -> int:
    """Copies ``finding`` rows of databases written before ``finding_record`` existed: one legacy row per run and
    item that has no record yet (only the latest record per finding_id survived there). Returns the rows added.
    A legacy stage 7 row has no signed-review provenance, so it is never publishable (export refuses it)."""
    added = 0
    for finding_id, lane, stage, status, raw in conn.execute(
            "SELECT finding_id, lane, stage, status, finding_json FROM finding").fetchall():
        try:
            record = FindingRecord.model_validate_json(raw)
        except ValueError:
            continue
        exists = conn.execute("SELECT 1 FROM finding_record WHERE run_id = ? AND item_id = ? LIMIT 1",
                              (record.run_id, record.item_id)).fetchone()
        if exists or stage is None or not 2 <= int(stage) <= 7 or (int(stage) == 7 and status not in {"confirmed", "rejected"}):
            continue
        conn.execute(
            _INSERT_RECORD,
            (record.run_id, lane or record.finding.lane, record.item_id, int(stage), record.attempt, status or "",
             finding_id, record.item_key, raw, hashlib.sha256(raw.encode("utf-8")).hexdigest(), None, "legacy", utc_now()))
        added += 1
    return added


def save_finding(conn: sqlite3.Connection, record: FindingRecord, *, stage: int, status: str, commit: bool = True,
                 lane: str | None = None, attempt: int | None = None, review: dict | None = None) -> int:
    """Appends ``record`` to ``finding_record`` for (its run, lane, item, ``stage``, ``attempt``) and refreshes the
    §3.1 ``finding`` latest view. Returns the new ``record_id``. Stage 7 rows are written by ``import_review_csv``
    only: they need ``review`` (the signed CSV's provenance) and there is at most one per run, item and attempt."""
    if stage not in OUTCOMES_BY_STAGE:
        raise LedgerError(f"stage must be 2–7, got {stage}")
    if stage == 7 and not (review and review.get("finding_digest") == finding_digest(record)):
        raise LedgerError("a stage 7 record needs the signed review it was decided under (import_review_csv)")
    lane = lane or record.finding.lane
    attempt = record.attempt if attempt is None else attempt
    raw = record.model_dump_json()
    try:
        cur = conn.execute(
            _INSERT_RECORD,
            (record.run_id, lane, record.item_id, stage, attempt, status, record.finding.finding_id, record.item_key, raw,
             hashlib.sha256(raw.encode("utf-8")).hexdigest(),
             json.dumps(review, sort_keys=True, ensure_ascii=False) if review is not None else None, "saved", utc_now()))
    except sqlite3.IntegrityError as exc:
        raise LedgerError(f"{record.item_id}: a stage {stage} record for run {record.run_id} attempt {attempt} "
                          f"already exists and is immutable ({exc})") from exc
    conn.execute(
        "INSERT INTO finding (finding_id, lane, stage, status, finding_json) VALUES (?,?,?,?,?) "
        "ON CONFLICT (finding_id) DO UPDATE SET lane=excluded.lane, stage=excluded.stage, status=excluded.status, "
        "finding_json=excluded.finding_json",
        (record.finding.finding_id, lane, stage, status, raw))
    if commit:
        conn.commit()
    return int(cur.lastrowid)


def stored_records(conn: sqlite3.Connection, run_id: str, item_id: str, *, lane: str | None = None,
                   stage: int | None = None, attempt: int | None = None) -> list[StoredRecord]:
    """Every record saved for one run and item, oldest first, optionally narrowed to a lane, stage and attempt."""
    if not _has_record_table(conn):
        return []
    sql, args = f"SELECT {_RECORD_COLUMNS} FROM finding_record WHERE run_id = ? AND item_id = ?", [run_id, item_id]
    for column, value in (("lane", lane), ("stage", stage), ("attempt", attempt)):
        if value is not None:
            sql += f" AND {column} = ?"
            args.append(value)
    return [_stored(r) for r in conn.execute(sql + " ORDER BY record_id", args).fetchall()]


def reviewed_record(conn: sqlite3.Connection, run_id: str, lane: str, item_id: str, attempt: int) -> StoredRecord | None:
    """The stage 7 record the lawyer signed for this run, item and attempt (None if the review was not imported)."""
    rows = stored_records(conn, run_id, item_id, lane=lane, stage=7, attempt=attempt)
    return rows[-1] if rows else None


def review_binding_problems(conn: sqlite3.Connection, run_id: str, lane: str, item_id: str, attempt: int,
                            outcome: str) -> list[str]:
    """Why a stage 7 ``outcome`` at ``attempt`` is not backed by the signed, unchanged record (empty = bound)."""
    stored = reviewed_record(conn, run_id, lane, item_id, attempt)
    if stored is None:
        return [f"{item_id} ({lane}): stage 7 {outcome} has no signed reviewed record for attempt {attempt}"]
    problems = []
    if stored.status != outcome:
        problems.append(f"{item_id} ({lane}): reviewed record says {stored.status}, the ledger says {outcome}")
    if not stored.intact or stored.origin != "saved":
        problems.append(f"{item_id} ({lane}): the signed record row is not the canonical saved one "
                        f"(origin {stored.origin}, stored bytes {'intact' if stored.intact else 'altered'})")
    record = stored.record
    if record.attempt != attempt:
        problems.append(f"{item_id} ({lane}): the signed record is attempt {record.attempt}, not the reviewed "
                        f"attempt {attempt}")
    if (record.run_id, record.item_id, record.finding.lane) != (run_id, item_id, lane):
        problems.append(f"{item_id} ({lane}): reviewed record belongs to {record.run_id}/{record.item_id}")
    if not stored.review or stored.review.get("finding_digest") != finding_digest(record):
        problems.append(f"{item_id} ({lane}): the finding differs from the one the reviewer signed "
                        "(title, severity, explanation, quotes or receipts changed after review)")
    return problems


def finding_for_item(conn: sqlite3.Connection, run_id: str, item_id: str) -> FindingRecord | None:
    """The latest record saved for this run's item (any stage). Never another run's record."""
    rows = stored_records(conn, run_id, item_id)
    if rows:
        return rows[-1].record
    for (raw,) in conn.execute("SELECT finding_json FROM finding WHERE json_extract(finding_json, '$.item_id') = ?",
                               (item_id,)):
        record = FindingRecord.model_validate_json(raw)
        if record.run_id == run_id:
            return record
    return None


def load_finding(conn: sqlite3.Connection, finding_id: str, *, run_id: str | None = None) -> FindingRecord | None:
    """The latest record with this finding_id: across runs (the §3.1 view), or within ``run_id``."""
    if run_id is not None and _has_record_table(conn):
        row = conn.execute("SELECT finding_json FROM finding_record WHERE run_id = ? AND finding_id = ? "
                           "ORDER BY record_id DESC LIMIT 1", (run_id, finding_id)).fetchone()
        if row:
            return FindingRecord.model_validate_json(row[0])
    row = conn.execute("SELECT finding_json FROM finding WHERE finding_id = ?", (finding_id,)).fetchone()
    record = FindingRecord.model_validate_json(row[0]) if row else None
    return record if record is not None and (run_id is None or record.run_id == run_id) else None


def allocate_finding_id(conn: sqlite3.Connection, detector: str, key: str) -> str:
    """``ES-<FAMILY>-<NNNN>`` (§3.4). Stable: an ``item_key`` that already has an ID keeps it in every later run.
    A new key starts at ``int(key) mod 10000`` and probes upwards, so IDs never collide."""
    family = detector_family(detector)
    pattern = f"ES-{family}-%"
    sources = ["SELECT finding_id FROM finding WHERE json_extract(finding_json, '$.item_key') = ? AND finding_id LIKE ?"]
    if _has_record_table(conn):
        sources.insert(0, "SELECT finding_id FROM finding_record WHERE item_key = ? AND finding_id LIKE ? "
                          "ORDER BY record_id LIMIT 1")
    for sql in sources:
        row = conn.execute(sql, (key, pattern)).fetchone()
        if row:
            return row[0]
    taken = {r[0] for r in conn.execute("SELECT finding_id FROM finding WHERE finding_id LIKE ?", (pattern,))}
    if _has_record_table(conn):
        taken |= {r[0] for r in conn.execute("SELECT DISTINCT finding_id FROM finding_record WHERE finding_id LIKE ?",
                                             (pattern,))}
    start = int(key[:12], 16) % 10000
    for step in range(10000):
        candidate = f"ES-{family}-{(start + step) % 10000:04d}"
        if candidate not in taken:
            return candidate
    raise LedgerError(f"no free finding IDs left for family {family}")


# ---------------------------------------------------------------- Negative Findings coverage (§3.7.5)
#
# "Checked, nothing found" is only stated for a (detector, norm) pair when every flag this run raised on it was
# examined on the merits and refuted. A flag that was capped at triage, failed packaging or quoting, collapsed into
# a duplicate, found already corrected, or is still open was *not* examined: the pair is listed separately with
# that wording, never as clean. Flags are attributed through this run's ledger items only (the ``flag`` table is
# keyed by flag_id, not by run), using the flag row and every record this run saved for the item; an item that
# cannot be attributed withholds every clean claim of the run.

_MERIT_REASONS = {2: {"no_longer_flagged"}, 3: {"no_defect"}, 4: {"no_defect"}, 6: {"adversary_upheld"}}
_TRAP_RE = re.compile(r"^(T\d{2})\b")
_NOT_A_REFUTATION_TRAPS = {"T08"}       # "already corrected": the flag was right, the text was fixed elsewhere


def _merit_refutation(stage: int, status: str, reason: str | None) -> bool:
    if stage == 7:
        return status == "rejected"
    if status != "discarded":
        return False
    reason = reason or ""
    trap = _TRAP_RE.match(reason)
    if stage == 4 and trap:
        return trap.group(1) not in _NOT_A_REFUTATION_TRAPS
    return reason in _MERIT_REASONS.get(stage, set())


def _identificadores(node, out: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"identificador", "id_norma", "tgt_identificador", "src_identificador"} and isinstance(value, str):
                out.add(value)
            else:
                _identificadores(value, out)
    elif isinstance(node, list):
        for value in node:
            _identificadores(value, out)


def _detector_matches(covered: str, flagged: str) -> bool:
    return covered == flagged or flagged.startswith(covered + "-") or covered.startswith(flagged + "-")


def coverage_claims(conn: sqlite3.Connection, run_id: str, coverage: Iterable[dict], *,
                    published_stage: int | None = None) -> dict:
    """Splits ``coverage`` rows (``{detector, identificador, checked_at}``: what a detector actually read) into
    ``clean`` (no flag, or every flag refuted on the merits) and ``not_examined`` (some flag did not proceed:
    each row gets ``reasons`` ``{reason: count}``). Pairs with a finding (an item surviving at
    ``published_stage``, default 7 once anything was reviewed, else 6) are in neither list."""
    states = item_states(conn, run_id)
    if published_stage is None:
        reviewed = any(s.stages.get(7) and s.stages[7].status in {"confirmed", "rejected"} for s in states.values())
        published_stage = 7 if reviewed else 6
    published = {"confirmed"} if published_stage == 7 else SURVIVED
    attributed: list[tuple[set[str], set[str], str]] = []    # (detectors, identificadores, verdict)
    unattributed: list[str] = []
    for (lane, item_id), state in states.items():
        detectors: set[str] = set()
        idents: set[str] = set()
        flag = conn.execute("SELECT detector, payload_json FROM flag WHERE flag_id = ?", (item_id,)).fetchone()
        if flag:
            detectors.add(flag[0] or "")
            try:
                _identificadores(json.loads(flag[1] or "{}"), idents)
            except ValueError:
                pass
        for stored in stored_records(conn, run_id, item_id):
            rec = stored.record
            detectors.add(rec.finding.detector)
            idents |= {q.identificador for q in rec.finding.quotes if q.identificador}
            idents |= {m["identificador"] for m in rec.source_meta.values() if m.get("identificador")}
        detectors.discard("")
        if not detectors or not idents:
            unattributed.append(item_id)
            continue
        verdict = "open"
        for stage in STAGES:
            st = state.stages.get(stage)
            if st is None or st.status == "absent":
                continue
            if stage == published_stage and st.status in published:
                verdict = "finding"
                break
            if st.status in {"discarded", "rejected"}:
                verdict = "refuted" if _merit_refutation(stage, st.status, st.row.reason if st.row else None) \
                    else f"not_examined:{reason_key(st.row.reason if st.row else None)}"
                break
            if st.status in {"pending", "incomplete", "stale"}:
                verdict = f"not_examined:{st.status}"
                break
        attributed.append((detectors, idents, verdict))
    clean, not_examined = [], []
    for row in coverage:
        cov_det, ident = row.get("detector") or "", row.get("identificador") or ""
        verdicts = [v for dets, ids, v in attributed if ident in ids and any(_detector_matches(cov_det, d) for d in dets)]
        if "finding" in verdicts:
            continue
        reasons = Counter(v.split(":", 1)[1] for v in verdicts if v.startswith("not_examined:"))
        reasons.update({"open": sum(1 for v in verdicts if v == "open")} if "open" in verdicts else {})
        if unattributed:
            reasons["unattributed_flags"] = len(unattributed)
        if reasons:
            not_examined.append({**dict(row), "reasons": dict(sorted(reasons.items()))})
        else:
            clean.append(dict(row))
    key = lambda c: (c.get("identificador") or "", c.get("detector") or "")
    return {"clean": sorted(clean, key=key), "not_examined": sorted(not_examined, key=key),
            "unattributed": sorted(unattributed)}


# ---------------------------------------------------------------- review CSV (stage 7)


def review_rows(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    """The rows export.py writes for the lawyer: one per current Stage 6 survivor, decision left blank."""
    rows = []
    states = item_states(conn, run_id)
    for lane, item_id in survivors(conn, run_id, 6):
        record = finding_for_item(conn, run_id, item_id)
        if record is None or record.verification is None:
            raise LedgerError(f"{item_id} survived stage 6 without a verified finding record")
        state = states[(lane, item_id)]
        rows.append({
            "run_id": run_id, "finding_id": record.finding.finding_id, "item_id": item_id, "lane": lane,
            "attempt": str(state.stages[6].attempt), "severity": record.finding.severity,
            "receipt_digest": record.verification.receipt_digest, "finding_digest": finding_digest(record),
            "decision": "", "reviewer": "", "reason": "", "reviewed_at": "",
        })
    return rows


def write_review_csv(path: str | Path, rows: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(REVIEW_CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in REVIEW_CSV_COLUMNS})
    data = buf.getvalue().encode("utf-8")
    Path(path).write_bytes(data)
    return data


def _signature_material(manifest: dict) -> bytes:
    return "\n".join([manifest["run_id"], manifest["csv_sha256"], manifest["signed_by"], manifest["signed_at"]]).encode("utf-8")


def _review_key(key: bytes | str | None) -> bytes:
    key = key if key is not None else os.getenv(REVIEW_KEY_ENV)
    if not key:
        raise ReviewImportError(f"no review signing key: set {REVIEW_KEY_ENV}")
    return key.encode("utf-8") if isinstance(key, str) else key


def manifest_path_for(csv_path: str | Path) -> Path:
    return Path(str(csv_path) + ".sig.json")


def sign_review_csv(csv_path: str | Path, *, run_id: str, signed_by: str, key: bytes | str | None = None,
                    signed_at: str | None = None) -> dict:
    """Run by the reviewer (or on their machine) after filling the CSV. Writes ``<csv>.sig.json``."""
    data = Path(csv_path).read_bytes()
    manifest = {"run_id": run_id, "csv_sha256": hashlib.sha256(data).hexdigest(), "signed_by": signed_by,
                "signed_at": signed_at or utc_now(), "algorithm": "hmac-sha256"}
    manifest["signature"] = hmac.new(_review_key(key), _signature_material(manifest), hashlib.sha256).hexdigest()
    manifest_path_for(csv_path).write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest


def hmac_verifier(key: bytes | str | None = None) -> Callable[[bytes, dict], bool]:
    def verify(data: bytes, manifest: dict) -> bool:
        if manifest.get("algorithm") != "hmac-sha256":
            return False
        if manifest.get("csv_sha256") != hashlib.sha256(data).hexdigest():
            return False
        expected = hmac.new(_review_key(key), _signature_material(manifest), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, str(manifest.get("signature", "")))
    return verify


@dataclass(frozen=True)
class ReviewImport:
    run_id: str
    reviewed: int
    confirmed: int
    rejected: int
    signed_by: str
    csv_sha256: str


def import_review_csv(conn: sqlite3.Connection, run_id: str, csv_path: str | Path, *,
                      manifest_path: str | Path | None = None, key: bytes | str | None = None,
                      verifier: Callable[[bytes, dict], bool] | None = None, full_review: bool = True) -> ReviewImport:
    """Writes the stage 7 rows from a signed review CSV, or raises ``ReviewImportError`` and writes nothing."""
    data = Path(csv_path).read_bytes()
    mpath = Path(manifest_path) if manifest_path else manifest_path_for(csv_path)
    if not mpath.exists():
        raise ReviewImportError(f"unsigned review CSV: {mpath} is missing")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    for k in ("run_id", "csv_sha256", "signed_by", "signed_at", "signature"):
        if not manifest.get(k):
            raise ReviewImportError(f"signature manifest lacks {k!r}")
    if manifest["run_id"] != run_id:
        raise ReviewImportError(f"CSV is signed for run {manifest['run_id']!r}, not {run_id!r}")
    if not (verifier or hmac_verifier(key))(data, manifest):
        raise ReviewImportError("signature does not verify: the CSV was altered or signed with another key")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReviewImportError("review CSV is not UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text))
    if tuple(reader.fieldnames or ()) != REVIEW_CSV_COLUMNS:
        raise ReviewImportError(f"columns must be exactly {', '.join(REVIEW_CSV_COLUMNS)}")
    states = item_states(conn, run_id)
    expected = {item: lane for lane, item in survivors(conn, run_id, 6)}
    seen: set[str] = set()
    planned = []
    for n, raw in enumerate(reader, start=2):
        row = {k: (raw.get(k) or "").strip() for k in REVIEW_CSV_COLUMNS}
        where = f"line {n} ({row['item_id'] or '?'})"
        if row["run_id"] != run_id:
            raise ReviewImportError(f"{where}: run_id {row['run_id']!r} is not {run_id!r}")
        item = row["item_id"]
        if item in seen:
            raise ReviewImportError(f"{where}: item reviewed twice")
        seen.add(item)
        if item not in expected:
            raise ReviewImportError(f"{where}: not a current stage 6 survivor of this run")
        lane = expected[item]
        if row["lane"] != lane:
            raise ReviewImportError(f"{where}: lane {row['lane']!r} is not {lane!r}")
        st6 = states[(lane, item)].stages[6]
        if row["attempt"] != str(st6.attempt):
            raise ReviewImportError(f"{where}: reviewed attempt {row['attempt']} but the current one is {st6.attempt}")
        if states[(lane, item)].stages[7].status in {"confirmed", "rejected"}:
            raise ReviewImportError(f"{where}: already reviewed for attempt {st6.attempt}")
        record = finding_for_item(conn, run_id, item)
        if record is None or record.verification is None:
            raise ReviewImportError(f"{where}: no verified finding record")
        if row["finding_id"] != record.finding.finding_id:
            raise ReviewImportError(f"{where}: finding_id {row['finding_id']!r} is not {record.finding.finding_id!r}")
        if row["severity"] != record.finding.severity:
            raise ReviewImportError(f"{where}: severity changed since export")
        if row["receipt_digest"] != record.verification.receipt_digest:
            raise ReviewImportError(f"{where}: receipt digest differs: the quotes reviewed are not the verified ones")
        if row["finding_digest"] != finding_digest(record):
            raise ReviewImportError(f"{where}: finding digest differs: the title, severity, explanation, quotes or "
                                    "annotations changed after the CSV was exported; export and review it again")
        if (record.run_id, record.item_id, record.finding.lane) != (run_id, item, lane):
            raise ReviewImportError(f"{where}: the finding record belongs to another run, item or lane")
        if row["decision"] not in {"confirmed", "rejected"}:
            raise ReviewImportError(f"{where}: decision must be confirmed or rejected")
        if not _INITIALS_RE.match(row["reviewer"]):
            raise ReviewImportError(f"{where}: reviewer must be the reviewer's initials (A–Z)")
        if row["decision"] == "rejected" and not row["reason"]:
            raise ReviewImportError(f"{where}: a rejection needs a reason (it is published in Negative Findings)")
        planned.append((lane, item, st6.attempt, row, record))
    if full_review and set(expected) - seen:
        missing = ", ".join(sorted(set(expected) - seen)[:5])
        raise ReviewImportError(f"full review required: {len(set(expected) - seen)} survivor(s) missing, e.g. {missing}")
    if not planned:
        raise ReviewImportError("review CSV has no rows")
    try:
        for lane, item, attempt, row, record in planned:
            record_event(conn, run_id=run_id, lane=lane, stage=7, item_id=item, outcome=row["decision"],
                         reason=row["reason"] or None, reviewer=row["reviewer"], attempt=attempt,
                         at=row["reviewed_at"] or manifest["signed_at"], commit=False)
            review = {"finding_digest": row["finding_digest"], "receipt_digest": row["receipt_digest"],
                      "decision": row["decision"], "reviewer": row["reviewer"], "reason": row["reason"],
                      "reviewed_at": row["reviewed_at"] or manifest["signed_at"], "csv_sha256": manifest["csv_sha256"],
                      "signed_by": manifest["signed_by"], "signed_at": manifest["signed_at"]}
            save_finding(conn, record, stage=7, status=row["decision"], lane=lane, attempt=attempt, review=review,
                         commit=False)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    confirmed = sum(1 for p in planned if p[3]["decision"] == "confirmed")
    return ReviewImport(run_id, len(planned), confirmed, len(planned) - confirmed, manifest["signed_by"],
                        manifest["csv_sha256"])


def precision_gate(conn: sqlite3.Connection, run_id: str, *, threshold: float = 0.95) -> dict:
    """G4 for one run: precision over its reviewed items, every S1 confirmed individually, and every stage 7 row
    backed by the run's own signed, unchanged record (``unbound`` lists those that are not)."""
    confirmed = rejected = 0
    s1_not_confirmed = []
    unbound: list[str] = []
    for (lane, item), state in item_states(conn, run_id).items():
        st = state.stages.get(7)
        if st is None or st.status not in {"confirmed", "rejected"}:
            if state.stages.get(6) and state.stages[6].status in SURVIVED:
                record = finding_for_item(conn, run_id, item)
                if record and record.finding.severity == "S1":
                    s1_not_confirmed.append(record.finding.finding_id)
            continue
        unbound.extend(review_binding_problems(conn, run_id, lane, item, st.attempt, st.status))
        stored = reviewed_record(conn, run_id, lane, item, st.attempt)
        record = stored.record if stored else finding_for_item(conn, run_id, item)
        if st.status == "confirmed":
            confirmed += 1
        else:
            rejected += 1
            if record and record.finding.severity == "S1":
                s1_not_confirmed.append(record.finding.finding_id)
    reviewed = confirmed + rejected
    precision = confirmed / reviewed if reviewed else 0.0
    return {"reviewed": reviewed, "confirmed": confirmed, "rejected": rejected, "precision": round(precision, 4),
            "s1_not_confirmed": sorted(s1_not_confirmed), "unbound": sorted(unbound),
            "passed": reviewed > 0 and precision >= threshold and not s1_not_confirmed and not unbound}


__all__ = [
    "StoredRecord", "coverage_claims", "finding_digest", "migrate_legacy_findings", "review_binding_problems", "reviewed_record",
    "stored_records",
    "INCOMPLETE_PREFIX", "IN_FLIGHT", "OUTCOMES_BY_STAGE", "REVIEW_CSV_COLUMNS", "REVIEW_KEY_ENV", "SCHEMA", "STAGES", "SURVIVED",
    "BudgetCapReached", "ItemState", "LedgerError", "PendingItem", "ReviewImport", "ReviewImportError", "Row", "StageState",
    "allocate_finding_id", "check_invariants", "finalize", "finite_amount", "mark_open", "reserve", "settle", "connect", "ensure_schema", "finding_for_item", "funnel", "reason_key",
    "hmac_verifier", "import_review_csv", "invalidate", "item_states", "load_finding", "manifest_path_for",
    "next_attempt", "pending", "precision_gate", "record_event", "record_incomplete", "record_triage",
    "review_rows", "save_finding", "sign_review_csv", "spent_usd", "survivors", "utc_now", "write_review_csv",
]
