"""End-to-end pipeline and CLI (§3, §8): the offline fixture demonstration and the gated live path.

Everything here is offline. The fixture run reads the synthetic corpus (tests/audit_es/fixtures/corpus), the
scripted model replies and the simulated live responses in tests/audit_es/fixtures/pipeline/. The live-path tests
inject the same offline sources into ``LiveBackend`` to prove its gates (date, pinned models and prices, complete
Stage 1 before paid stages, no automatic confirmation, no simulated reviewer, no fixture evidence) without any
network or paid call.
"""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from despatch.audit.es import __main__ as cli
from despatch.audit.es import agents, ledger, verify
from despatch.audit.es import pipeline as P

ROOT = Path(__file__).resolve().parents[2]
LIVE_FIXTURE = P.FIXTURE_DIR / "live"
REVIEW_KEY = "test-review-key"
PINNED_MODELS = {
    "DESPATCH_AUDIT_READER_MODEL": "mistral-medium-2508", "DESPATCH_AUDIT_SCEPTIC_MODEL": "mistral-large-2512",
    "DESPATCH_AUDIT_VERIFY_MODEL": "mistral-medium-2508", "DESPATCH_AUDIT_FINAL_MODEL": "mistral-large-2512",
}
LAU_ITEM = "REF-NULL-2dfd%"   # the LAU a2-2 flag of the synthetic corpus


