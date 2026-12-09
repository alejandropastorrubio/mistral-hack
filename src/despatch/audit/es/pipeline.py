"""End-to-end orchestration of the Spain law review (§3, §8): Stage 1 ingest to the static export.

Two modes never share a database or a run ID:

- ``fixture``: an offline demonstration over the synthetic corpus (``tests/audit_es/fixtures/corpus``) and the
  recorded files in ``tests/audit_es/fixtures/pipeline/``. It runs the real code of every stage over Lane A
  (statute text and the metadata/graph sweep) and Lane B (AEAT manual vs LIRPF). Three things are *simulated*
  and labelled as such wherever they are stored: the model replies (``script.json``, model ``fixture-sim/…``),
  the live re-verification of Stage 5 and the corrigenda sweep of Stage 6 (``live/``: BOE block XML,
  ``/texto/indice``, ``/analisis``, ``act.php`` anchors and the AEAT manual pages, all derived from the
  synthetic corpus), and the lawyer's review (reviewer ``SIMULADO``, signed with a key that is not a secret).
  The run ID starts with ``fixture-``, the database is bound to fixture mode and lives under
  ``_local/audit_es/fixture/``, and the export is watermarked and can never be a live publication. Only when
  asked explicitly (``fixture --out site/es-ley``) does it export into the git-ignored ``site/es-ley/data/``,
  still watermarked.
- ``live``: the real run, launched by a human with ``run --live --as-of YYYYMMDD`` (a real calendar date, not in
  the future). Before any network call it checks the pinned model routing, the prices and the budget sign-off.
  Stage 1 must complete for this run (fresh payloads; a retry reuses only this run's successful requests) before
  any paid stage starts. Every HTTP request of the run (Stage 1, its refreshes, and the live checks of stages
  5–6, through the one ``boe_client.HttpFetcher`` code path) is appended to the run's own request log
  (``live_source.run_log_path``), and gate G7 is asserted over that log after every live stage. It never
  confirms findings itself (stage 7 is only ever imported from a CSV signed by
  the reviewing lawyer) and the export stays a draft until ``export --release``, a separate human step.

Every stage is recorded in ``pipeline_stage``. A done stage is a no-op on repeat. A stage whose items were left
incomplete by a transport, provider or parsing failure is marked ``incomplete`` and re-runs only those items on
the next invocation (the ledger keeps them pending; a failure is never recorded as a discard). When Stage 5 sends
items back to Stage 2 (a block changed upstream), Stage 1 is reopened first so the local corpus is refreshed
before the detectors, packages and prompts are rebuilt. A crash marks the stage ``failed``; rerunning is safe
because every stage resumes from the ledger.
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import re
import sqlite3
import time
import traceback
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

from . import config

ROOT = Path(__file__).resolve().parents[4]
FIXTURE_DIR = ROOT / "tests" / "audit_es" / "fixtures" / "pipeline"
LOCAL_DIR = config.DATA_DIR
FIXTURE_LOCAL_DIR = LOCAL_DIR / "fixture"
LIVE_SITE_DIR = ROOT / "site" / "es-ley"
SITE_DATA_DIR = LIVE_SITE_DIR / "data"   # git-ignored export target; a fixture run writes here only when asked
MADRID = "Europe/Madrid"

MODES = ("fixture", "live")
STAGES = ("ingest", "detect", "read", "sceptic", "verify", "final", "review", "export")
LEDGER_STAGE = {"detect": 2, "read": 3, "sceptic": 4, "verify": 5, "final": 6, "review": 7}
STAGE_BY_NUMBER = {n: s for s, n in LEDGER_STAGE.items()}
FORCEABLE = ("ingest", "export")   # idempotent end to end; every other stage resumes from the ledger instead

FIXTURE_RUN_PREFIX = "fixture-"
FIXTURE_AS_OF = "20261208"
FIXTURE_NOW = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)   # the simulated "live" clock of stages 5–6
SIMULATED_MODEL_PREFIX = "fixture-sim/"
SIMULATED_REVIEWER = "SIMULADO"
# Not a secret: it only signs the simulated review of a fixture run. A live import uses DESPATCH_AUDIT_REVIEW_KEY.
FIXTURE_REVIEW_KEY = "fixture-simulated-review-key:not-a-secret:never-valid-for-live"
FIXTURE_ROUTING = {3: SIMULATED_MODEL_PREFIX + "reader", 4: SIMULATED_MODEL_PREFIX + "sceptic",
                   5: SIMULATED_MODEL_PREFIX + "quote-repair", 6: SIMULATED_MODEL_PREFIX + "adversary"}

STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS pipeline_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pipeline_stage (
  run_id TEXT NOT NULL, stage TEXT NOT NULL, mode TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('running', 'done', 'incomplete', 'waiting', 'failed')),
  attempts INT NOT NULL DEFAULT 0, started_at TEXT, finished_at TEXT, summary_json TEXT, error TEXT,
  PRIMARY KEY (run_id, stage));
CREATE TABLE IF NOT EXISTS pipeline_ingest (
  run_id TEXT NOT NULL, generation INT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('full', 'refresh')),
  targets_json TEXT, status TEXT NOT NULL CHECK (status IN ('running', 'done')), started_at TEXT, finished_at TEXT,
  PRIMARY KEY (run_id, generation));
"""


class PipelineError(RuntimeError):
    """A run cannot proceed; the message says what a human has to do."""


class LiveGateError(PipelineError):
    """A live run is refused before it starts: audit date, model routing, prices or budget sign-off."""


class ModeMismatchError(PipelineError):
    """Fixture and live data would be mixed."""


class StageIncomplete(PipelineError):
    """Items were left pending (infrastructure failures or reruns). Rerunning retries exactly those items."""

    def __init__(self, stage: str, message: str, summary: dict | None = None):
        super().__init__(f"stage {stage!r} incomplete: {message}")
        self.stage = stage
        self.summary = summary or {}


class AwaitingHumanReview(PipelineError):
    """Stage 7 waits for the CSV signed by the reviewing lawyer. Nothing is confirmed automatically."""


class RequestLogGateError(PipelineError):
    """G7: the run's request log shows a host off the allowlist (or cannot be trusted). Nothing is published."""


class StageFailed(PipelineError):
    def __init__(self, stage: str, cause: BaseException):
        super().__init__(f"stage {stage!r} failed: {type(cause).__name__}: {cause}")
        self.stage = stage
        self.cause = cause


