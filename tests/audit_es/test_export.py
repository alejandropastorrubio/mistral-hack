"""Static microsite export (§5.4, §6, §8.3 gates G1, G2, G4, G5, G9, G10), offline over a fictitious run.

The fixture (fixtures/export/run.json) uses non-existent norms (BOE-A-2099-9000N) and invented text. The
database is built through ``ledger`` and ``models`` so the export reads exactly what the pipeline writes.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from despatch.audit.es import export, ledger
from despatch.audit.es import models
from despatch.audit.es.models import (Finding, FindingRecord, Quote, QuoteReceipt, Verification, quote_sha256,
                                      receipt_digest)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "export" / "run.json"
ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
LIVE_RUN = "mvp-20261208"
FIXTURE_RUN = "fixture-20261208"
PUBLISHED = ["ES-REF-9001", "ES-GUIA-9002", "ES-MAND-9101", "ES-TEXT-9003"]
ROUTES = [
    "index.html",
    "hallazgos/index.html",
    "metodo/index.html",
    "negativos/index.html",
    "proyectos/index.html",
    "preguntas/index.html",
    "aviso-legal/index.html",
    "privacidad/index.html",
    "404.html",
]


def load_spec() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


REVIEW_KEY = "export-test-review-key"


def build_db(
    path: Path, *, run_id: str = LIVE_RUN, spec: dict | None = None, simulated: bool = False,
    changes: dict | None = None, decisions: dict | None = None, corpus: bool = True,
) -> sqlite3.Connection:
    """Writes the §3.1 tables the export reads, through the ledger API, and the stage 7 rows through the signed
    review CSV import (``ledger.import_review_csv``), exactly as a real run does. ``changes`` maps a finding_id
    to an edit of its record JSON made *before* review; ``decisions`` maps an item_id to ``(decision, reason)``
    overriding the fixture's stage 7 outcome; ``corpus=False`` adds a second run to an existing database."""
    spec = spec or load_spec()
    conn = ledger.connect(path)
    s = spec["snapshot"]
    conn.execute(
        "INSERT INTO snapshot VALUES (?,?,?,?,?,?)",
        (
            run_id,
            s["started_at"],
            s["corpus_count"],
            s["list_sha256"],
            s["flagship_blocks"],
            s["flagship_expired_blocks"],
        ),
    )
    for n in spec["norma"] if corpus else ():
        conn.execute(
            "INSERT INTO norma (identificador, titulo, rango_texto, ambito_texto, departamento_texto, list_json, "
            "fetched_at) VALUES (?,?,?,?,?,'{}',?)",
            (
                n["identificador"],
                n["titulo"],
                n["rango_texto"],
                n["ambito_texto"],
                n["departamento_texto"],
                spec["fetched_at"],
            ),
        )
    for b in spec["bloque"] if corpus else ():
        conn.execute(
            "INSERT INTO bloque (identificador, id_bloque, titulo, fecha_caducidad) VALUES (?,?,?,?)",
            (b["identificador"], b["id_bloque"], b["titulo"], b["fecha_caducidad"]),
        )
    reviewer = "SIMULADO" if simulated else "AQ"
    review: dict[str, tuple[str, str]] = {}
    stage6: dict[str, str] = {}
    for item in spec["items"]:
        for stage, step in enumerate(item["path"], start=2):
            outcome, _, reason = step.partition(":")
            if stage == 7:
                review[item["item_id"]] = (decisions or {}).get(item["item_id"], (outcome, reason))
                continue
            stage6[item["item_id"]] = outcome
            model, cost = spec["models"].get(str(stage), [None, None])
            if simulated and model:
                model = "fixture-sim/" + model
            ledger.record_event(
                conn,
                run_id=run_id,
                lane=item["lane"],
                stage=stage,
                item_id=item["item_id"],
                outcome=outcome,
                reason=reason or None,
                model=model,
                cost_usd=cost,
                at="2026-12-08T10:00:00Z",
                commit=False,
            )
    for entry in spec["findings"]:
        record = conn_record(conn, run_id, spec, entry)
        change = (changes or {}).get(record.finding.finding_id)
        if change:
            raw = json.loads(record.model_dump_json())
            change(raw)
            record = FindingRecord.model_validate(raw)
        ledger.save_finding(conn, record, stage=6, status=stage6[entry["item_id"]], commit=False)
    conn.commit()
    rows = ledger.review_rows(conn, run_id)
    for row in rows:
        decision, reason = review[row["item_id"]]
        row.update(decision=decision, reason=reason, reviewer=reviewer, reviewed_at="2026-12-08T10:00:00Z")
    csv_path = path.parent / f"review-{run_id}.csv"
    ledger.write_review_csv(csv_path, rows)
    ledger.sign_review_csv(csv_path, run_id=run_id, signed_by=reviewer, key=REVIEW_KEY,
                           signed_at="2026-12-08T10:00:00Z")
    ledger.import_review_csv(conn, run_id, csv_path, key=REVIEW_KEY)
    return conn


def conn_record(conn: sqlite3.Connection, run_id: str, spec: dict, entry: dict) -> FindingRecord:
    raw = json.loads(json.dumps(entry["finding"]))
    defective = [q.pop("_defective") for q in raw["quotes"]]
    finding = Finding.model_validate(raw)
    receipts = []
    for q, is_defective in zip(finding.quotes, defective):
        boe = q.identificador is not None
        receipts.append(
            QuoteReceipt(
                url=q.url,
                quote_sha256=quote_sha256(q.text),
                identificador=q.identificador,
                id_bloque=q.id_bloque,
                seq=q.seq,
                fecha_vigencia=q.fecha_vigencia,
                fecha_publicacion=q.fecha_publicacion,
                as_of=spec["audit_date"],
                source_kind="boe_block" if boe else "external_doc",
                source_sha256=hashlib.sha256(q.url.encode()).hexdigest(),
                fetched_url=q.url,
                fetched_at=spec["fetched_at"],
                defective=is_defective,
                deep_link=q.deep_link,
                deep_link_rule="fecha_publicacion" if boe else "external",
                deep_link_ok=True,
                deep_link_sha256=hashlib.sha256(q.text.encode()).hexdigest(),
            )
        )
    verification = Verification(
        verified_at=spec["verified_at"],
        verified_date=spec["audit_date"],
        verified_version=entry["verified_version"],
        receipts=receipts,
        receipt_digest=receipt_digest(finding.finding_id, finding.quotes, receipts),
    )
    return FindingRecord(
        run_id=run_id,
        item_id=entry["item_id"],
        item_key=hashlib.sha256(entry["item_id"].encode()).hexdigest(),
        attempt=1,
        audit_date=spec["audit_date"],
        package_sha256="0" * 64,
        finding=finding,
        verification=verification,
    )