def _rows(db: Path, sql: str, args=()) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return [tuple(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def _ledger_snapshot(db: Path) -> list[tuple]:
    return _rows(db, "SELECT run_id, attempt, lane, stage, item_id, outcome, reason, reviewer, model FROM stage_event "
                     "ORDER BY run_id, lane, item_id, stage, attempt")


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-es-pipeline-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def fixture_cfg(self, name: str = "fx", fixtures_dir: Path = P.FIXTURE_DIR) -> P.RunConfig:
        return P.fixture_config(root=self.tmp / name, fixtures_dir=fixtures_dir)

    def copy_fixtures(self) -> Path:
        """A private copy of tests/audit_es/fixtures/pipeline/ that a test may alter."""
        target = self.tmp / "fixtures-copy"
        shutil.copytree(P.FIXTURE_DIR, target)
        return target


class FixtureDemonstrationTest(PipelineCase):
    """The offline build runs every stage of both MVP lanes and labels everything simulated."""

    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp(prefix="audit-es-fixture-"))
        cls.cfg = P.fixture_config(root=cls.shared)
        cls.results = P.run(cls.cfg)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.shared, ignore_errors=True)

    def test_every_stage_done_and_g1_holds(self):
        state = P.status(self.cfg)
        self.assertEqual({s: v["status"] for s, v in state["stages"].items()}, {s: "done" for s in P.STAGES})
        self.assertEqual(state["invariant_problems"], [])
        conn = sqlite3.connect(self.cfg.db_path)
        try:
            self.assertEqual(ledger.check_invariants(conn, self.cfg.run_id, complete=True, full_review=True), [])
        finally:
            conn.close()

    def test_both_lanes_reach_every_stage_with_real_discards(self):
        funnel = P.status(self.cfg)["funnel"]
        statute, detector = funnel["lanes"]["statute"], funnel["lanes"]["detector"]
        for n in ("2", "3", "4", "5", "6", "7"):
            self.assertGreater(statute[n].get("in", 0), 0, f"statute lane empty at stage {n}")
        self.assertGreater(detector["2"]["in"], 0)
        self.assertEqual(detector["3"]["in"], detector["2"]["survived"])
        reasons = funnel["discard_reasons"]
        self.assertIn("no_defect", reasons["3"])
        self.assertIn("T02", reasons["4"])
        self.assertIn("deep_link:quote_not_in_anchor", reasons["5"])   # pipeline/live_overrides.json
        self.assertIn("adversary_upheld", reasons["6"])

    def test_lane_b_and_lane_a_findings_published_with_receipts(self):
        findings = json.loads((self.cfg.site_dir / "data" / "findings.json").read_text(encoding="utf-8"))
        self.assertTrue(findings["fixture"])
        ids = [f["finding_id"] for f in findings["findings"]]
        self.assertTrue(any(i.startswith("ES-GUIA-") for i in ids), ids)   # Lane B: AEAT manual vs LIRPF
        self.assertTrue(any(i.startswith("ES-REF-") for i in ids), ids)    # Lane A: statute text
        conn = sqlite3.connect(self.cfg.db_path)
        try:
            records = [ledger.load_finding(conn, i) for i in ids]
        finally:
            conn.close()
        rules = {r.finding.finding_id: {rc.deep_link_rule for rc in r.verification.receipts} for r in records}
        self.assertTrue(any("external" in v for v in rules.values()), rules)              # AEAT anchor checked
        self.assertTrue(any(v & {"fecha_publicacion", "fecha_vigencia"} for v in rules.values()), rules)   # act.php
        for record in records:
            self.assertTrue(all(rc.deep_link_ok for rc in record.verification.receipts))
            self.assertTrue(verify.verify_receipts(record))

    def test_simulation_is_labelled_everywhere(self):
        db = self.cfg.db_path
        self.assertEqual(_rows(db, "SELECT value FROM pipeline_meta WHERE key='mode'"), [("fixture",)])
        self.assertTrue(self.cfg.run_id.startswith(P.FIXTURE_RUN_PREFIX))
        models = {m for (m,) in _rows(db, "SELECT DISTINCT model FROM stage_event WHERE model IS NOT NULL")}
        self.assertTrue(models and all(m.startswith(P.SIMULATED_MODEL_PREFIX) for m in models), models)
        reviewers = {r for (r,) in _rows(db, "SELECT DISTINCT reviewer FROM stage_event WHERE stage = 7")}
        self.assertEqual(reviewers, {P.SIMULATED_REVIEWER})
        self.assertEqual(_rows(db, "SELECT COALESCE(SUM(cost_usd), 0) FROM stage_event"), [(0.0,)])
        manifest = json.loads((self.cfg.site_dir / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["mode"], manifest["fixture"], manifest["release"]), ("fixture", True, False))
        self.assertIn("Disallow: /", (self.cfg.site_dir / "robots.txt").read_text(encoding="utf-8"))
        review_csv = Path(self.results["review"]["csv"])
        self.assertIn("SIMULATED", review_csv.name)

    def test_fixture_database_can_never_feed_a_live_export(self):
        from despatch.audit.es import export
        with self.assertRaises(export.ExportError):
            export.export_site(self.cfg.db_path, self.tmp / "live-site", run_id=self.cfg.run_id, mode="live")
        self.assertFalse((self.tmp / "live-site").exists())

    def test_repeat_is_a_noop(self):
        before = _ledger_snapshot(self.cfg.db_path)
        manifest = (self.cfg.site_dir / "MANIFEST.json").read_bytes()
        again = P.run(self.cfg)
        self.assertTrue(all(v.get("skipped") for v in again.values()))
        self.assertEqual(_ledger_snapshot(self.cfg.db_path), before)
        self.assertEqual((self.cfg.site_dir / "MANIFEST.json").read_bytes(), manifest)