@dataclass(frozen=True)
class RunConfig:
    mode: str
    run_id: str
    as_of: str                       # YYYYMMDD: the audit date D (R7)
    db_path: Path
    site_dir: Path
    fixtures_dir: Path = FIXTURE_DIR
    review_csv: Path | None = None   # live: the CSV signed by the reviewing lawyer
    budget_override: bool = False
    options: dict = field(default_factory=dict)   # live: budget sign-off ({"by", "reason"}); tests: knobs

    def __post_init__(self):
        if self.mode not in MODES:
            raise PipelineError(f"unknown mode {self.mode!r}; use one of {MODES}")
        audit_day = parse_as_of(self.as_of)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", self.run_id):
            raise PipelineError(f"run_id must be 1–64 characters of [A-Za-z0-9._-]: {self.run_id!r}")
        fixture_id = self.run_id.startswith(FIXTURE_RUN_PREFIX)
        if self.mode == "fixture" and not fixture_id:
            raise ModeMismatchError(f"fixture run IDs start with {FIXTURE_RUN_PREFIX!r}: {self.run_id!r}")
        if self.mode == "live" and (fixture_id or self.run_id.lower().startswith("fixture")):
            raise ModeMismatchError(f"live run IDs must not start with 'fixture': {self.run_id!r}")
        fixture_root = FIXTURE_LOCAL_DIR.resolve()
        if self.mode == "live":
            today = madrid_today()
            if audit_day > today:
                raise LiveGateError(f"as_of {self.as_of} is in the future (today in {MADRID} is {today:%Y%m%d})")
            if any(_is_within(p, fixture_root) or _has_fixture_part(p) for p in (self.db_path, self.site_dir)):
                raise ModeMismatchError("a live run cannot use a fixture directory for its database or its site")
            if self.review_csv is not None and _has_fixture_part(self.review_csv):
                raise ModeMismatchError("a live run cannot import a review CSV from a fixture directory")
        else:
            site_root = (ROOT / "site").resolve()
            if _is_within(self.db_path, site_root):
                raise ModeMismatchError("a fixture database never lives under site/")
            if _is_within(self.site_dir, site_root) and not is_site_data_target(self.site_dir):
                raise ModeMismatchError(f"a fixture run writes under site/ only into the git-ignored {SITE_DATA_DIR} "
                                        "(ask for it with `fixture --out site/es-ley`)")
            if Path(self.db_path).resolve() == config.DB_PATH.resolve():
                raise ModeMismatchError(f"{config.DB_PATH} is the live database; fixture runs use their own")
            if self.review_csv is not None:
                raise ModeMismatchError("fixture runs simulate the review; they never import a reviewer's CSV")

    @property
    def simulated(self) -> bool:
        return self.mode == "fixture"


def parse_as_of(as_of: str):
    """The audit date D (R7) as a real calendar date; ``YYYYMMDD`` only."""
    if not re.fullmatch(r"\d{8}", as_of or ""):
        raise PipelineError(f"as_of must be YYYYMMDD, got {as_of!r}")
    try:
        return datetime.strptime(as_of, "%Y%m%d").date()
    except ValueError:
        raise PipelineError(f"as_of {as_of!r} is not a calendar date") from None


def madrid_today():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(MADRID)).date()


def is_site_data_target(site_dir: Path) -> bool:
    """``site/es-ley`` (exported into its ``data/``) or ``site/es-ley/data`` itself: the git-ignored output."""
    resolved = Path(site_dir).resolve()
    return resolved in (LIVE_SITE_DIR.resolve(), SITE_DATA_DIR.resolve())


def _is_within(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root)
        return True
    except ValueError:
        return False


def _has_fixture_part(path: Path) -> bool:
    return bool({p.lower() for p in Path(path).resolve().parts} & {"fixture", "fixtures"})


def fixture_config(*, root: Path | None = None, fixtures_dir: Path = FIXTURE_DIR, run_id: str | None = None,
                   site_dir: Path | None = None, options: dict | None = None) -> RunConfig:
    """The offline demonstration: a pinned audit date, a deterministic run ID and its own directory. ``site_dir``
    is the explicitly requested export target (e.g. ``site/es-ley``); the database stays under ``root``."""
    base = Path(root) if root is not None else FIXTURE_LOCAL_DIR
    return RunConfig(mode="fixture", run_id=run_id or f"{FIXTURE_RUN_PREFIX}{FIXTURE_AS_OF}", as_of=FIXTURE_AS_OF,
                     db_path=base / "audit_es_fixture.sqlite3", site_dir=Path(site_dir) if site_dir else base / "site",
                     fixtures_dir=Path(fixtures_dir), options=dict(options or {}))


def live_config(*, as_of: str, run_id: str | None = None, db_path: Path | None = None, site_dir: Path | None = None,
                review_csv: Path | None = None, budget_override: bool = False, options: dict | None = None) -> RunConfig:
    return RunConfig(mode="live", run_id=run_id or f"mvp-{as_of}", as_of=as_of,
                     db_path=Path(db_path) if db_path else config.DB_PATH,
                     site_dir=Path(site_dir) if site_dir else LIVE_SITE_DIR,
                     review_csv=Path(review_csv) if review_csv else None, budget_override=budget_override,
                     options=dict(options or {}))