def tamper_record(conn: sqlite3.Connection, finding_id: str, change, *, run_id: str = LIVE_RUN) -> None:
    """Simulates someone editing the signed stage 7 record in SQLite after the review (the table is append-only,
    so the triggers have to be dropped first; ``ledger.ensure_schema`` puts them back)."""
    record_id, raw = conn.execute(
        "SELECT record_id, finding_json FROM finding_record WHERE run_id = ? AND finding_id = ? AND stage = 7",
        (run_id, finding_id),
    ).fetchone()
    data = json.loads(raw)
    change(data)
    conn.execute("DROP TRIGGER finding_record_no_update")
    conn.execute("UPDATE finding_record SET finding_json = ? WHERE record_id = ?",
                 (json.dumps(data, ensure_ascii=False), record_id))
    conn.commit()
    ledger.ensure_schema(conn)


def record_pipeline(conn: sqlite3.Connection, run_id: str = LIVE_RUN, **statuses: str) -> None:
    """The ``pipeline_stage`` rows ``pipeline.run`` writes: every stage done unless ``statuses`` says otherwise."""
    from despatch.audit.es import pipeline

    conn.executescript(pipeline.STATE_SCHEMA)
    for stage in pipeline.STAGES:
        conn.execute(
            "INSERT OR REPLACE INTO pipeline_stage (run_id, stage, mode, status, attempts) VALUES (?,?,?,?,1)",
            (run_id, stage, "live", statuses.get(stage, "done")),
        )
    conn.commit()


def write_request_log(db: Path, run_id: str = LIVE_RUN, *, hosts: tuple[str, ...] = ("www.boe.es",)) -> Path:
    """The run's G7 request log (``live_source.run_log_path``), as the live pipeline writes it."""
    from despatch.audit.es.live_source import run_log_path
    log = run_log_path(db, run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"run_id": run_id, "stage": "verify", "url": f"https://{h}/datosabiertos/api/x", "host": h,
                         "status": 200, "outcome": "ok", "cached": False}) for h in hosts]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log


def filled_legal_copy(tmp: Path) -> Path:
    copy = json.loads((ROOT / "site/es-ley/copy.es.json").read_text(encoding="utf-8"))
    copy["legal"].update(
        {
            "responsable": "Entidad de Prueba S.L.",
            "nif": "B00000000",
            "domicilio": "Calle de Prueba 1, Madrid",
            "email_contacto": "contacto@example.org",
            "email_falsos_positivos": "fp@example.org",
            "email_replica": "replica@example.org",
            "email_privacidad": "privacidad@example.org",
            "conservacion": "Doce meses desde la última comunicación.",
            "revision_terminos_aeat": "Términos revisados por asesoría jurídica.",
        }
    )
    copy_path = tmp / "copy.es.json"
    copy_path.write_text(json.dumps(copy, ensure_ascii=False), encoding="utf-8")
    return copy_path


def read_tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class ExportTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-es-export-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = self.tmp / "audit_es.sqlite3"
        self.out = self.tmp / "out" / "site"
        env = mock.patch.dict("os.environ", {"AUDIT_BUDGET_USD": "200"})
        env.start()
        self.addCleanup(env.stop)

    def build(self, **kwargs) -> sqlite3.Connection:
        conn = build_db(self.db, **kwargs)
        self.addCleanup(conn.close)
        return conn

    def rebuild(self, **kwargs) -> sqlite3.Connection:
        """A fresh database (for loops over variants)."""
        for p in self.db.parent.glob(self.db.name + "*"):
            p.unlink()
        return self.build(**kwargs)

    def export(self, **kwargs) -> export.ExportResult:
        clock = kwargs.pop("now", NOW)
        if kwargs.get("mode") == "fixture":
            return export.export_site(self.db, self.out, now=clock, **kwargs)
        with mock.patch.object(export, "datetime", wraps=datetime) as source_clock:
            source_clock.now.return_value = clock
            return export.export_site(self.db, self.out, **kwargs)

    def html(self, rel: str) -> str:
        return (self.out / rel).read_text(encoding="utf-8")

    def assertRefused(self, pattern: str, **kwargs) -> export.ExportError:
        with self.assertRaises(export.ExportError) as ctx:
            self.export(**kwargs)
        joined = str(ctx.exception)
        self.assertRegex(joined, pattern)
        return ctx.exception


class RoutesAndDataTests(ExportTestCase):
    def test_every_route_and_data_file_is_built(self):
        self.build()
        result = self.export()
        self.assertEqual(result.published, PUBLISHED)
        for rel in ROUTES + [f"hallazgos/{fid}/index.html" for fid in PUBLISHED]:
            self.assertTrue((self.out / rel).is_file(), rel)
        for rel in [
            "data/findings.json",
            "data/funnel.json",
            "data/negativos.json",
            "robots.txt",
            "assets/site.css",
            "assets/site.js",
            "brand.js",
            "brand/arco-logo.svg",
            "brand/arco-icon.svg",
            export.MANIFEST,
        ]:
            self.assertTrue((self.out / rel).is_file(), rel)
        for fid in PUBLISHED:
            entry = json.loads((self.out / "data" / "findings" / f"{fid}.json").read_text(encoding="utf-8"))
            self.assertEqual(entry["finding_id"], fid)
            self.assertFalse(entry["fixture"])
        index = json.loads((self.out / "data/findings.json").read_text(encoding="utf-8"))
        self.assertEqual([f["finding_id"] for f in index["findings"]], PUBLISHED)
        self.assertEqual(index["count"], 4)

    def test_funnel_json_is_rendered_from_the_ledger(self):
        self.build()
        self.export()
        funnel = json.loads((self.out / "data/funnel.json").read_text(encoding="utf-8"))
        totals = {s["stage"]: s["totals"] for s in funnel["stages"]}
        self.assertEqual((totals[2]["in"], totals[2]["survived"], totals[2]["discarded"]), (11, 8, 3))
        self.assertEqual((totals[3]["in"], totals[3]["survived"], totals[3]["discarded"]), (8, 7, 1))
        self.assertEqual((totals[4]["in"], totals[4]["survived"], totals[4]["discarded"]), (7, 5, 2))
        self.assertEqual((totals[5]["in"], totals[5]["survived"], totals[5]["possibly_fixed"]), (5, 5, 1))
        self.assertEqual((totals[6]["in"], totals[6]["survived"], totals[6]["discarded"]), (5, 4, 1))
        self.assertEqual((totals[7]["in"], totals[7]["confirmed"], totals[7]["rejected"]), (4, 4, 0))
        for n in range(2, 7):
            self.assertEqual(totals[n + 1]["in"], totals[n]["survived"])
            self.assertEqual(totals[n]["in"], totals[n]["survived"] + totals[n]["discarded"])
        self.assertEqual(funnel["published"], 4)
        self.assertEqual(funnel["invariants"], "ok")
        self.assertAlmostEqual(funnel["cost_usd"], 0.01 * 8 + 0.05 * 7 + 0.08 * 5, places=2)
        lanes = {s["stage"]: s["lanes"] for s in funnel["stages"]}
        self.assertEqual(lanes[2]["statute"]["in"], 8)
        self.assertEqual(lanes[2]["detector"]["in"], 3)
        home = self.html("index.html")
        for n in ("11", "4"):
            self.assertIn(f'<span class="stat-n" data-stat>{n}</span>', home)

    def test_negative_findings_come_from_the_ledger(self):
        self.build()
        self.export()
        neg = json.loads((self.out / "data/negativos.json").read_text(encoding="utf-8"))
        reasons = {(d["stage"], d["lane"], d["reason"]): d["count"] for d in neg["discards"]}
        self.assertEqual(reasons[(2, "statute", "tier_cap")], 1)
        self.assertEqual(reasons[(2, "statute", "duplicate")], 1)
        self.assertEqual(reasons[(4, "statute", "T09")], 1)
        self.assertEqual(reasons[(4, "detector", "T01")], 1)
        self.assertEqual(reasons[(6, "statute", "already_corrected")], 1)
        self.assertEqual(neg["rejected"], [])
        self.assertIsNone(neg["coverage"])
        self.assertIn("T09 · Retraso o artefacto de la edición consolidada", self.html("negativos/index.html"))

    def test_rejected_finding_is_withheld_and_listed_as_false_positive(self):
        self.build(run_id=FIXTURE_RUN, simulated=True,
                   decisions={"FLAG-S-003": ("rejected", "La remisión es dinámica (T02)")})
        result = self.export(mode="fixture", min_precision=0.7)
        self.assertNotIn("ES-TEXT-9003", result.published)
        self.assertFalse((self.out / "hallazgos/ES-TEXT-9003").exists())
        neg = json.loads((self.out / "data/negativos.json").read_text(encoding="utf-8"))
        self.assertEqual([r["finding_id"] for r in neg["rejected"]], ["ES-TEXT-9003"])
        self.assertIn("La remisión es dinámica (T02)", self.html("negativos/index.html"))

    def test_export_is_deterministic(self):
        self.build()
        self.export()
        first = read_tree(self.out)
        self.export()
        self.assertEqual(first, read_tree(self.out))

    def test_database_is_never_written(self):
        conn = self.build()
        conn.close()
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        self.export()
        self.assertEqual(before, hashlib.sha256(self.db.read_bytes()).hexdigest())