class FailureSafetyTest(PipelineCase):
    def test_live_source_failure_leaves_items_incomplete_then_retry_completes(self):
        fixtures = self.copy_fixtures()
        (fixtures / "live" / "failures.json").write_text(
            json.dumps({"block/BOE-A-1994-26003/a2-2": "timeout"}), encoding="utf-8")
        cfg = self.fixture_cfg(fixtures_dir=fixtures)
        with self.assertRaises(P.StageIncomplete) as ctx:
            P.run(cfg)
        self.assertEqual(ctx.exception.stage, "verify")
        state = P.status(cfg)
        self.assertEqual(state["stages"]["verify"]["status"], "incomplete")
        self.assertEqual(state["stages"]["final"]["status"], "pending")
        # The failure is an incomplete marker, never a discard, and nothing downstream ran.
        rows = _rows(cfg.db_path, "SELECT outcome, reason FROM stage_event WHERE stage = 5 AND item_id LIKE ?",
                     (LAU_ITEM,))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][1].startswith(ledger.INCOMPLETE_PREFIX), rows)
        conn = sqlite3.connect(cfg.db_path)
        try:
            self.assertEqual([(p.item_id[:13], p.status) for p in ledger.pending(conn, cfg.run_id, 5)],
                             [("REF-NULL-2dfd", "incomplete")])
        finally:
            conn.close()
        self.assertNotIn("incomplete", json.dumps(state["funnel"]["discard_reasons"]))
        self.assertFalse(cfg.site_dir.exists())
        (fixtures / "live" / "failures.json").unlink()
        P.run(cfg)
        self.assertEqual(P.status(cfg)["stages"]["export"]["status"], "done")
        self.assertEqual(self._published(cfg), self._published_clean())

    def test_model_failure_leaves_item_incomplete_then_retry_completes(self):
        tripped = []

        def hook(model):
            def flaky(request):
                if request.stage == 3 and request.item_id.startswith("REF-DER") and not tripped:
                    tripped.append(request.item_id)
                    return {"_raise": "provider timeout"}
                return model(request)
            return flaky

        cfg = self.fixture_cfg()
        with self.assertRaises(P.StageIncomplete) as ctx:
            P.run(cfg, backend=P.FixtureBackend(model_hook=hook))
        self.assertEqual(ctx.exception.stage, "read")
        self.assertEqual(len(tripped), 1)
        conn = sqlite3.connect(cfg.db_path)
        try:
            open3 = ledger.pending(conn, cfg.run_id, 3)
        finally:
            conn.close()
        self.assertEqual([p.item_id for p in open3], tripped)
        self.assertEqual(open3[0].status, "incomplete")
        P.run(cfg, backend=P.FixtureBackend(model_hook=hook))
        self.assertEqual(self._published(cfg), self._published_clean())

    def test_crash_is_recorded_and_rerun_resumes(self):
        class Crashing(P.FixtureBackend):
            def stage_sceptic(self, conn, cfg):
                raise RuntimeError("disk full")
        cfg = self.fixture_cfg()
        with self.assertRaises(P.StageFailed):
            P.run(cfg, backend=Crashing())
        state = P.status(cfg)["stages"]
        self.assertEqual(state["sceptic"]["status"], "failed")
        self.assertIn("disk full", state["sceptic"]["error"])
        self.assertEqual(state["read"]["status"], "done")
        P.run(cfg)
        self.assertEqual(P.status(cfg)["stages"]["sceptic"]["attempts"], 2)
        self.assertEqual(self._published(cfg), self._published_clean())

    def test_stage5_invalidation_reopens_detect_and_rerun_converges(self):
        fixtures = self.copy_fixtures()
        indice = fixtures / "live" / "indice" / "BOE-A-1994-26003.json"
        original = indice.read_text(encoding="utf-8")
        data = json.loads(original)
        for block in data["data"]["bloque"]:
            if block["id"] == "a2-2":
                block["fecha_actualizacion"] = "20261208"   # the block changed after the snapshot
        indice.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        cfg = self.fixture_cfg(fixtures_dir=fixtures)
        with self.assertRaises(P.StageIncomplete):
            P.run(cfg)
        stages = P.status(cfg)["stages"]
        # The corpus is refreshed (Stage 1) before the detectors run again on it.
        for stage in ("ingest", "detect", "verify"):
            self.assertEqual(stages[stage]["status"], "incomplete", stage)
        indice.write_text(original, encoding="utf-8")
        P.run(cfg)
        self.assertEqual(P.status(cfg)["stages"]["ingest"]["attempts"], 2)
        generations = _rows(cfg.db_path, "SELECT generation, kind, status FROM pipeline_ingest ORDER BY generation")
        self.assertEqual(generations, [(1, "full", "done"), (2, "refresh", "done")])
        targets = json.loads(_rows(cfg.db_path, "SELECT targets_json FROM pipeline_ingest WHERE generation = 2")[0][0])
        self.assertIn("BOE-A-1994-26003", targets["norms"])
        conn = sqlite3.connect(cfg.db_path)
        try:
            self.assertEqual(ledger.check_invariants(conn, cfg.run_id, complete=True, full_review=True), [])
            sql = "SELECT MAX(attempt) FROM stage_event WHERE item_id LIKE ?"
            attempts = [a for (a,) in conn.execute(sql, (LAU_ITEM,))]
        finally:
            conn.close()
        self.assertGreaterEqual(attempts[0], 2)   # the re-checked item moved to a new attempt
        self.assertEqual(self._published(cfg), self._published_clean())

    def _published(self, cfg) -> list[str]:
        data = json.loads((cfg.site_dir / "data" / "findings.json").read_text(encoding="utf-8"))
        return sorted(f["finding_id"] for f in data["findings"])

    def _published_clean(self) -> list[str]:
        cfg = self.fixture_cfg("clean")
        if not cfg.site_dir.exists():
            P.run(cfg)
        return self._published(cfg)