# ---------------------------------------------------------------- run state


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def open_db(cfg: RunConfig) -> sqlite3.Connection:
    """The §3.1 database (``store.Store`` creates it; ``ledger.ensure_schema`` is idempotent on top)."""
    from . import ledger, store
    Path(cfg.db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = store.Store(cfg.db_path).conn
    ledger.ensure_schema(conn)
    return conn


def ensure_state(conn: sqlite3.Connection, cfg: RunConfig) -> None:
    """Creates the pipeline tables and binds the database to one mode forever."""
    conn.executescript(STATE_SCHEMA)
    row = conn.execute("SELECT value FROM pipeline_meta WHERE key = 'mode'").fetchone()
    if row is None:
        has_runs = conn.execute("SELECT 1 FROM stage_event LIMIT 1").fetchone()
        if has_runs and cfg.mode == "fixture":
            raise ModeMismatchError(f"{cfg.db_path} already holds ledger rows from another tool; not binding it to fixture mode")
        conn.execute("INSERT INTO pipeline_meta (key, value) VALUES ('mode', ?)", (cfg.mode,))
        conn.commit()
    elif row[0] != cfg.mode:
        raise ModeMismatchError(f"{cfg.db_path} holds a {row[0]} run; refusing to use it for a {cfg.mode} run")
    other = conn.execute("SELECT DISTINCT mode FROM pipeline_stage WHERE run_id = ? AND mode != ?",
                         (cfg.run_id, cfg.mode)).fetchone()
    if other:
        raise ModeMismatchError(f"run {cfg.run_id!r} was started in {other[0]} mode")
    if cfg.mode == "live":
        from . import export
        evidence = [e for e in export.fixture_evidence(conn, cfg.run_id, None) if not e.startswith("pipeline_")]
        if evidence:
            raise ModeMismatchError(f"live run {cfg.run_id!r} carries fixture evidence: {'; '.join(evidence)}")


def stage_status(conn: sqlite3.Connection, run_id: str) -> dict[str, dict]:
    rows = conn.execute("SELECT stage, status, attempts, started_at, finished_at, summary_json, error "
                        "FROM pipeline_stage WHERE run_id = ?", (run_id,)).fetchall()
    return {r[0]: {"status": r[1], "attempts": r[2], "started_at": r[3], "finished_at": r[4],
                   "summary": json.loads(r[5]) if r[5] else None, "error": r[6]} for r in rows}


def _mark(conn: sqlite3.Connection, cfg: RunConfig, stage: str, status: str, *, summary=None, error=None) -> None:
    if status == "running":
        conn.execute(
            "INSERT INTO pipeline_stage (run_id, stage, mode, status, attempts, started_at) VALUES (?, ?, ?, 'running', 1, ?) "
            "ON CONFLICT (run_id, stage) DO UPDATE SET status = 'running', attempts = attempts + 1, "
            "started_at = excluded.started_at, finished_at = NULL, error = NULL",
            (cfg.run_id, stage, cfg.mode, _now()))
    else:
        conn.execute("UPDATE pipeline_stage SET status = ?, finished_at = ?, summary_json = ?, error = ? "
                     "WHERE run_id = ? AND stage = ?",
                     (status, _now(), json.dumps(summary, ensure_ascii=False, sort_keys=True, default=str)
                      if summary is not None else None, error, cfg.run_id, stage))
    conn.commit()


def _reopen(conn: sqlite3.Connection, cfg: RunConfig, from_stage: str, why: str) -> None:
    """Marks ``from_stage`` and every later stage as needing another pass (their done work stays in the ledger)."""
    for later in STAGES[STAGES.index(from_stage):]:
        conn.execute("UPDATE pipeline_stage SET status = 'incomplete', error = ? WHERE run_id = ? AND stage = ? "
                     "AND status = 'done'", (why, cfg.run_id, later))
    conn.commit()


def earliest_open_stage(conn: sqlite3.Connection, run_id: str, upto: int) -> int | None:
    """The first ledger stage (2..upto) that still has pending, incomplete or stale items."""
    from . import ledger
    for n in range(2, upto + 1):
        if n == 7:
            break
        if ledger.pending(conn, run_id, n):
            return n
    return None


def reconcile(conn: sqlite3.Connection, cfg: RunConfig) -> str | None:
    """A done stage whose items were invalidated later (e.g. Stage 5 saw a block change) is reopened."""
    state = stage_status(conn, cfg.run_id)
    done = [s for s in STAGES if state.get(s, {}).get("status") == "done" and s in LEDGER_STAGE and LEDGER_STAGE[s] < 7]
    if not done:
        return None
    n = earliest_open_stage(conn, cfg.run_id, max(LEDGER_STAGE[s] for s in done))
    if n is None:
        return None
    stage = reopen_target(n)
    _reopen(conn, cfg, stage, f"ledger has open items at stage {n}")
    return stage


def reopen_target(n: int) -> str:
    """Items open at stage 2 were sent back by Stage 5 (the upstream text changed): the local corpus is refreshed
    (Stage 1) before the detectors, their evidence and the prompts built from it run again."""
    return "ingest" if n == 2 else STAGE_BY_NUMBER[n]


class Backend(Protocol):
    def run_stage(self, stage: str, conn: sqlite3.Connection, cfg: RunConfig) -> dict: ...


Log = Callable[[str], None]


def run(cfg: RunConfig, *, stages: tuple[str, ...] | None = None, force: tuple[str, ...] = (),
        backend: Backend | None = None, log: Log = lambda _msg: None) -> dict:
    """Runs the requested stages in order (default: all) and returns {stage: summary}.

    A stage runs only after every earlier stage is done. A done stage is skipped unless it is idempotent and
    named in ``force`` (``ingest``, ``export``). Raises ``StageIncomplete``/``AwaitingHumanReview`` (a rerun or a
    human resumes) or ``StageFailed`` (a crash, recorded; rerunning resumes from the ledger). A live run is
    launched by this call itself (``run --live --as-of``); it first refuses a bad routing, price or sign-off.
    """
    wanted = tuple(stages or STAGES)
    unknown = [s for s in wanted + tuple(force) if s not in STAGES]
    if unknown:
        raise PipelineError(f"unknown stage(s): {', '.join(unknown)}")
    bad_force = [s for s in force if s not in FORCEABLE]
    if bad_force:
        raise PipelineError(f"only {', '.join(FORCEABLE)} can be forced; other stages resume from the ledger "
                            f"(asked: {', '.join(bad_force)})")
    if backend is None:
        backend = default_backend(cfg)
    preflight = getattr(backend, "preflight", None)
    if preflight is not None:
        preflight(cfg)   # before the database is touched and before any network or paid call
    conn = open_db(cfg)
    try:
        ensure_state(conn, cfg)
        reopened = reconcile(conn, cfg)
        if reopened:
            log(f"reopened {reopened}: the ledger has open items there")
        results: dict[str, dict] = {}
        for stage in STAGES:
            if stage not in wanted:
                continue
            state = stage_status(conn, cfg.run_id)
            missing = [s for s in STAGES[: STAGES.index(stage)] if state.get(s, {}).get("status") != "done"]
            if missing:
                raise PipelineError(f"cannot run {stage!r} before {', '.join(missing)} is done (run {cfg.run_id})")
            current = state.get(stage, {})
            if current.get("status") == "done" and stage not in force:
                log(f"{stage}: already done for {cfg.run_id}, skipped")
                results[stage] = {"skipped": True, **(current.get("summary") or {})}
                continue
            _mark(conn, cfg, stage, "running")
            started = time.monotonic()
            try:
                summary = backend.run_stage(stage, conn, cfg) or {}
                conn.commit()
                if stage in LEDGER_STAGE and LEDGER_STAGE[stage] < 7:
                    _check_closed(conn, cfg, stage, summary)
            except StageIncomplete as exc:
                conn.rollback()
                _mark(conn, cfg, stage, "incomplete", summary=exc.summary or None, error=str(exc))
                raise
            except AwaitingHumanReview as exc:
                conn.rollback()
                _mark(conn, cfg, stage, "waiting", error=str(exc))
                raise
            except BaseException as exc:  # recorded, then re-raised
                conn.rollback()
                _mark(conn, cfg, stage, "failed", error="".join(traceback.format_exception_only(type(exc), exc)).strip())
                if isinstance(exc, PipelineError):
                    raise
                raise StageFailed(stage, exc) from exc
            summary = {**summary, "seconds": round(time.monotonic() - started, 3)}
            _mark(conn, cfg, stage, "done", summary=summary)
            log(f"{stage}: done {json.dumps(summary, ensure_ascii=False, sort_keys=True, default=str)}")
            results[stage] = summary
        return results
    finally:
        conn.close()


def _check_closed(conn: sqlite3.Connection, cfg: RunConfig, stage: str, summary: dict) -> None:
    """A ledger stage is done only when no item is left open at it or above it."""
    n = LEDGER_STAGE[stage]
    first_open = earliest_open_stage(conn, cfg.run_id, n)
    if first_open is None:
        return
    from . import ledger
    open_items = ledger.pending(conn, cfg.run_id, first_open)
    kinds = sorted({p.status for p in open_items})
    if first_open == n:
        raise StageIncomplete(stage, f"{len(open_items)} item(s) {'/'.join(kinds)}; rerun to retry them "
                                     "(failures are never recorded as discards)", summary)
    earlier = reopen_target(first_open)
    _reopen(conn, cfg, earlier, f"{len(open_items)} item(s) sent back to stage {first_open} by {stage}")
    raise StageIncomplete(stage, f"{len(open_items)} item(s) were sent back to stage {first_open}; rerun the "
                                 f"pipeline: it resumes at {earlier!r}" +
                                 (" (refreshing their texts first)" if earlier == "ingest" else ""), summary)


def plan(cfg: RunConfig) -> dict:
    """What a run would do, without doing any of it (no database, network or model call)."""
    out = {
        "mode": cfg.mode, "run_id": cfg.run_id, "as_of": cfg.as_of, "db_path": str(cfg.db_path),
        "site_dir": str(cfg.site_dir), "stages": list(STAGES), "budget_override": cfg.budget_override,
    }
    if cfg.mode == "live":
        out["network"] = ["www.boe.es", "sede.agenciatributaria.gob.es", "model APIs (stages 3, 4, 5 repair, 6)"]
        out["budget_usd"] = config.audit_budget_usd() * (1.5 if cfg.budget_override else 1.0)
        out["human_review"] = ("stage 7 waits for the CSV signed by the reviewing lawyer (--review-csv); "
                               "nothing is confirmed automatically")
        out["publication"] = "draft export only; `export --release` is a separate human step; nothing is deployed"
        out["request_log"] = str(request_log_path(cfg))
        out["launch"] = (f"python -m despatch.audit.es run --live --as-of {cfg.as_of}"
                         + (f" --run-id {cfg.run_id}" if cfg.run_id != f"mvp-{cfg.as_of}" else ""))
        try:
            out["routing"] = {str(k): v for k, v in check_live_models(cfg).items()}
        except LiveGateError as exc:
            out["refused"] = str(exc)
    else:
        out["network"] = []
        out["simulated"] = ["model replies (stages 3, 4, 5 repair, 6)",
                            "live re-verification and corrigenda (stages 5–6: BOE block, indice, analisis, act.php "
                            "anchor, AEAT anchor, sumario)", "human review (stage 7, reviewer SIMULADO)"]
        out["fixtures_dir"] = str(cfg.fixtures_dir)
        out["corpus_dir"] = str(fixture_corpus_dir(cfg))
    return out


def status(cfg: RunConfig) -> dict:
    """Stage table, funnel and G1 problems for one run, read-only."""
    from . import ledger
    path = Path(cfg.db_path)
    if not path.exists():
        return {"run_id": cfg.run_id, "mode": cfg.mode, "db_path": str(path), "stages": {}, "exists": False}
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    try:
        has_state = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'pipeline_stage'").fetchone()
        stages = stage_status(conn, cfg.run_id) if has_state else {}
        mode = conn.execute("SELECT value FROM pipeline_meta WHERE key = 'mode'").fetchone() if has_state else None
        has_ledger = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'stage_event'").fetchone()
        funnel = ledger.funnel(conn, cfg.run_id) if has_ledger else None
        problems = ledger.check_invariants(conn, cfg.run_id, complete=False) if has_ledger else []
        return {"run_id": cfg.run_id, "mode": mode[0] if mode else None, "db_path": str(path), "exists": True,
                "stages": {s: stages.get(s, {"status": "pending"}) for s in STAGES}, "funnel": funnel,
                "invariant_problems": problems}
    finally:
        conn.close()


def with_review_csv(cfg: RunConfig, path: Path) -> RunConfig:
    return replace(cfg, review_csv=Path(path))


# ---------------------------------------------------------------- the stage backend


def request_log_path(cfg: RunConfig) -> Path:
    """The live run's G7 request log, beside its database (a fixture run sends no request and has none)."""
    from .live_source import run_log_path
    return run_log_path(cfg.db_path, cfg.run_id)


def fixture_corpus_dir(cfg: RunConfig) -> Path:
    return Path(cfg.options.get("corpus_dir") or config.FIXTURE_CORPUS_DIR)


class StageBackend:
    """Binds every stage to the sibling modules. The fixture and live variants differ only in their sources:
    which corpus client, which model adapters, which live source, and who reviews."""

    mode = "abstract"

    def run_stage(self, stage: str, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        if cfg.mode != self.mode:
            raise ModeMismatchError(f"{type(self).__name__} cannot run a {cfg.mode} run")
        return getattr(self, f"stage_{stage}")(conn, cfg)

    # -- stage 1
    def stage_ingest(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        raise NotImplementedError

    # -- stage 2
    def stage_detect(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        from . import detectors, ledger
        triaged = {item for (_lane, item) in ledger.item_states(conn, cfg.run_id)}
        if not triaged:
            result = detectors.run_stage2(conn, cfg.as_of, cfg.run_id, checked_at=self.clock_iso())
            return {"flags": len(result.flags), "lanes": result.counts()}
        # Re-entry: only the items a later stage sent back (incomplete markers at stage 2) and any new flag are
        # (re)triaged, so the valid downstream rows of every other item stay valid.
        reopened = {p.item_id: p.lane for p in ledger.pending(conn, cfg.run_id, 2)}
        flags = detectors.run(conn, cfg.as_of, run_id=cfg.run_id, checked_at=self.clock_iso())
        outcomes = detectors.triage(flags)
        fired = {f.flag_id for f in flags}
        todo = {f.flag_id for f in flags if f.flag_id in reopened or f.flag_id not in triaged}
        detectors.persist_flags(conn, [f for f in flags if f.flag_id in todo])
        rows = [t.ledger_row() for t in outcomes if t.flag_id in todo]
        rows += [(item, lane, "discarded", "no_longer_flagged") for item, lane in sorted(reopened.items())
                 if item not in fired]
        ledger.record_triage(conn, cfg.run_id, rows)
        return {"flags": len(flags), "retriaged": len(rows), "reopened": len(reopened)}

    # -- stages 3, 4, 5, 6
    def stage_read(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        from . import agents
        return agents.run_stage3(conn, cfg.run_id, audit_date=cfg.as_of, caller=self.caller(conn, cfg)).to_dict()

    def stage_sceptic(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        from . import agents
        return agents.run_stage4(conn, cfg.run_id, caller=self.caller(conn, cfg)).to_dict()

    def stage_verify(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        from . import verify
        return verify.run_stage5(conn, cfg.run_id, live=self.live_source(cfg), caller=self.caller(conn, cfg),
                                 now=self.clock()).to_dict()

    def stage_final(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        from . import novelty
        return novelty.run_stage6(conn, cfg.run_id, caller=self.caller(conn, cfg), corrigenda=self.live_source(cfg),
                                  now=self.clock()).to_dict()

    # -- stage 7 and the export
    def stage_review(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        raise NotImplementedError

    def stage_export(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        from . import export
        return export.export_for_pipeline(conn, cfg)

    # -- sources
    def caller(self, conn: sqlite3.Connection, cfg: RunConfig):
        raise NotImplementedError

    def live_source(self, cfg: RunConfig):
        raise NotImplementedError

    def clock(self) -> datetime | None:
        return None

    def clock_iso(self) -> str | None:
        now = self.clock()
        return now.strftime("%Y-%m-%dT%H:%M:%SZ") if now else None

    @staticmethod
    def _gate_g1(conn: sqlite3.Connection, cfg: RunConfig) -> None:
        from . import ledger
        problems = ledger.check_invariants(conn, cfg.run_id, complete=True, full_review=True)
        if problems:
            raise PipelineError("G1 funnel invariants fail after review: " + "; ".join(problems[:10]))


class FixtureBackend(StageBackend):
    """Offline: synthetic corpus, scripted model replies, recorded live responses, simulated review."""

    mode = "fixture"

    def __init__(self, *, adapter=None, live=None, now: datetime = FIXTURE_NOW,
                 model_hook: Callable[[Callable], Callable] | None = None):
        self._adapter = adapter
        self._model_hook = model_hook   # tests: wrap the scripted model, e.g. to inject a provider failure
        self._live = live
        self._now = now
        self._callers: dict[int, object] = {}

    def clock(self) -> datetime:
        return self._now

    def stage_ingest(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        from . import ingest
        corpus = fixture_corpus_dir(cfg)
        manifest = ingest.fixture_manifest(corpus)
        if manifest["ingest"]["as_of"] != cfg.as_of:
            raise PipelineError(f"fixture corpus is pinned to {manifest['ingest']['as_of']}, the run to {cfg.as_of}")
        gen = ingest_generation(conn, cfg)   # a refresh reloads the (unchanging) synthetic corpus: SIMULATED
        ingest.load_fixture_corpus(_store_on(conn, cfg), fixtures_dir=corpus)
        corpus_run = manifest["ingest"]["run_id"]
        row = conn.execute("SELECT started_at, corpus_count, list_sha256, flagship_blocks, flagship_expired_blocks "
                           "FROM snapshot WHERE run_id = ?", (corpus_run,)).fetchone()
        if row is None:
            raise PipelineError(f"the fixture corpus wrote no snapshot row for {corpus_run!r}")
        conn.execute("INSERT OR REPLACE INTO snapshot (run_id, started_at, corpus_count, list_sha256, flagship_blocks, "
                     "flagship_expired_blocks) VALUES (?, ?, ?, ?, ?, ?)", (cfg.run_id, *tuple(row)))
        if corpus_run != cfg.run_id:
            conn.execute("DELETE FROM snapshot WHERE run_id = ?", (corpus_run,))
        conn.commit()
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("norma", "relacion", "bloque", "version", "external_doc")}
        finish_generation(conn, cfg, gen["generation"])
        return {"corpus": str(corpus), "synthetic": True, "generation": gen["generation"], "kind": gen["kind"],
                **({"targets": gen["targets"]} if gen["targets"] else {}), **counts}

    def caller(self, conn: sqlite3.Connection, cfg: RunConfig):
        from . import agents
        key = id(conn)
        if key not in self._callers:
            adapter = self._adapter
            if adapter is None:
                model = ScriptedModel.load(cfg.fixtures_dir / "script.json", conn)
                adapter = agents.FixtureAdapter(self._model_hook(model) if self._model_hook else model)
            self._callers[key] = agents.build_caller(conn, adapters={"fixture": adapter}, routing=FIXTURE_ROUTING,
                                                     prices={SIMULATED_MODEL_PREFIX: (0.0, 0.0)},
                                                     run_like=FIXTURE_RUN_PREFIX + "%", env={})
        return self._callers[key]

    def live_source(self, cfg: RunConfig):
        from . import verify
        if self._live is None:
            self._live = verify.FixtureLiveSource(cfg.fixtures_dir / "live",
                                                  fetched_at=self._now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        return self._live

    def stage_review(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        """SIMULATED lawyer: decisions from ``script.json``, reviewer ``SIMULADO``, signed with the fixture key, then
        imported through the same signed-CSV path a real review takes (so the import's checks run)."""
        from . import ledger
        script = ScriptedModel.load(cfg.fixtures_dir / "script.json", conn)
        rows = ledger.review_rows(conn, cfg.run_id)
        if not rows:
            raise PipelineError("no Stage 6 survivors to review; the fixture demonstration needs at least one")
        reviewed_at = self._now.strftime("%Y-%m-%dT%H:%M:%SZ")
        for row in rows:
            decision = script.review_decision(row["item_id"])
            row.update(decision=decision["decision"], reviewer=SIMULATED_REVIEWER,
                       reason=decision.get("reason", ""), reviewed_at=reviewed_at)
        review_dir = Path(cfg.db_path).parent / "review"
        review_dir.mkdir(parents=True, exist_ok=True)
        path = review_dir / f"{cfg.run_id}.SIMULATED.csv"
        ledger.write_review_csv(path, rows)
        ledger.sign_review_csv(path, run_id=cfg.run_id, signed_by=SIMULATED_REVIEWER, key=FIXTURE_REVIEW_KEY,
                               signed_at=reviewed_at)
        result = ledger.import_review_csv(conn, cfg.run_id, path, key=FIXTURE_REVIEW_KEY)
        self._gate_g1(conn, cfg)
        return {"simulated": True, "reviewer": SIMULATED_REVIEWER, "csv": str(path), "reviewed": result.reviewed,
                "confirmed": result.confirmed, "rejected": result.rejected,
                "precision": ledger.precision_gate(conn, cfg.run_id)}


def _has_fts(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'version_fts'").fetchone()
    return bool(row and "fts5" in (row[0] or "").lower())


class LiveBackend(StageBackend):
    """Real sources: BOE and AEAT over HTTP, the pinned models, the lawyer's signed CSV."""

    mode = "live"

    def __init__(self, cfg: RunConfig | None = None, *, adapters=None, live=None, boe_client=None):
        # ``boe_client``: a ``BoeClient`` or a factory ``cache_dir -> BoeClient`` (tests; offline transports).
        self._adapters = adapters
        self._live = live
        self._boe_client = boe_client
        self._callers: dict[int, object] = {}
        self._stage: str | None = None

    def run_stage(self, stage: str, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        """Every stage runs under gate G7: whatever happened (done, incomplete, crashed), the run's request log is
        checked afterwards, and a breach fails the stage before anything later (the export above all) runs."""
        from .boe_client import HttpFetcher
        from .live_source import G7Violation, check_request_log
        self._stage = stage
        fetcher = getattr(self._live, "fetcher", None)
        if isinstance(fetcher, HttpFetcher):        # an injected HttpLiveSource logs to this run's file as well
            fetcher.log_path = request_log_path(cfg)
            fetcher.log_context.update(run_id=cfg.run_id, stage=stage)
        try:
            return super().run_stage(stage, conn, cfg)
        finally:
            try:
                check_request_log(request_log_path(cfg), run_id=cfg.run_id, hosts=config.allowed_hosts("mvp"))
            except G7Violation as exc:
                raise RequestLogGateError(str(exc)) from exc

    def preflight(self, cfg: RunConfig) -> dict[int, str]:
        """Refuses the run before the database, the network or a model is touched: pinned routing, a known price
        for every routed model, the budget sign-off, and the provider keys the real adapters will need."""
        routing = check_live_models(cfg)
        if self._adapters is None:
            from . import agents
            keys = {"mistral": "MISTRAL_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
            missing = sorted({keys[p] for p in map(agents.provider_for, routing.values())
                              if p in keys and not os.getenv(keys[p])})
            if missing:
                raise LiveGateError(f"set {', '.join(missing)} before a live run (checked before any network call)")
        return routing

    def stage_ingest(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        """Stage 1 for this run. Complete or incomplete, never partial-and-done: a failed request leaves the stage
        incomplete (retryable) and no paid stage starts. Payloads are cached per run and generation, so a retry
        reuses only this run's successful requests and a new run, or a refresh, fetches everything afresh."""
        from . import ingest
        from .boe_client import BoeError, MimeNotSupportedError
        gen = ingest_generation(conn, cfg)
        db = _store_on(conn, cfg)
        client = self._client(ingest_cache_dir(cfg, gen["generation"]), cfg)
        summary: dict = {"generation": gen["generation"], "kind": gen["kind"]}
        try:
            if gen["kind"] == "full":
                ingest.ingest_relation_dictionary(client, db)
                listed = ingest.ingest_list(client, db, run_id=cfg.run_id)
                summary.update(rows=getattr(listed, "rows", None), drift=getattr(listed, "drift", None))
                swept = ingest.ingest_sweep(client, db, run_id=cfg.run_id)
            else:   # Stage 5 saw these texts change upstream: re-pull them, then re-detect from the new corpus
                summary["targets"] = gen["targets"]
                swept = ingest.ingest_sweep(client, db, gen["targets"]["norms"], run_id=cfg.run_id)
            texts = ingest.ingest_texts(client, db, run_id=cfg.run_id, on=cfg.as_of)
            if gen["kind"] == "full" or gen["targets"].get("external"):
                summary["aeat_sections"] = ingest.ingest_aeat(client, db)
        except MimeNotSupportedError:
            raise                                      # a configuration error, not a transient one: StageFailed
        except (BoeError, OSError) as exc:
            raise StageIncomplete("ingest", f"{type(exc).__name__}: {exc}; rerun retries (this run's successful "
                                            "requests are reused)", summary) from exc
        finally:
            if not isinstance(self._boe_client, ingest.BoeClient):
                client.close()
        failed = {**{f"sweep:{k}": v for k, v in (swept.failed or {}).items()},
                  **{f"texts:{k}": v for k, v in (texts.failed or {}).items()}}
        summary.update(swept=len(swept.done), flagship_blocks=texts.snapshot_blocks,
                       flagship_expired_blocks=texts.snapshot_expired_blocks)
        if failed:
            summary["failed"] = dict(sorted(failed.items()))
            raise StageIncomplete("ingest", f"{len(failed)} norm(s) failed ({', '.join(sorted(failed)[:5])}); the corpus "
                                            "is incomplete, so no later stage runs; rerun retries them", summary)
        finish_generation(conn, cfg, gen["generation"])
        return summary

    def _client(self, cache_dir: Path, cfg: RunConfig):
        """Stage 1's BOE/AEAT client. Whatever its origin (an injected one too), its fetcher logs every request
        to this run's G7 log, tagged with the run and stage."""
        from . import ingest
        from .boe_client import HttpCache, HttpFetcher
        if isinstance(self._boe_client, ingest.BoeClient):
            client = self._boe_client
        elif callable(self._boe_client):
            client = self._boe_client(cache_dir)
        else:
            client = ingest.BoeClient(HttpFetcher(hosts=config.allowed_hosts("mvp"), cache=HttpCache(cache_dir)),
                                      use_cache=True)
        client.fetcher.log_path = request_log_path(cfg)
        client.fetcher.log_context.update(run_id=cfg.run_id, stage=self._stage or "ingest")
        return client

    def caller(self, conn: sqlite3.Connection, cfg: RunConfig):
        from . import agents
        key = id(conn)
        if key not in self._callers:
            guard = {}
            if cfg.budget_override:
                signoff = cfg.options.get("budget_signoff") or {}
                guard = {"override": True, "signoff": signoff, "signoff_log": config.DATA_DIR / "budget_signoffs.jsonl"}
            self._callers[key] = agents.build_caller(conn, adapters=self._adapters, **guard)
        return self._callers[key]

    def live_source(self, cfg: RunConfig):
        """Stages 5–6: the shared ``HttpFetcher`` code path, logging to this run's G7 log (never cached)."""
        if self._live is None:
            from .live_source import HttpLiveSource
            self._live = HttpLiveSource(allowed_hosts=config.allowed_hosts("mvp"), log_path=request_log_path(cfg),
                                        log_context={"run_id": cfg.run_id, "stage": self._stage})
        return self._live

    def stage_review(self, conn: sqlite3.Connection, cfg: RunConfig) -> dict:
        """Never decides anything: writes the blank CSV for the lawyer, or imports the one they signed."""
        from . import export, ledger
        if cfg.review_csv is None:
            blank = Path(cfg.db_path).parent / "review" / f"{cfg.run_id}.csv"
            if not blank.exists():
                export.write_review_csv(conn, cfg.run_id, blank)
            raise AwaitingHumanReview(
                f"stage 7 needs the reviewing lawyer: fill {blank} (decision, reviewer initials, reason), sign it with "
                f"`python -m despatch.audit.es sign-review --csv {blank} --run-id {cfg.run_id} --signed-by <initials>` "
                "on the reviewer's machine, then rerun with --review-csv <signed csv>")
        _refuse_simulated_csv(cfg.review_csv)
        result = ledger.import_review_csv(conn, cfg.run_id, cfg.review_csv)
        self._gate_g1(conn, cfg)
        return {"simulated": False, "csv": str(cfg.review_csv), "signed_by": result.signed_by,
                "reviewed": result.reviewed, "confirmed": result.confirmed, "rejected": result.rejected,
                "precision": ledger.precision_gate(conn, cfg.run_id)}


def _store_on(conn: sqlite3.Connection, cfg: RunConfig):
    import threading

    from . import store
    db = store.Store.__new__(store.Store)
    db.path, db.conn, db.fts, db._lock = cfg.db_path, conn, _has_fts(conn), threading.RLock()
    return db


def _refuse_simulated_csv(path: Path) -> None:
    text = Path(path).read_text(encoding="utf-8-sig")
    for row in csv.DictReader(io.StringIO(text)):
        if (row.get("reviewer") or "").strip().upper() == SIMULATED_REVIEWER:
            raise ModeMismatchError(f"{path} carries the simulated reviewer {SIMULATED_REVIEWER!r}; a live run "
                                    "only imports a real reviewer's decisions")


def default_backend(cfg: RunConfig) -> StageBackend:
    if cfg.mode == "fixture":
        return FixtureBackend()
    return LiveBackend(cfg)


# ---------------------------------------------------------------- live preflight and Stage 1 generations


def check_live_models(cfg: RunConfig, env=None) -> dict[int, str]:
    """Pinned model per stage (no ``*-latest``), a provider and a price for each, and the budget sign-off."""
    from . import agents
    env = os.environ if env is None else env
    try:
        routing = agents.resolve_routing(env=env)
        prices = agents.load_prices(env)
        for model in routing.values():
            agents.provider_for(model)
            agents.price_for(model, prices)
    except (ValueError, json.JSONDecodeError) as exc:   # RoutingError, PriceUnknownError, a bad price table
        raise LiveGateError(f"live run refused before any call: {exc}") from None
    if cfg.budget_override:
        signoff = cfg.options.get("budget_signoff") or {}
        if not (str(signoff.get("by") or "").strip() and str(signoff.get("reason") or "").strip()):
            raise LiveGateError("a budget override needs a sign-off: --signoff-by <initials> --signoff-reason <text>")
    return routing


def refresh_targets(conn: sqlite3.Connection, run_id: str) -> dict:
    """What Stage 5 sent back to Stage 2: the BOE norms their flags quote or cite, and whether AEAT text is among them."""
    from . import ledger
    norms: set[str] = set()
    external = False
    items = ledger.pending(conn, run_id, 2)
    for item in items:
        row = conn.execute("SELECT payload_json FROM flag WHERE flag_id = ?", (item.item_id,)).fetchone()
        payload = json.loads(row[0] or "{}") if row else {}
        for ref in [payload.get("source") or {}, *(payload.get("targets") or [])]:
            if isinstance(ref, dict) and ref.get("identificador"):
                norms.add(ref["identificador"])
        external = external or bool(payload.get("external"))
    return {"items": sorted(p.item_id for p in items), "norms": sorted(norms), "external": external}


def ingest_generation(conn: sqlite3.Connection, cfg: RunConfig) -> dict:
    """The Stage 1 generation to (re)run: the unfinished one (a retry), a refresh of what Stage 5 sent back, or a
    new full ingest (first run, or ``--force ingest``)."""
    conn.executescript(STATE_SCHEMA)
    row = conn.execute("SELECT generation, kind, targets_json, status FROM pipeline_ingest WHERE run_id = ? "
                       "ORDER BY generation DESC LIMIT 1", (cfg.run_id,)).fetchone()
    if row is not None and row[3] == "running":
        return {"generation": row[0], "kind": row[1], "targets": json.loads(row[2] or "{}")}
    targets = refresh_targets(conn, cfg.run_id) if row is not None else {"items": []}
    gen = {"generation": (row[0] + 1) if row else 1, "kind": "refresh" if targets["items"] else "full",
           "targets": targets if targets["items"] else {}}
    conn.execute("INSERT INTO pipeline_ingest (run_id, generation, kind, targets_json, status, started_at) "
                 "VALUES (?, ?, ?, ?, 'running', ?)",
                 (cfg.run_id, gen["generation"], gen["kind"], json.dumps(gen["targets"], sort_keys=True), _now()))
    conn.commit()
    return gen


def finish_generation(conn: sqlite3.Connection, cfg: RunConfig, generation: int) -> None:
    conn.execute("UPDATE pipeline_ingest SET status = 'done', finished_at = ? WHERE run_id = ? AND generation = ?",
                 (_now(), cfg.run_id, generation))
    conn.commit()


def ingest_cache_dir(cfg: RunConfig, generation: int) -> Path:
    """HTTP cache of one run's generation: never shared with another run, never reused by a refresh."""
    return Path(cfg.db_path).parent / "http_cache" / "runs" / cfg.run_id / f"g{generation}"


# ---------------------------------------------------------------- the scripted (simulated) model


_SENTENCE_END = re.compile(r"(?<=[.;:])\s+")


def sentences(text: str, *, min_chars: int = 20) -> list[str]:
    """Verbatim substrings of ``text`` split after ``.``, ``;`` or ``:``; only those of at least ``min_chars``."""
    out, pos = [], 0
    for match in _SENTENCE_END.finditer(text):
        out.append(text[pos:match.start()])
        pos = match.end()
    out.append(text[pos:])
    return [s.strip() for s in out if len(s.strip()) >= min_chars]


def pick_quote(text: str, contains: str | None = None, *, max_chars: int = 400) -> str | None:
    """A verbatim passage of ``text``: the first sentence (containing ``contains`` when given), cut on a word."""
    body = text.strip().strip("…").strip()
    candidates = sentences(body)
    if contains:
        candidates = [c for c in candidates if contains in c]
    if not candidates:
        return None
    quote = candidates[0]
    if len(quote) > max_chars:
        quote = quote[:quote.rfind(" ", 0, max_chars)].rstrip(" ,;:")
    return quote


class ScriptedModel:
    """Simulated model replies for the fixture run (``tests/audit_es/fixtures/pipeline/script.json``).

    Each case matches a Stage 2 flag by its detector and its source block / AEAT section / first target, read
    from the ``flag`` table, and says what the reader, the sceptic and the adversary answer and what the
    simulated reviewer decides. Quotes are never written in the script: they are copied verbatim out of the texts
    the stage was given, so the real quote guard, receipts and deep-link checks decide whether they hold.
    Flags no case matches get the ``default`` answers (the reader finds no defect).
    """

    def __init__(self, script: dict, describe: Callable[[str], dict]):
        self.script = script
        self.describe = describe
        self.calls: list[tuple[int, str, str]] = []

    @classmethod
    def load(cls, path: Path, conn: sqlite3.Connection) -> "ScriptedModel":
        script = json.loads(Path(path).read_text(encoding="utf-8"))

        def describe(item_id: str) -> dict:
            row = conn.execute("SELECT detector, payload_json FROM flag WHERE flag_id = ?", (item_id,)).fetchone()
            if row is None:
                return {"detector": None}
            payload = json.loads(row[1] or "{}")
            src = payload.get("source") or {}
            tgt = (payload.get("targets") or [{}])[0] or {}
            ext = payload.get("external") or {}
            return {"detector": row[0],
                    "source": f"{src.get('identificador')}/{src.get('id_bloque')}" if src.get("identificador") else None,
                    "target": f"{tgt.get('identificador')}/{tgt.get('id_bloque')}" if tgt.get("identificador") else None,
                    "external": ext.get("segment_id"), "label": (payload.get("evidence") or {}).get("label")}
        return cls(script, describe)

    def case_for(self, item_id: str) -> dict:
        desc = self.describe(item_id)
        for case in self.script.get("cases", []):
            if all(desc.get(k) == v for k, v in case.get("match", {}).items()):
                return case
        return {"id": "default", **self.script.get("default", {})}

    def review_decision(self, item_id: str) -> dict:
        case = self.case_for(item_id)
        return case.get("review") or self.script.get("default", {}).get("review") or {"decision": "confirmed"}

    def __call__(self, request) -> dict:
        case = self.case_for(request.item_id)
        self.calls.append((request.stage, request.item_id, case.get("id", "?")))
        payload = json.loads(request.user)
        reply = {3: self._reader, 4: self._sceptic, 5: self._repair, 6: self._adversary}[request.stage](case, payload)
        return {**reply, "_model": f"{SIMULATED_MODEL_PREFIX}{case.get('id', 'default')}"}

    @staticmethod
    def _reader(case: dict, pkg: dict) -> dict:
        spec = case.get("reader") or {"is_defect": False}
        base = {"detector": spec.get("detector") or pkg.get("detector") or "", "category": spec.get("category", "remision_erronea"),
                "severity": spec.get("severity", "S3"), "title_es": spec.get("title_es", "Sin defecto (simulación)"),
                "explanation_es": spec.get("explanation_es", "Lector simulado: no aprecia defecto en el texto."),
                "quotes": [], "is_defect": bool(spec.get("is_defect", False)), "confidence": spec.get("confidence", "media")}
        if not base["is_defect"]:
            return base
        quotes = []
        for want in spec.get("quotes") or [{"role": "defective"}]:
            for src in pkg.get("fuentes", []):
                role_ok = src.get("defectuoso") if want.get("role") == "defective" else src.get("rol") == want.get("role")
                if not role_ok:
                    continue
                text = pick_quote(src.get("texto") or "", want.get("contains"))
                if text:
                    quotes.append({"url": src["url"], "text": text})
                    break
        base["quotes"] = quotes[:3]
        return base

    @staticmethod
    def _sceptic(case: dict, data: dict) -> dict:
        spec = case.get("sceptic") or {}
        refute = spec.get("refute")
        answers = []
        for trap in data.get("trampas_a_responder", []):
            answer = {"trap_id": trap["trap_id"], "applies": False, "evidence_quote": ""}
            if refute and refute.get("trap_id") == trap["trap_id"]:
                corpus = [s.get("texto") or "" for s in data.get("paquete", {}).get("fuentes", [])]
                corpus += [s.get("notas_editoriales_no_son_ley") or "" for s in data.get("paquete", {}).get("fuentes", [])]
                evidence = next((q for q in (pick_quote(t, refute.get("evidence_contains")) for t in corpus) if q), "")
                answer.update(applies=bool(evidence), evidence_quote=evidence)
            answers.append(answer)
        return {"answers": answers, "verdict": "stands", "no_defect_quote": "", "note": "escéptico simulado"}

    @staticmethod
    def _repair(case: dict, data: dict) -> dict:
        return {"url": data.get("url", ""), "text": pick_quote(data.get("texto_vigente") or "") or ""}

    @staticmethod
    def _adversary(case: dict, data: dict) -> dict:
        spec = case.get("adversary") or {"argument_fails": True}
        best = spec.get("best_argument", "Argumento simulado: la remisión podría resolverse por interpretación sistemática.")
        if not spec.get("argument_fails", True):
            return {"best_argument": best, "argument_fails": False, "rebuttal_url": "", "rebuttal_quote": ""}
        live = {t["url"]: t["texto"] for t in data.get("textos_vigentes", [])}
        for quote in (data.get("hallazgo") or {}).get("quotes", []):
            if quote.get("url") in live and quote.get("text") and quote["text"] in live[quote["url"]]:
                return {"best_argument": best, "argument_fails": True, "rebuttal_url": quote["url"],
                        "rebuttal_quote": quote["text"]}
        url, text = next(iter(sorted(live.items())), ("", ""))
        return {"best_argument": best, "argument_fails": True, "rebuttal_url": url, "rebuttal_quote": pick_quote(text) or ""}


# ---------------------------------------------------------------- the recorded "live" responses (fixture only)

_BLOQUE_RE = re.compile(r"<bloque\b[^>]*\bid=\"([^\"]+)\"[^>]*>.*?</bloque>", re.DOTALL)
LIVE_NOTE = ("SIMULATED live response for the offline fixture pipeline, derived from the SYNTHETIC corpus in "
             "tests/audit_es/fixtures/corpus. Not recorded from BOE or AEAT. Never quote as law.")


def _load_overrides(corpus_dir: Path, out_dir: Path) -> list[dict]:
    path = Path(out_dir).parent / "live_overrides.json"
    return json.loads(path.read_text(encoding="utf-8")).get("edits", []) if path.exists() else []


def build_live_fixture(corpus_dir: Path, out_dir: Path, *, overrides: list[dict] | None = None) -> list[str]:
    """Writes the ``verify.FixtureLiveSource`` tree that stands in for BOE and AEAT during a fixture run.

    S6 blocks are the corpus ``/texto`` ``<bloque>`` elements, byte for byte; ``/texto/indice`` and ``/analisis``
    are the corpus payloads (so nothing changed since the snapshot); ``act.php`` pages hold one anchor ``<div>``
    per block with the redacción published by ``p``; AEAT pages are the corpus manual pages; the sumario is the
    corpus's 2026-12-08 issue. ``overrides`` (default: ``live_overrides.json`` next to ``out_dir``) are exact
    find/replace edits that simulate a change since the snapshot; each must match exactly once.
    Deterministic: regenerating over an unchanged corpus rewrites identical bytes.
    """
    from . import xmltext
    corpus_dir, out_dir = Path(corpus_dir), Path(out_dir)
    manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    files: dict[str, bytes] = {}
    for texto in sorted((corpus_dir / "boe" / "texto").glob("*.xml")):
        ident = texto.stem
        raw = texto.read_text(encoding="utf-8")
        pages: dict[str, list[str]] = {}
        blocks = []
        for match in _BLOQUE_RE.finditer(raw):
            id_bloque, element = match.group(1), match.group(0)
            files[f"block/{ident}/{id_bloque}.xml"] = (
                f'<?xml version="1.0" encoding="utf-8"?>\n<!-- {LIVE_NOTE} -->\n<response>\n'
                f"  <status><code>200</code><text>ok</text></status>\n  <data>\n    {element}\n  </data>\n</response>\n"
            ).encode("utf-8")
            parsed = xmltext.parse_bloque(element.encode("utf-8"))
            blocks.append(parsed)
            for v in parsed.versions:
                for p in (v.fecha_publicacion, v.fecha_vigencia):
                    if p:
                        pages.setdefault(p, [])
        for p in sorted(pages):
            body = []
            for parsed in blocks:
                shown = [v for v in parsed.versions if v.fecha_vigencia and v.fecha_publicacion and v.fecha_publicacion <= p]
                if not shown or (parsed.fecha_caducidad and parsed.fecha_caducidad <= p):
                    continue   # act.php omits anchors of expired blocks (R7)
                v = max(shown, key=lambda x: (x.fecha_publicacion, x.fecha_vigencia, x.seq))
                pending = " [No vigente aún]" if v.fecha_vigencia > p else ""
                body.append(f'<div id="{html.escape(parsed.id_bloque)}" class="bloque">'
                            f'<h5 class="articulo">{html.escape(parsed.titulo or parsed.id_bloque)}{pending}</h5>'
                            f'<p class="parrafo">{html.escape(v.text)}</p></div>')
            files[f"act/{ident}/{p}.html"] = (
                f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{ident} ({p})</title></head><body>\n"
                f"<!-- {LIVE_NOTE} -->\n" + "\n".join(body) + "\n</body></html>\n").encode("utf-8")
    for kind in ("indice", "analisis"):
        for path in sorted((corpus_dir / "boe" / kind).glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            data["_fixture"] = LIVE_NOTE
            files[f"{kind}/{path.name}"] = (json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")
    sumario = corpus_dir / "boe" / "sumario" / f"{manifest['ingest']['as_of']}_list.json"
    if sumario.exists():
        data = json.loads(sumario.read_text(encoding="utf-8"))
        data["_fixture"] = LIVE_NOTE
        files[f"sumario/{manifest['ingest']['as_of']}.json"] = (
            json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")
    for entry in manifest.get("entries", []):
        url = entry.get("url", "")
        if url.startswith(config.AEAT_BASE) and entry.get("file"):
            name = hashlib.sha1(url.split("#", 1)[0].encode("utf-8")).hexdigest()
            files[f"external/{name}.html"] = (corpus_dir / entry["file"]).read_bytes()
    for edit in (overrides if overrides is not None else _load_overrides(corpus_dir, out_dir)):
        rel = edit["file"]
        if rel not in files:
            raise PipelineError(f"live override names {rel!r}, which the corpus does not produce")
        text = files[rel].decode("utf-8")
        if text.count(edit["find"]) != 1:
            raise PipelineError(f"live override for {rel!r}: {edit['find']!r} must occur exactly once")
        files[rel] = text.replace(edit["find"], edit["replace"]).encode("utf-8")
    out_dir.mkdir(parents=True, exist_ok=True)
    for rel, data in sorted(files.items()):
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
    return sorted(files)