class GateTests(ExportTestCase):
    def test_g1_broken_ledger_refuses_and_keeps_previous_output(self):
        conn = self.build()
        self.export()
        before = read_tree(self.out)
        conn.execute("DELETE FROM stage_event WHERE stage = 5 AND item_id = 'FLAG-S-001'")
        conn.commit()
        self.assertRefused(r"G1")
        self.assertEqual(before, read_tree(self.out))
        leftovers = [p.name for p in self.out.parent.iterdir() if p.name != self.out.name]
        self.assertEqual(leftovers, [])

    def test_g1_unreviewed_survivor_blocks_export(self):
        conn = self.build()
        conn.execute("DELETE FROM stage_event WHERE stage = 7 AND item_id = 'FLAG-D-001'")
        conn.commit()
        self.assertRefused(r"G1 open: FLAG-D-001")

    def test_g4_precision_below_threshold_refuses(self):
        self.build(decisions={i: ("rejected", "no es un defecto") for i in ("FLAG-S-003", "FLAG-D-001")})
        self.assertRefused(r"G4 precision")

    def test_g2_stale_verification_refuses(self):
        self.build()
        self.assertRefused(r"not within 24 h before export \(G2\)", now=NOW + timedelta(days=2))

    def test_receipt_is_bound_to_the_current_quote_text(self):
        conn = self.build()

        def edit(raw):
            raw["finding"]["quotes"][0]["text"] = (
                "Lo dispuesto en el artículo 41 será de aplicación a los contratos celebrados."
            )

        tamper_record(conn, "ES-REF-9001", edit)
        err = self.assertRefused(r"no Stage 5 receipt for this exact quote text")
        self.assertTrue(any("receipt digest" in p for p in err.problems))
        self.assertTrue(any("differs from the one the reviewer signed" in p for p in err.problems))

    def test_g10_unverified_or_mismatched_deep_link_refuses(self):
        def unverified(raw):
            raw["verification"]["receipts"][0]["deep_link_ok"] = False

        self.build(changes={"ES-MAND-9101": unverified})
        self.assertRefused(r"deep link not verified live")

    def test_deep_link_must_target_the_quoted_block(self):
        def other_block(raw):
            raw["finding"]["quotes"][0]["deep_link"] = (
                "https://www.boe.es/buscar/act.php?id=BOE-A-2099-90001&p=20241230&tn=1#a40"
            )

        self.build(changes={"ES-MAND-9101": other_block})
        self.assertRefused(r"deep link points at BOE-A-2099-90001#a40")

    def test_guarded_links_refuse_blocked_and_foreign_hosts(self):
        for host in (
            "https://www.congreso.es/es/opendata",
            "http://www.boe.es/buscar/act.php?id=BOE-A-2099-90001&p=20241230&tn=1#da3",
            "https://www.boe.es.example.com/buscar/act.php?id=BOE-A-2099-90001&p=20241230&tn=1#da3",
        ):

            def swap(raw, url=host):
                raw["finding"]["quotes"][0]["deep_link"] = url

            with self.subTest(host=host):
                self.rebuild(changes={"ES-MAND-9101": swap})
                self.assertRefused(r"deep_link not allowed")

    def test_expired_block_is_never_linked(self):
        def expired(raw):
            q = raw["finding"]["quotes"][0]
            q["id_bloque"] = "sprimera"
            q["deep_link"] = "https://www.boe.es/buscar/act.php?id=BOE-A-2099-90001&p=20241230&tn=1#sprimera"

        self.build(changes={"ES-MAND-9101": expired})
        self.assertRefused(r"expired on 19810101")

    def test_ellipsis_and_short_quotes_refuse(self):
        def ellipsis(raw):
            raw["finding"]["quotes"][0]["text"] = "El Gobierno aprobará [...] el reglamento de desarrollo."

        self.build(changes={"ES-MAND-9101": ellipsis})
        self.assertRefused(r"ellipsis")

    def test_no_defective_quote_refuses(self):
        def not_defective(raw):
            for r in raw["verification"]["receipts"]:
                r["defective"] = False

        self.build(changes={"ES-TEXT-9003": not_defective})
        self.assertRefused(r"no verified quote from the defective text")

    def test_finding_row_must_be_the_reviewed_record(self):
        conn = self.build()
        # A stage 7 row written around the signed import has no reviewed record behind it.
        conn.execute("DELETE FROM stage_event WHERE stage = 7 AND item_id = 'FLAG-S-001'")
        ledger.record_event(conn, run_id=LIVE_RUN, lane="statute", stage=7, item_id="FLAG-S-001", outcome="confirmed",
                            reviewer="AQ", attempt=2)
        conn.execute("UPDATE stage_event SET attempt = 2 WHERE item_id = 'FLAG-S-001' AND stage < 7")
        conn.commit()
        self.assertRefused(r"not the stage 7 confirmed record")

    def test_text_edited_after_review_is_never_published(self):
        conn = self.build()

        def retitle(raw):
            raw["finding"]["title_es"] = "Título que el revisor nunca vio"
            raw["finding"]["severity"] = "S1"

        tamper_record(conn, "ES-GUIA-9002", retitle)
        err = self.assertRefused(r"differs from the one the reviewer signed")
        self.assertTrue(any(p.startswith("G4 FLAG-S-002") for p in err.problems))
        # A later save of the same item (e.g. a rerun writing an earlier stage) is not what gets published either.
        conn = self.rebuild()
        record = ledger.finding_for_item(conn, LIVE_RUN, "FLAG-S-002")
        edited = record.model_copy(update={"finding": record.finding.model_copy(update={"title_es": "Otro título"})})
        ledger.save_finding(conn, edited, stage=6, status="survived")
        self.export()
        entry = json.loads((self.out / "data/findings/ES-GUIA-9002.json").read_text(encoding="utf-8"))
        self.assertEqual(entry["title_es"], record.finding.title_es)

    def test_two_runs_with_the_same_finding_ids_export_their_own_reviewed_text(self):
        conn = self.build()
        conn.close()
        second = "mvp-20261215"

        def retitle(raw):
            raw["finding"]["title_es"] = "Segunda ejecución: " + raw["finding"]["title_es"][:80]

        build_db(self.db, run_id=second, corpus=False, changes={fid: retitle for fid in PUBLISHED}).close()
        titles = {}
        for run in (LIVE_RUN, second):
            result = self.export(run_id=run)
            titles[run] = {
                fid: json.loads((self.out / f"data/findings/{fid}.json").read_text(encoding="utf-8"))["title_es"]
                for fid in result.published
            }
        self.assertEqual(sorted(titles[LIVE_RUN]), sorted(PUBLISHED))
        self.assertFalse(any(t.startswith("Segunda") for t in titles[LIVE_RUN].values()))
        self.assertEqual(sorted(titles[second]), sorted(PUBLISHED))
        self.assertTrue(all(t.startswith("Segunda ejecución: ") for t in titles[second].values()))
        for fid in PUBLISHED:                                              # same stable IDs, different reviewed text
            self.assertEqual(titles[second][fid], "Segunda ejecución: " + titles[LIVE_RUN][fid][:80])
        conn = ledger.connect(self.db)
        self.addCleanup(conn.close)
        for run in (LIVE_RUN, second):
            gate = ledger.precision_gate(conn, run)
            self.assertEqual((gate["reviewed"], gate["precision"], gate["unbound"]), (4, 1.0, []))

    def test_snapshot_only_or_unfinished_runs_never_export_an_empty_site(self):
        conn = ledger.connect(self.db)
        self.addCleanup(conn.close)
        s = load_spec()["snapshot"]
        conn.execute("INSERT INTO snapshot VALUES (?,?,?,?,?,?)", (LIVE_RUN, s["started_at"], s["corpus_count"],
                                                                   s["list_sha256"], 0, 0))
        conn.commit()
        self.assertRefused(r"snapshot but no detection")
        self.assertFalse(self.out.exists())
        # Detection that ran and flagged nothing is a legitimate, empty result.
        conn.execute("CREATE TABLE coverage (run_id TEXT NOT NULL, detector TEXT NOT NULL, "
                     "identificador TEXT NOT NULL, checked_at TEXT NOT NULL, "
                     "PRIMARY KEY (run_id, detector, identificador))")
        conn.execute("INSERT INTO coverage VALUES (?, 'REF-NULL', 'BOE-A-2099-90001', '20261208')", (LIVE_RUN,))
        conn.commit()
        self.assertEqual(self.export().published, [])
        # Where the pipeline recorded its stages, every one up to the review must be done.
        for stage, status in (("detect", "running"), ("final", "incomplete"), ("review", "waiting"),
                              ("verify", "failed")):
            with self.subTest(stage=stage, status=status):
                record_pipeline(conn, **{stage: status})
                self.assertRefused(rf"pipeline stage '{stage}' is {status}")
        conn.execute("DELETE FROM pipeline_stage WHERE stage = 'sceptic'")
        conn.commit()
        self.assertRefused(r"pipeline stage 'sceptic' is not started")
        record_pipeline(conn)
        self.assertEqual(self.export().published, [])

    def test_release_needs_the_recorded_pipeline_completion(self):
        self.build()
        copy_path = filled_legal_copy(self.tmp)
        self.assertRefused(r"no recorded pipeline stages", release=True, copy_path=copy_path)

    def test_g9_size_budgets(self):
        self.build()
        with mock.patch.dict(export.BUDGETS, {"data/funnel.json": 100}):
            self.assertRefused(r"G9 data/funnel.json")
        with mock.patch.object(export, "SITE_BUDGET", 1000):
            self.assertRefused(r"G9 whole site")
        with mock.patch.object(export, "FINDING_JSON_BUDGET", 100):
            self.assertRefused(r"G9 data/findings/ES-")

    def test_budget_cap_needs_override_and_never_exceeds_one_and_a_half(self):
        self.build()
        with mock.patch.dict("os.environ", {"AUDIT_BUDGET_USD": "0.6"}):  # spend is $0.83
            self.assertRefused(r"exceeds AUDIT_BUDGET_USD")
            self.export(budget_override=True)
        with mock.patch.dict("os.environ", {"AUDIT_BUDGET_USD": "0.5"}):
            self.assertRefused(r"1.5× AUDIT_BUDGET_USD", budget_override=True)