class ModeSeparationTest(PipelineCase):
    def test_run_ids_and_paths_cannot_cross_modes(self):
        db, site = self.tmp / "a.db", self.tmp / "s"
        with self.assertRaises(P.ModeMismatchError):
            P.RunConfig(mode="fixture", run_id="mvp-20261208", as_of="20261208", db_path=db, site_dir=site)
        with self.assertRaises(P.ModeMismatchError):
            P.live_config(as_of="20261208", run_id="fixture-20261208", db_path=db, site_dir=site)
        with self.assertRaises(P.ModeMismatchError):
            P.live_config(as_of="20261208", db_path=self.tmp / "fixture" / "a.db", site_dir=site)
        with self.assertRaises(P.ModeMismatchError):
            P.fixture_config(root=ROOT / "site" / "es-ley")
        with self.assertRaises(P.ModeMismatchError):
            P.RunConfig(mode="fixture", run_id="fixture-x", as_of="20261208", db_path=P.config.DB_PATH, site_dir=site)

    def test_fixture_export_into_site_only_when_asked_and_only_into_data(self):
        # Constructing the configuration only: nothing is written into the repository.
        for asked in (ROOT / "site" / "es-ley", ROOT / "site" / "es-ley" / "data"):
            cfg = P.fixture_config(root=self.tmp / "fx", site_dir=asked)
            self.assertEqual(cfg.mode, "fixture")
            self.assertEqual(cfg.db_path.parent, self.tmp / "fx")   # the database never moves into site/
        for refused in (ROOT / "site" / "es-ley" / "static", ROOT / "site", ROOT / "site" / "other"):
            with self.assertRaises(P.ModeMismatchError, msg=str(refused)):
                P.fixture_config(root=self.tmp / "fx", site_dir=refused)

    def test_as_of_must_be_a_real_date_and_live_not_in_the_future(self):
        site = self.tmp / "s"
        for bad in ("20261301", "20260230", "2026-12-08", "2026128"):
            with self.assertRaises(P.PipelineError, msg=bad):
                P.live_config(as_of=bad, db_path=self.tmp / "l.db", site_dir=site)
        tomorrow = (P.madrid_today() + timedelta(days=1)).strftime("%Y%m%d")
        with self.assertRaises(P.LiveGateError):
            P.live_config(as_of=tomorrow, db_path=self.tmp / "l.db", site_dir=site)
        today = P.madrid_today().strftime("%Y%m%d")
        self.assertEqual(P.live_config(as_of=today, db_path=self.tmp / "l.db", site_dir=site).as_of, today)
        self.assertFalse((self.tmp / "l.db").exists())

    def test_database_is_bound_to_one_mode(self):
        cfg = self.fixture_cfg()
        P.run(cfg, stages=("ingest",))
        live = P.live_config(as_of="20261208", db_path=cfg.db_path, site_dir=self.tmp / "site")
        self.assertFalse(P._has_fixture_part(cfg.db_path))   # so the database binding itself must refuse
        with mock.patch.dict(os.environ, PINNED_MODELS), self.assertRaises(P.ModeMismatchError):
            P.run(live, backend=_OfflineLiveBackend(live, adapters={}))

    def test_only_idempotent_stages_can_be_forced(self):
        with self.assertRaises(P.PipelineError):
            P.run(self.fixture_cfg(), force=("read",))

    def test_stage_order_is_enforced(self):
        with self.assertRaises(P.PipelineError):
            P.run(self.fixture_cfg(), stages=("verify",))


class _OfflineLiveBackend(P.LiveBackend):
    """The live backend with Stage 1 swapped for the offline corpus (live ingest is the corpus sibling's code)."""
    stage_ingest = P.FixtureBackend.stage_ingest


def _live_adapter(db: Path):
    """Real-looking provider replies for the live path test: scripted content, reported as the pinned model."""
    conn = sqlite3.connect(db)
    model = P.ScriptedModel.load(P.FIXTURE_DIR / "script.json", conn)
    return agents.FixtureAdapter(lambda request: {**model(request), "_model": request.model})