REGISTRY = "https://www.boe.es/datosabiertos/api/legislacion-consolidada/id/BOE-A-2099-90001"
REGISTRY_TEXT = "estatus_derogacion: S\nfecha_derogacion: 20990101\nvigencia_agotada: N"
FRESH = "2026-12-08T08:30:00Z"


def registry_evidence(endpoint="metadatos", selector=None, **changes):
    """A registry quote, its receipt and the live re-check, built without validation so the test does not depend
    on which ``models`` literals are present; ``changes`` (``quote.*``, ``receipt.*``, ``check.*``) break one part."""
    record_url = f"{REGISTRY}/{endpoint}"
    url = record_url + (f"#{selector}" if selector else "")
    quote = dict(url=url, deep_link=record_url, identificador="BOE-A-2099-90001", id_bloque=None, seq=None,
                 fecha_vigencia=None, fecha_publicacion=None, lang="es", text=REGISTRY_TEXT)
    receipt = dict(url=url, quote_sha256=quote_sha256(REGISTRY_TEXT), identificador="BOE-A-2099-90001", id_bloque=None,
                   seq=None, fecha_vigencia=None, fecha_publicacion=None, as_of=None, source_kind="boe_registry",
                   source_sha256="ab" * 32, fetched_url=record_url, fetched_at=FRESH, defective=True,
                   deep_link=record_url, deep_link_rule="registry", deep_link_ok=True, deep_link_sha256="")
    check = {"record_url": record_url, "ok": True, "fetched_at": FRESH, "source_sha256": "ab" * 32}
    for key, value in changes.items():
        part, _, name = key.partition("__")
        {"quote": quote, "receipt": receipt, "check": check}[part][name] = value
    quote["quote_sha256"] = None
    q = Quote.model_construct(**{k: v for k, v in quote.items() if k != "quote_sha256"})
    return q, QuoteReceipt.model_construct(**receipt), check


class RegistryEvidenceTests(ExportTestCase):
    """Registry metadata (``boe_registry`` receipts, packages.py): record URL links, live re-check, no act.php."""

    def check(self, *, checks=None, **changes):
        conn = ledger.connect(":memory:")
        self.addCleanup(conn.close)
        q, r, check = registry_evidence(**changes)
        return export.check_quote(q, [r], NOW, conn, "q", registry_checks=[check] if checks is None else checks)

    def test_well_formed_registry_evidence_passes_without_block_or_act_php(self):
        for endpoint, selector in (("metadatos", None), ("analisis", None), ("analisis", "posteriores"),
                                   ("analisis", "anterior:BOE-A-2099-90002:210:1")):
            with self.subTest(endpoint=endpoint, selector=selector):
                problems, receipt = self.check(endpoint=endpoint, selector=selector)
                self.assertEqual(problems, [])
                self.assertEqual(receipt.source_kind, "boe_registry")

    def test_registry_evidence_rejections(self):
        act = "https://www.boe.es/buscar/act.php?id=BOE-A-2099-90001&p=20241230&tn=1#a12"
        cases = {
            "registry deep link must be the record URL": dict(quote__deep_link=act, receipt__deep_link=act),
            "links 'https": dict(receipt__deep_link=f"{REGISTRY}/metadatos#estatus"),
            "not boe_registry/registry": dict(receipt__deep_link_rule="fecha_publicacion"),
            "verified as boe_block": dict(receipt__source_kind="boe_block"),
            "not one valid BOE ID": dict(receipt__identificador="BOE-A-2099-90002"),
            "carries a block ID": dict(quote__id_bloque="a12"),
            "not within 24 h": dict(check__fetched_at="2026-12-06T08:00:00Z"),
            "live re-check of": dict(check__ok=False),
            "saw different registry records": dict(check__source_sha256="cd" * 32),
            "link failed verification": dict(receipt__deep_link_ok=False),
        }
        for message, changes in cases.items():
            with self.subTest(message=message):
                problems, _ = self.check(**changes)
                self.assertTrue(any(message in p for p in problems), problems)
        problems, _ = self.check(checks=[])
        self.assertTrue(any("no live re-check" in p for p in problems), problems)
        stale_receipt, _ = self.check(receipt__fetched_at="2026-12-06T08:00:00Z")
        self.assertTrue(any("(G2)" in p for p in stale_receipt), stale_receipt)
        for bad in (f"{REGISTRY}/metadatos#estatus_derogacion", f"{REGISTRY}/analisis#<script>",
                    "https://www.boe.es/datosabiertos/api/legislacion-consolidada/id/BOE-X-1/metadatos"):
            with self.subTest(url=bad):
                problems, _ = self.check(quote__url=bad, receipt__url=bad)
                self.assertTrue(problems, bad)

    def test_registry_parts_agree_with_models_when_available(self):
        parts = export.registry_parts(f"{REGISTRY}/analisis#posterior:BOE-A-2099-90002:270:0")
        self.assertEqual((parts["record_url"], parts["identificador"], parts["endpoint"]),
                         (f"{REGISTRY}/analisis", "BOE-A-2099-90001", "analisis"))
        with mock.patch.object(models, "registry_url_parts", create=True, side_effect=ValueError("bad")):
            self.assertIsNone(export.registry_parts(f"{REGISTRY}/metadatos"))
        with mock.patch.object(models, "registry_url_parts", create=True, return_value=(f"{REGISTRY}/analisis", None)):
            self.assertIsNone(export.registry_parts(f"{REGISTRY}/metadatos"))   # disagreement refuses

    def test_card_labels_registry_metadata_not_as_a_quotation(self):
        conn = self.build()
        record = ledger.finding_for_item(conn, LIVE_RUN, "FLAG-D-001")
        q, r, _ = registry_evidence()
        record = record.model_copy(update={
            "finding": record.finding.model_copy(update={"quotes": [q]}),
            "verification": record.verification.model_copy(update={"receipts": [r]})})
        copy = export.load_copy(ROOT / "site/es-ley/copy.es.json")
        entry = export.public_entry(export.Published(record=record, lane="detector", status="abierto", norma=None,
                                                     bloque=None), copy, LIVE_RUN, False)
        self.assertEqual((entry["quotes"][0]["source"], entry["quotes"][0]["evidence"]),
                         ("registry", "registry_metadata"))
        renderer = export.Renderer(copy, mode="live", release=False, run_id=LIVE_RUN, now=NOW,
                                   templates=ROOT / "site/es-ley/templates")
        card = renderer.card(entry)
        self.assertIn('data-evidence="registry-metadata"', card)
        self.assertIn(export.REGISTRY_LABEL, card)
        self.assertIn(f'href="{REGISTRY}/metadatos"', card)
        self.assertNotIn("<blockquote", card)

    def test_public_registry_links_are_fragment_free_real_records(self):
        conn = self.build()
        record = ledger.finding_for_item(conn, LIVE_RUN, "FLAG-D-001")
        selector = "anterior:BOE-A-2099-90002:210:0"
        q, r, _ = registry_evidence("analisis", selector)
        record = record.model_copy(update={
            "finding": record.finding.model_copy(update={"quotes": [q]}),
            "verification": record.verification.model_copy(update={"receipts": [r]})})
        copy = export.load_copy(ROOT / "site/es-ley/copy.es.json")
        entry = export.public_entry(export.Published(record=record, lane="detector", status="abierto", norma=None,
                                                     bloque=None), copy, LIVE_RUN, False)
        quote = entry["quotes"][0]
        self.assertEqual((quote["url"], quote["deep_link"]), (f"{REGISTRY}/analisis", f"{REGISTRY}/analisis"))
        self.assertEqual(quote["registry_entry"], selector)          # the entry, kept apart from any address
        self.assertNotIn("#", json.dumps([quote["url"], quote["deep_link"]]))
        renderer = export.Renderer(copy, mode="live", release=False, run_id=LIVE_RUN, now=NOW,
                                   templates=ROOT / "site/es-ley/templates")
        self.assertNotIn(f"#{selector}", renderer.card(entry))

    @unittest.skipUnless("boe_registry" in str(QuoteReceipt.model_fields["source_kind"].annotation),
                         "models.QuoteReceipt does not accept boe_registry receipts yet")
    def test_registry_finding_exports_end_to_end(self):
        q, r, check = registry_evidence()

        def to_registry(raw):
            raw["finding"]["quotes"] = [q.model_dump(mode="json")]
            raw["verification"]["receipts"] = [r.model_dump(mode="json")]
            raw["verification"]["receipt_digest"] = receipt_digest(
                raw["finding"]["finding_id"], [q], [QuoteReceipt.model_validate(raw["verification"]["receipts"][0])])
            raw["verification"]["registry_checks"] = [check]

        self.build(changes={"ES-MAND-9101": to_registry})
        self.export()
        entry = json.loads((self.out / "data/findings/ES-MAND-9101.json").read_text(encoding="utf-8"))
        self.assertEqual(entry["quotes"][0]["source"], "registry")
        self.assertIn('data-evidence="registry-metadata"', self.html("hallazgos/ES-MAND-9101/index.html"))