class LiveGateTest(PipelineCase):
    def live_cfg(self, run_id: str = "mvp-test", **kw) -> P.RunConfig:
        return P.live_config(as_of="20261208", run_id=run_id, db_path=self.tmp / "live" / "audit.sqlite3",
                             site_dir=self.tmp / "live" / "site", **kw)

    def test_live_run_refused_before_any_call_without_pinned_models_prices_or_signoff(self):
        cfg = self.live_cfg()
        floating = {**PINNED_MODELS, "DESPATCH_AUDIT_SCEPTIC_MODEL": "mistral-large-latest"}
        unpriced = {**PINNED_MODELS, "DESPATCH_AUDIT_FINAL_MODEL": "mistral-small-2506"}
        for env in (floating, unpriced):
            with mock.patch.dict(os.environ, env), self.assertRaises(P.LiveGateError):
                P.run(cfg, backend=_OfflineLiveBackend(cfg, adapters={}))
        with mock.patch.dict(os.environ, PINNED_MODELS), self.assertRaises(P.LiveGateError):
            P.run(self.live_cfg(budget_override=True), backend=_OfflineLiveBackend(cfg, adapters={}))
        keyless = {k: v for k, v in os.environ.items() if k not in ("MISTRAL_API_KEY", "ANTHROPIC_API_KEY")}
        with mock.patch.dict(os.environ, {**keyless, **PINNED_MODELS}, clear=True), \
                self.assertRaisesRegex(P.LiveGateError, "MISTRAL_API_KEY"):
            P.run(cfg, backend=P.LiveBackend(cfg))      # the real adapters would need the key: refused up front
        self.assertFalse(cfg.db_path.exists())

    def test_plan_is_offline_and_names_the_one_launch_command(self):
        cfg = self.live_cfg()
        with mock.patch.dict(os.environ, PINNED_MODELS):
            plan = P.plan(cfg)
        self.assertEqual(plan["launch"], "python -m despatch.audit.es run --live --as-of 20261208 --run-id mvp-test")
        self.assertEqual(plan["routing"]["3"], PINNED_MODELS["DESPATCH_AUDIT_READER_MODEL"])
        self.assertIn("www.boe.es", plan["network"])
        self.assertNotIn("launch", P.plan(self.fixture_cfg()))
        self.assertEqual(P.plan(self.fixture_cfg())["network"], [])
        self.assertFalse(cfg.db_path.exists())

    def test_live_ingest_must_complete_before_paid_stages_and_retry_reuses_only_this_run(self):
        from despatch.audit.es import ingest
        caches: list[Path] = []
        calls: list[tuple] = []
        sweep_failures = [{"BOE-A-2006-20764": "transport error"}]

        def factory(cache_dir):
            caches.append(cache_dir)
            return mock.Mock()

        def sweep(client, db, ids=None, **kw):
            calls.append(("sweep", ids, kw.get("only_missing", False)))
            return ingest.SweepReport(done=["BOE-A-1994-26003"], failed=sweep_failures.pop() if sweep_failures else {})

        texts = mock.Mock(failed={}, snapshot_blocks=10, snapshot_expired_blocks=1)
        stub = {"ingest_relation_dictionary": mock.Mock(), "ingest_list": mock.Mock(return_value=mock.Mock(rows=3)),
                "ingest_sweep": sweep, "ingest_texts": mock.Mock(return_value=texts),
                "ingest_aeat": mock.Mock(return_value={"renta2025": 4})}
        cfg = self.live_cfg()
        paid = mock.Mock(side_effect=AssertionError("a paid stage ran on an incomplete corpus"))
        with mock.patch.dict(os.environ, PINNED_MODELS), mock.patch.multiple(ingest, **stub):
            backend = P.LiveBackend(cfg, adapters={}, boe_client=factory)
            backend.stage_detect = paid
            with self.assertRaises(P.StageIncomplete) as ctx:
                P.run(cfg, backend=backend)
            self.assertEqual(ctx.exception.stage, "ingest")
            self.assertIn("sweep:BOE-A-2006-20764", ctx.exception.summary["failed"])
            self.assertEqual(P.status(cfg)["stages"]["ingest"]["status"], "incomplete")
            P.run(cfg, stages=("ingest",), backend=backend)   # the retry completes Stage 1 only
            other = self.live_cfg(run_id="mvp-other")
            P.run(other, stages=("ingest",), backend=P.LiveBackend(other, adapters={}, boe_client=factory))
        paid.assert_not_called()
        self.assertEqual(P.status(cfg)["stages"]["ingest"]["status"], "done")
        self.assertEqual(caches[0], caches[1])           # the retry reuses this run's successful requests
        self.assertEqual(caches[0].parts[-2:], ("mvp-test", "g1"))
        self.assertNotEqual(caches[2], caches[0])        # a new run never reads another run's cache
        self.assertTrue(all(only_missing is False for (_n, _ids, only_missing) in calls))   # no stale analyses kept

    def test_g7_request_log_covers_stage1_and_live_checks_and_a_breach_stops_the_run(self):
        import httpx

        from despatch.audit.es import ingest
        from despatch.audit.es.boe_client import BoeError, HttpFetcher
        from despatch.audit.es.live_source import HttpLiveSource, LiveSourceError, check_request_log

        lirpf = "BOE-A-2006-20764"

        def handler(request):
            url = str(request.url)
            if url.endswith("/metadatos"):
                return httpx.Response(302, headers={"location": url + "/"})
            if url.endswith("/analisis"):
                raise httpx.ConnectError("reset", request=request)
            return httpx.Response(200, json={"data": [{"identificador": lirpf}]})

        fast = {"transport": httpx.MockTransport(handler), "min_interval": 0.0, "max_retries": 0,
                "sleep": lambda _s: None}

        def ingest_list(client, db, **kw):
            client.metadatos(lirpf)                  # a redirect hop, then 200
            with self.assertRaises(BoeError):
                client.analisis(lirpf)               # a transport failure: still a request sent, still logged
            return mock.Mock(rows=1)

        stub = {"ingest_relation_dictionary": mock.Mock(), "ingest_list": ingest_list,
                "ingest_sweep": mock.Mock(return_value=ingest.SweepReport(done=[lirpf], failed={})),
                "ingest_texts": mock.Mock(return_value=mock.Mock(failed={}, snapshot_blocks=1,
                                                                 snapshot_expired_blocks=0)),
                "ingest_aeat": mock.Mock(return_value={})}
        cfg = self.live_cfg()
        live = HttpLiveSource(**fast)                # injected: still bound to the run's log by the backend
        backend = P.LiveBackend(cfg, adapters={}, live=live,
                                boe_client=lambda _dir: ingest.BoeClient(HttpFetcher(**fast)))

        def verify_stand_in(conn, cfg):
            source = backend.live_source(cfg)
            with self.assertRaises(LiveSourceError):
                source.analisis(lirpf)
            return {"metadatos": source.metadatos(lirpf).status}

        backend.stage_verify = verify_stand_in
        with mock.patch.dict(os.environ, PINNED_MODELS), mock.patch.multiple(ingest, **stub):
            P.run(cfg, stages=("ingest",), backend=backend)
            conn = P.open_db(cfg)
            try:
                self.assertEqual(backend.run_stage("verify", conn, cfg), {"metadatos": 200})
            finally:
                conn.close()
        log = P.request_log_path(cfg)
        self.assertEqual(log, cfg.db_path.parent / "http_log" / "mvp-test.jsonl")
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        outcomes = {(e["stage"], e["outcome"]) for e in entries}
        for stage in ("ingest", "verify"):
            self.assertLessEqual({(stage, "redirect"), (stage, "ok"), (stage, "transport_error")}, outcomes)
        self.assertEqual({e["run_id"] for e in entries}, {"mvp-test"})
        self.assertEqual(check_request_log(log, run_id="mvp-test")["requests"], len(entries))

        # A request to a blocked host in the run's log fails the stage it shows up in; nothing later runs.
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"run_id": "mvp-test", "stage": "ingest", "url": "https://www.congreso.es/x",
                                 "host": "www.congreso.es"}) + "\n")
        with mock.patch.dict(os.environ, PINNED_MODELS), mock.patch.multiple(ingest, **stub), \
                self.assertRaisesRegex(P.RequestLogGateError, "blocked host"):
            P.run(cfg, stages=("ingest",), force=("ingest",), backend=backend)
        self.assertEqual(P.status(cfg)["stages"]["ingest"]["status"], "failed")

    def test_live_path_never_confirms_by_itself(self):
        cfg = self.live_cfg()
        env = {**PINNED_MODELS, ledger.REVIEW_KEY_ENV: REVIEW_KEY}
        # The live fixture holds BOE summaries up to 8 December 2026. Stage 6 reads them up to yesterday in Madrid,
        # so the Madrid clock is pinned to the fixture's day; on any later day the run would stop as incomplete.
        fixture_day = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)
        live = verify.FixtureLiveSource(LIVE_FIXTURE, fetched_at=fixture_day.isoformat())
        # Export checks the same 24-hour receipt window using its own UTC clock.
        class ExportClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixture_day.astimezone(tz) if tz is not None else fixture_day.replace(tzinfo=None)

        real_madrid_now = verify.madrid_now
        pinned = lambda now=None: real_madrid_now(now or fixture_day)  # noqa: E731
        with mock.patch.dict(os.environ, env), mock.patch.object(verify, "madrid_now", pinned), \
                mock.patch("despatch.audit.es.novelty.madrid_now", pinned), \
                mock.patch("despatch.audit.es.export.datetime", ExportClock):
            cfg.db_path.parent.mkdir(parents=True)
            P.open_db(cfg).close()
            adapters = {"mistral": _live_adapter(cfg.db_path)}
            backend = _OfflineLiveBackend(cfg, adapters=adapters, live=live)
            with self.assertRaises(P.AwaitingHumanReview):
                P.run(cfg, backend=backend)
            state = P.status(cfg)
            self.assertEqual(state["stages"]["review"]["status"], "waiting")
            self.assertEqual(state["stages"]["export"]["status"], "pending")
            self.assertEqual(_rows(cfg.db_path, "SELECT COUNT(*) FROM stage_event WHERE stage = 7"), [(0,)])
            models = {m for (m,) in _rows(cfg.db_path, "SELECT DISTINCT model FROM stage_event WHERE model > ''")}
            self.assertTrue(models and not any(m.startswith(P.SIMULATED_MODEL_PREFIX) for m in models), models)
            blank = cfg.db_path.parent / "review" / f"{cfg.run_id}.csv"
            rows = list(csv.DictReader(io.StringIO(blank.read_text(encoding="utf-8"))))
            self.assertTrue(rows and all(r["decision"] == "" and r["reviewer"] == "" for r in rows))

            # Asking again without a CSV still waits; it never fills the decisions in.
            with self.assertRaises(P.AwaitingHumanReview):
                P.run(cfg, backend=backend)

            # A CSV carrying the simulated reviewer is refused even when validly signed.
            simulated = self._filled(blank, "SIMULADO", "simulated.csv")
            ledger.sign_review_csv(simulated, run_id=cfg.run_id, signed_by="SIMULADO")
            with self.assertRaises(P.ModeMismatchError):
                P.run(P.with_review_csv(cfg, simulated), backend=backend)
            self.assertEqual(_rows(cfg.db_path, "SELECT COUNT(*) FROM stage_event WHERE stage = 7"), [(0,)])

            # An unsigned CSV is refused by the ledger import; nothing is written.
            unsigned = self._filled(blank, "AB", "unsigned.csv")
            with self.assertRaises(P.StageFailed):
                P.run(P.with_review_csv(cfg, unsigned), backend=backend)
            self.assertEqual(_rows(cfg.db_path, "SELECT COUNT(*) FROM stage_event WHERE stage = 7"), [(0,)])

            # The human's signed CSV is imported and the export is a live draft (never a release, never deployed).
            signed = self._filled(blank, "AB", "signed.csv")
            ledger.sign_review_csv(signed, run_id=cfg.run_id, signed_by="AB")
            P.run(P.with_review_csv(cfg, signed), backend=backend)
        reviewers = {r for (r,) in _rows(cfg.db_path, "SELECT DISTINCT reviewer FROM stage_event WHERE stage = 7")}
        self.assertEqual(reviewers, {"AB"})
        manifest = json.loads((cfg.site_dir / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["mode"], manifest["fixture"], manifest["release"]), ("live", False, False))
        self.assertIn("Disallow: /", (cfg.site_dir / "robots.txt").read_text(encoding="utf-8"))

    def _filled(self, blank: Path, reviewer: str, name: str) -> Path:
        rows = list(csv.DictReader(io.StringIO(blank.read_text(encoding="utf-8"))))
        for row in rows:
            row.update(decision="confirmed", reviewer=reviewer, reviewed_at="2026-12-09T08:00:00Z")
        target = blank.parent / name
        ledger.write_review_csv(target, rows)
        return target