class CoverageTests(ExportTestCase):
    """Negative Findings: "nothing found" only where every flag of the run was refuted on the merits."""

    def test_flags_that_did_not_proceed_are_never_reported_as_clean(self):
        conn = self.build()
        flags = {"FLAG-S-005": ("REF-NULL", "BOE-A-2099-90002"),     # T09 at stage 4: refuted on the merits
                 "FLAG-S-006": ("REF-NULL", "BOE-A-2099-90001"),     # tier_cap: never examined
                 "FLAG-S-007": ("TEXT-ORG", "BOE-A-2099-90001")}     # duplicate: never examined
        for item in load_spec()["items"]:
            detector, ident = flags.get(item["item_id"], ("REF-DER", "BOE-A-2099-99999"))
            conn.execute("INSERT INTO flag VALUES (?,?,?,?,?)", (item["item_id"], item["lane"], detector, "P2",
                                                                 json.dumps({"source": {"identificador": ident}})))
        conn.execute("CREATE TABLE coverage (run_id TEXT NOT NULL, detector TEXT NOT NULL, "
                     "identificador TEXT NOT NULL, checked_at TEXT NOT NULL, "
                     "PRIMARY KEY (run_id, detector, identificador))")
        for detector, ident in (("REF-NULL", "BOE-A-2099-90002"), ("REF-NULL", "BOE-A-2099-90001"),
                                ("TEXT-ORG", "BOE-A-2099-90001"), ("REF-DER", "BOE-A-2099-90001")):
            conn.execute("INSERT INTO coverage VALUES (?,?,?,?)", (LIVE_RUN, detector, ident, "2026-12-08T07:00:00Z"))
        conn.commit()
        self.export()
        neg = json.loads((self.out / "data/negativos.json").read_text(encoding="utf-8"))
        self.assertEqual([(c["detector"], c["identificador"]) for c in neg["coverage"]],
                         [("REF-NULL", "BOE-A-2099-90002")])
        self.assertEqual([(c["detector"], c["identificador"], [r["reason"] for r in c["reasons"]])
                          for c in neg["coverage_not_examined"]],
                         [("REF-NULL", "BOE-A-2099-90001", ["tier_cap"]),
                          ("TEXT-ORG", "BOE-A-2099-90001", ["duplicate"])])
        page = self.html("negativos/index.html")
        self.assertIn("data-not-examined", page)
        self.assertIn("No afirmamos que estas normas estén libres de defectos", page)
        self.assertNotIn("Ningún hallazgo del detector REF-NULL en Ley 1/2099", page)
        # A flag of this run that cannot be attributed withholds every clean claim.
        conn.execute("DELETE FROM flag WHERE flag_id = 'FLAG-D-002'")
        conn.commit()
        self.export()
        neg = json.loads((self.out / "data/negativos.json").read_text(encoding="utf-8"))
        self.assertEqual(neg["coverage"], [])


class AttributionAndLinkTests(ExportTestCase):
    def test_g5_exact_attributions_on_every_page_and_card(self):
        self.build()
        self.export()
        tree = read_tree(self.out)
        pages = [rel for rel in tree if rel.endswith(".html")]
        self.assertGreaterEqual(len(pages), len(ROUTES) + len(PUBLISHED))
        for rel in pages:
            text = tree[rel].decode("utf-8")
            self.assertIn("Fuente de los datos: Agencia Estatal Boletín Oficial del Estado", text, rel)
            self.assertIn("Basado en datos de la Agencia Estatal Boletín Oficial del Estado", text, rel)
            self.assertIn('href="https://www.boe.es"', text, rel)
            self.assertIn('href="aviso-legal/"', text, rel)
            self.assertIn(
                "Este sitio no constituye asesoramiento jurídico. Consulte siempre el texto oficial en boe.es "
                "y a un profesional.",
                text,
                rel,
            )
        cards = re.findall(r'<article class="card\b.*?</article>', self.html("hallazgos/index.html"), re.S)
        self.assertEqual(len(cards), 4)
        for card in cards:
            self.assertIn("Fuente de los datos: Agencia Estatal Boletín Oficial del Estado", card)
            self.assertIn("Basado en datos de la Agencia Estatal Boletín Oficial del Estado", card)
            self.assertRegex(card, r'class="deep-link" href="https://(www\.boe\.es|sede\.agenciatributaria\.gob\.es)/')
        guia = next(c for c in cards if "ES-GUIA-9002" in c)
        self.assertIn("Agencia Estatal de Administración Tributaria", guia)
        self.assertEqual(export.validate_tree(tree), [])

    def test_card_anatomy(self):
        self.build()
        self.export()
        page = self.html("hallazgos/ES-REF-9001/index.html")
        self.assertIn("Remite a una norma derogada", page)
        self.assertIn("Gravedad S1", page)
        self.assertIn("Estatal", page)
        self.assertIn("Ley 1/2099, de prueba de remisiones (ficticia) — Artículo 12", page)
        self.assertIn('href="https://www.boe.es/buscar/act.php?id=BOE-A-2099-90001&amp;p=20261203&amp;tn=1#a12"', page)
        self.assertIn("Verificado contra el texto vigente el 8 dic 2026 (en vigor desde 2026-12-04)", page)
        self.assertIn("T02, T03, T08 comprobadas (ver método)", page)
        self.assertIn("detector REF-DER → lector → escéptico → verificación → revisión", page)
        self.assertIn("Informar de un falso positivo", page)
        self.assertIn("Derecho de réplica", page)
        self.assertIn('href="./?norma=BOE-A-2099-90001#seguir"', page)
        self.assertIn("Posiblemente corregido", self.html("hallazgos/ES-TEXT-9003/index.html"))

    def test_every_relative_link_resolves_on_nested_routes(self):
        self.build()
        self.export()
        detail = self.html("hallazgos/ES-REF-9001/index.html")
        self.assertIn('<base href="../../">', detail)
        self.assertIn('<base href="./">', self.html("index.html"))
        self.assertIn('<base href="../">', self.html("metodo/index.html"))
        self.assertIn('<base href="/">', self.html("404.html"))
        tree = read_tree(self.out)
        for rel in [r for r in tree if r.endswith(".html")]:
            text = tree[rel].decode("utf-8")
            base = re.search(r'<base href="([^"]*)">', text).group(1)
            for attr, url in re.findall(r'\b(href|src|action)="([^"]*)"', text.replace(f'<base href="{base}">', "")):
                if re.match(r"^(https|mailto):", url):
                    continue
                self.assertNotRegex(url, r"^(http|javascript|data):", rel)
                target = export._resolve(rel, base, url.replace("&amp;", "&"))
                if target is not None:
                    self.assertIn(target, tree, f"{rel}: {attr}={url}")

    def test_filters_cover_category_severity_norm_and_lane(self):
        self.build()
        self.export()
        page = self.html("hallazgos/index.html")
        for name, values in (
            ("categoria", ["remite_a_derogada", "guia_contradice_ley", "errata_redaccion", "mandato_incumplido"]),
            ("gravedad", ["S1", "S2", "S3"]),
            ("norma", ["BOE-A-2099-90001", "BOE-A-2099-90002"]),
            ("carril", ["statute", "detector"]),
        ):
            select = re.search(rf'<select name="{name}">(.*?)</select>', page, re.S)
            self.assertIsNotNone(select, name)
            options = re.findall(r'<option value="([^"]*)"', select.group(1))
            self.assertEqual(options[0], "")
            self.assertCountEqual(options[1:], values)
        self.assertIn("data-findings-list", page)
        card = re.search(r'<article class="card[^>]*data-finding="ES-MAND-9101"[^>]*>', page).group(0)
        for attr in (
            'data-categoria="mandato_incumplido"',
            'data-gravedad="S2"',
            'data-norma="BOE-A-2099-90001"',
            'data-carril="detector"',
        ):
            self.assertIn(attr, card)
        js = (self.out / "assets/site.js").read_text(encoding="utf-8")
        for name in ("categoria", "gravedad", "norma", "carril"):
            self.assertIn(f'"{name}"', js)

    def test_html_is_escaped(self):
        def hostile(raw):
            raw["finding"]["title_es"] = '<script>alert(1)</script> "remite"'

        self.build(changes={"ES-TEXT-9003": hostile})
        self.export()
        page = self.html("hallazgos/ES-TEXT-9003/index.html")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)

    def test_csp_and_no_third_party_requests(self):
        self.build()
        self.export()
        for rel in ROUTES:
            text = self.html(rel)
            self.assertIn("Content-Security-Policy", text)
            self.assertNotRegex(text, r'<(script|link|img)[^>]+(src|href)="https?://', rel)


class BrandTests(ExportTestCase):
    def test_arco_is_the_static_default_and_assets_are_copied_unchanged(self):
        self.build()
        self.export()
        for rel in ("brand.js", "brand/arco-logo.svg", "brand/arco-icon.svg"):
            self.assertEqual((self.out / rel).read_bytes(), (ROOT / "web" / rel).read_bytes(), rel)
        self.assertFalse((self.out / "brand/marx-logo.svg").exists())
        for rel in ROUTES + ["hallazgos/ES-REF-9001/index.html"]:
            page = self.html(rel)
            self.assertRegex(page, r"<title>Arco · ", rel)
            self.assertIn('<img id="brand-logo" src="brand/arco-logo.svg" alt="arco"', page)
            self.assertIn('id="brand-icon" href="brand/arco-icon.svg"', page)
            self.assertIn('<script src="brand.js" defer></script>', page)
            self.assertNotIn("brand-switch", page)
            self.assertNotIn("Marx", page)
        self.assertIn("<span data-brand-name>Arco</span>", self.html("index.html"))

    def test_brand_lever_must_default_to_arco(self):
        self.build()
        web = self.tmp / "web"
        shutil.copytree(ROOT / "web" / "brand", web / "brand")
        js = (ROOT / "web" / "brand.js").read_text(encoding="utf-8")
        (web / "brand.js").write_text(re.sub(r"BRAND_LEVER = \d+;", "BRAND_LEVER = 0;", js), encoding="utf-8")
        self.assertRefused(r"does not default to Arco", web_dir=web)

    def test_i18n_tables_are_not_touched(self):
        self.build()
        self.export()
        tree = read_tree(self.out)
        self.assertNotIn("i18n.js", " ".join(tree))
        self.assertFalse(any("i18n" in t.decode("utf-8", "ignore") for r, t in tree.items() if r.endswith(".html")))


class ModeTests(ExportTestCase):
    def test_fixture_export_is_labelled_everywhere(self):
        self.build(run_id=FIXTURE_RUN, simulated=True)
        self.export(mode="fixture")
        tree = read_tree(self.out)
        for rel in [r for r in tree if r.endswith(".html")]:
            text = tree[rel].decode("utf-8")
            self.assertIn("data-fixture-banner", text, rel)
            self.assertIn("data-fixture-watermark", text, rel)
            self.assertIn("DEMOSTRACIÓN CON DATOS DE PRUEBA", text, rel)
            self.assertIn('content="noindex, nofollow"', text, rel)
        for card in re.findall(r'<article class="card\b.*?</article>', self.html("hallazgos/index.html"), re.S):
            self.assertIn('class="tag-fixture">Ficticio<', card)
        for rel in [r for r in tree if r.startswith("data/") and r.endswith(".json")]:
            self.assertIs(json.loads(tree[rel])["fixture"], True, rel)
        self.assertEqual(tree["robots.txt"], b"User-agent: *\nDisallow: /\n")
        self.assertTrue(json.loads(tree[export.MANIFEST])["fixture"])

    def test_fixture_evidence_never_makes_a_live_export(self):
        cases = [
            dict(run_id=FIXTURE_RUN),  # run ID
            dict(run_id=LIVE_RUN, simulated=True),  # simulated models and reviewer under a live-looking run ID
        ]
        for kwargs in cases:
            with self.subTest(**kwargs):
                if self.db.exists():
                    self.db.unlink()
                conn = build_db(self.db, **kwargs)
                conn.close()
                self.assertRefused(r"fixture evidence cannot make a live export", mode="live")
                self.assertFalse(self.out.exists())

    def test_pipeline_fixture_mode_marker_blocks_live_export(self):
        conn = self.build()
        conn.execute("CREATE TABLE pipeline_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO pipeline_meta VALUES ('mode', 'fixture')")
        conn.commit()
        self.assertRefused(r"pipeline_meta.mode = 'fixture'")

    def test_fixture_database_path_blocks_live_export(self):
        fixture_dir = self.tmp / "fixtures"
        fixture_dir.mkdir()
        self.db = fixture_dir / "audit_es.sqlite3"
        self.build()
        self.assertRefused(r"database under a fixture directory")

    def test_fixture_mode_refuses_live_data(self):
        self.build()
        self.assertRefused(r"no fixture evidence", mode="fixture")

    def test_release_refuses_fixture_data_and_legal_placeholders(self):
        self.build(run_id=FIXTURE_RUN, simulated=True)
        self.assertRefused(r"release export needs live data", mode="fixture", release=True)
        self.db.unlink()
        self.build()
        err = self.assertRefused(r"legal placeholders", release=True)
        self.assertTrue(any(p.startswith("legal.responsable") for p in err.problems))

    def test_draft_shows_placeholders_and_release_with_filled_legal_copy_indexes(self):
        conn = self.build()
        self.export()
        legal = self.html("aviso-legal/index.html")
        self.assertIn('<span class="pending">[PENDIENTE: entidad responsable]</span>', legal)
        self.assertIn("data-draft-banner", legal)
        self.assertIn('content="noindex, nofollow"', legal)
        self.assertIn('class="btn is-pending"', self.html("hallazgos/index.html"))

        record_pipeline(conn)
        write_request_log(self.db)
        self.export(release=True, copy_path=filled_legal_copy(self.tmp))
        legal = self.html("aviso-legal/index.html")
        self.assertNotIn("PENDIENTE", legal)
        self.assertNotIn("data-draft-banner", legal)
        self.assertIn('content="index, follow"', legal)
        self.assertEqual((self.out / "robots.txt").read_bytes(), b"User-agent: *\nAllow: /\n")
        page = self.html("hallazgos/ES-REF-9001/index.html")
        self.assertIn('href="mailto:fp@example.org?subject=%5BFP%5D%20ES-REF-9001"', page)
        self.assertIn("mailto:contacto@example.org", self.html("index.html"))

    def test_attribution_wording_in_copy_is_enforced(self):
        self.build()
        copy = json.loads((ROOT / "site/es-ley/copy.es.json").read_text(encoding="utf-8"))
        copy["atribucion"]["cita_literal"] = "Fuente: BOE"
        copy_path = self.tmp / "copy.es.json"
        copy_path.write_text(json.dumps(copy, ensure_ascii=False), encoding="utf-8")
        self.assertRefused(r"cita_literal must be exactly", copy_path=copy_path)