class CliTest(PipelineCase):
    def call(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_fixture_command_runs_offline_and_repeats_as_noop(self):
        root = self.tmp / "cli"
        code, out, err = self.call("fixture", "--root", str(root))
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertIn("SIMULATED", err)
        report = json.loads(out)
        self.assertEqual(report["mode"], "fixture")
        self.assertTrue((root / "site" / "index.html").exists())
        code, _out, err = self.call("fixture", "--root", str(root))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(err.count("already done"), len(P.STAGES))
        # Asked explicitly, the same fixture run re-exports elsewhere, still watermarked; the database stays put.
        code, out, err = self.call("fixture", "--root", str(root), "--out", str(self.tmp / "asked"))
        self.assertEqual(code, cli.EXIT_OK, err)
        manifest = json.loads((self.tmp / "asked" / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["mode"], manifest["fixture"]), ("fixture", True))
        self.assertEqual(json.loads(out)["db_path"], str(root / "audit_es_fixture.sqlite3"))

    def test_live_run_needs_a_real_past_as_of_and_creates_nothing_otherwise(self):
        db = self.tmp / "live" / "a.sqlite3"
        where = ("--db", str(db), "--site", str(self.tmp / "s"))
        tomorrow = (P.madrid_today() + timedelta(days=1)).strftime("%Y%m%d")
        for as_of in ((), ("--as-of", "20261301"), ("--as-of", tomorrow)):
            code, _out, err = self.call("run", "--live", *as_of, *where)
            self.assertEqual(code, cli.EXIT_REFUSED, (as_of, err))
        self.assertIn("future", err)
        self.assertFalse(db.exists())
        with mock.patch.dict(os.environ, PINNED_MODELS):
            code, out, err = self.call("plan", "--live", "--as-of", "20261208", *where)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(json.loads(out)["launch"], "python -m despatch.audit.es run --live --as-of 20261208")
        self.assertIn("nothing was run", err)
        self.assertFalse(db.exists())
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["run", "--live", "--as-of", "20261208", "--approve", "abc"])   # no token round trip any more

    def test_mode_is_required_and_live_options_refused_for_fixture(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["run"])
        code, _out, err = self.call("run", "--fixture", "--root", str(self.tmp / "x"),
                                    "--review-csv", str(self.tmp / "r.csv"))
        self.assertEqual(code, cli.EXIT_REFUSED)
        self.assertFalse((self.tmp / "x").exists())
        code, _out, err = self.call("run", "--live", "--as-of", "20261208", "--budget-override",
                                    "--db", str(self.tmp / "l.db"), "--site", str(self.tmp / "s"))
        self.assertEqual(code, cli.EXIT_REFUSED)
        self.assertIn("signoff", err)

    def test_sign_review_refuses_simulated_reviewer(self):
        code, _out, err = self.call("sign-review", "--csv", str(self.tmp / "x.csv"), "--run-id", "mvp-1",
                                    "--signed-by", "SIMULADO")
        self.assertEqual(code, cli.EXIT_REFUSED)


class LiveFixtureReproducibleTest(PipelineCase):
    def test_committed_live_tree_matches_its_generator(self):
        out = self.tmp / "live"
        shutil.copy(P.FIXTURE_DIR / "live_overrides.json", self.tmp / "live_overrides.json")
        files = P.build_live_fixture(P.config.FIXTURE_CORPUS_DIR, out)
        committed = sorted(str(p.relative_to(LIVE_FIXTURE)) for p in LIVE_FIXTURE.rglob("*") if p.is_file())
        self.assertEqual(sorted(files), committed, "run `python -m despatch.audit.es fixtures-refresh`")
        for rel in files:
            self.assertEqual((out / rel).read_bytes(), (LIVE_FIXTURE / rel).read_bytes(), rel)


if __name__ == "__main__":
    unittest.main()