class RequestLogGateTests(ExportTestCase):
    """G7 in the standalone export: the run's request log is checked before any file is swapped in."""

    def test_a_breached_log_refuses_and_keeps_the_previous_site(self):
        conn = self.build()
        self.export()
        before = read_tree(self.out)
        write_request_log(self.db, hosts=("www.boe.es", "www.congreso.es"))
        self.assertRefused(r"G7: .*www\.congreso\.es")
        record_pipeline(conn)
        self.assertRefused(r"G7: ", release=True, copy_path=filled_legal_copy(self.tmp))
        self.assertEqual(read_tree(self.out), before)

    def test_an_unparseable_or_foreign_run_log_refuses(self):
        self.build()
        log = write_request_log(self.db)
        log.write_text(log.read_text(encoding="utf-8") + "not json\n", encoding="utf-8")
        self.assertRefused(r"G7: .*not a log entry")
        log.write_text(log.read_text(encoding="utf-8").replace("not json\n", "").replace(LIVE_RUN, "mvp-other"),
                       encoding="utf-8")
        self.assertRefused(r"G7: .*run_id 'mvp-other' is not")

    def test_a_release_needs_the_log_and_a_draft_of_a_hand_built_db_does_not(self):
        conn = self.build()
        self.export()                                    # draft without a log: legacy, hand-built databases
        record_pipeline(conn)
        self.assertRefused(r"G7: no request log", release=True, copy_path=filled_legal_copy(self.tmp))
        write_request_log(self.db)
        self.export(release=True, copy_path=filled_legal_copy(self.tmp))

    def test_the_log_is_found_through_an_open_connection(self):
        conn = self.build()
        write_request_log(self.db, hosts=("www.congreso.es",))
        with mock.patch.object(export, "datetime", wraps=datetime) as source_clock:
            source_clock.now.return_value = NOW
            with self.assertRaisesRegex(export.ExportError, "refused") as ctx:
                export.export_site(conn, self.out)
        self.assertIn("G7", "\n".join(ctx.exception.problems))


class OutputDirectoryTests(ExportTestCase):
    def test_refuses_to_replace_a_foreign_directory(self):
        self.build()
        self.out.mkdir(parents=True)
        (self.out / "notes.txt").write_text("not an export", encoding="utf-8")
        (self.out / export.MANIFEST).write_text('{"generator":"another-project"}', encoding="utf-8")
        self.assertRefused(r"not a previous export")
        self.assertEqual((self.out / "notes.txt").read_text(encoding="utf-8"), "not an export")

    def test_refuses_source_directories(self):
        self.build()
        for target in (ROOT, ROOT / "site" / "es-ley", ROOT / "web", ROOT / "site"):
            with self.subTest(target=target):
                with self.assertRaises(export.ExportError):
                    export.export_site(self.db, target, now=NOW)

    def test_stale_files_from_a_previous_export_are_removed(self):
        self.build()
        self.export()
        (self.out / "hallazgos" / "ES-OLD-0001").mkdir()
        (self.out / "hallazgos" / "ES-OLD-0001" / "index.html").write_text("old", encoding="utf-8")
        self.export()
        self.assertFalse((self.out / "hallazgos" / "ES-OLD-0001").exists())
        manifest = json.loads((self.out / export.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(sorted(manifest["files"]), sorted(r for r in read_tree(self.out) if r != export.MANIFEST))

    def test_default_output_is_git_ignored(self):
        ignore = (ROOT / "site/es-ley/.gitignore").read_text(encoding="utf-8").split()
        self.assertIn("data/", ignore)
        self.assertEqual(export.DEFAULT_OUT, ROOT / "site/es-ley/data")
        self.assertEqual(export.output_dir_for(ROOT / "site/es-ley"), ROOT / "site/es-ley/data")
        self.assertEqual(export.output_dir_for(self.tmp / "site"), self.tmp / "site")


class CliTests(ExportTestCase):
    def test_cli_exports_and_reports(self):
        self.build(run_id=FIXTURE_RUN, simulated=True)
        with mock.patch("sys.stdout") as stdout:
            code = export.main(
                ["--db", str(self.db), "--out", str(self.out), "--mode", "fixture", "--now", "2026-12-08T12:00:00Z"]
            )
        self.assertEqual(code, 0)
        self.assertIn("4 finding(s)", "".join(str(c.args[0]) for c in stdout.write.call_args_list if c.args))
        self.assertTrue((self.out / "index.html").is_file())

    def test_public_api_enforces_live_clock_and_precision(self):
        self.build()
        for overrides in ({"now": NOW}, {"min_precision": 0.7}):
            with self.subTest(overrides=overrides), self.assertRaises(export.ExportError):
                export.export_site(self.db, self.out, **overrides)

    def test_cli_refuses_now_for_live_exports(self):
        self.build()
        with mock.patch("sys.stderr"):
            code = export.main(["--db", str(self.db), "--out", str(self.out), "--now", "2026-12-08T12:00:00Z"])
        self.assertEqual(code, 2)
        self.assertFalse(self.out.exists())

    def test_review_csv_lists_stage_6_survivors_with_digests(self):
        conn = self.build()
        conn.execute("DELETE FROM stage_event WHERE stage = 7")
        conn.commit()
        path = self.tmp / "review.csv"
        self.assertEqual(export.write_review_csv(self.db, LIVE_RUN, path), 4)
        rows = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0].split(","), list(ledger.REVIEW_CSV_COLUMNS))
        self.assertEqual(len(rows), 5)
        with self.assertRaises(export.ExportError):
            export.write_review_csv(self.db, LIVE_RUN, path)


if __name__ == "__main__":
    unittest.main()
