"""Stage 5 (``verify.py``): the two official ``/analisis`` reference shapes and the audit-date temporal identity.

* Every stage reads ``/analisis`` through ``relations.iter_references`` (the Stage 1 parser), so the nested
  ``posteriores[].posterior[]`` and the flat ``posteriores[{id_norma, relacion, texto}]`` shapes give the same
  references, wrapped in ``data`` (an object or a list) or not.
* B2: a quoted version that was in force on the audit date D and was superseded after D is ``possibly_fixed``
  (``superseded_since_audit``), never sent back to Stage 2 (which would pick the same D version, pay Stages 3–4
  again and loop), and no card presents the D wording as the text in force today.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from despatch.audit.es import ledger, packages, relations, verify
from despatch.audit.es import pipeline as P

QUOTED = ("BOE-A-1994-26003", "a2-2")          # the fixture's REF finding quotes this block (seq 0, since 20190306)
FUTURE_VERSION = (
    '        <version id_norma="BOE-A-2026-30010" fecha_publicacion="20261214" fecha_vigencia="20261215">\n'
    '          <p class="articulo">Artículo 21 bis. Solicitud de reparaciones.</p>\n'
    '          <p class="parrafo">El arrendatario comunicará al arrendador las reparaciones necesarias conforme a '
    'lo previsto en el artículo 21 bis.</p>\n'
    '        </version>\n')
EMPTY_SUMARIO = {"data": {"sumario": {"diario": []}}}


def fixture_copy(target: Path, *, future_version: bool = False, sumario_days: int = 0) -> Path:
    """A private copy of tests/audit_es/fixtures/pipeline/. ``future_version`` adds, to the live block the REF
    finding quotes, a version that enters into force on 20261215 (after D = 20261208 and after the Stage 5 clock
    of 20261209); ``sumario_days`` adds empty BOE issues from 20261209 on, so a later clock can sweep corrigenda."""
    shutil.copytree(P.FIXTURE_DIR, target)
    if future_version:
        path = target / "live" / "block" / QUOTED[0] / f"{QUOTED[1]}.xml"
        xml = path.read_text(encoding="utf-8")
        marker = "      </bloque>"
        assert xml.count(marker) == 1
        path.write_text(xml.replace(marker, FUTURE_VERSION + marker), encoding="utf-8")
    day = datetime(2026, 12, 9)
    for n in range(sumario_days):
        name = (day + timedelta(days=n)).strftime("%Y%m%d")
        (target / "live" / "sumario" / f"{name}.json").write_text(json.dumps(EMPTY_SUMARIO), encoding="utf-8")
    return target


NESTED = {"data": [{"referencias": [{
    "anteriores": {"anterior": {"id_norma": "BOE-A-1964-23062", "relacion": {"codigo": "210", "texto": "DEROGA"},
                                "texto": "el Decreto 4104/1964"}},
    "posteriores": [{"posterior": [
        {"id_norma": "BOE-A-2026-20480", "relacion": {"codigo": "201", "texto": "CORRECCIÓN de errores"},
         "texto": "en el art. 10"},
        {"id_norma": "BOE-A-2023-12203", "relacion": {"codigo": "407", "texto": "SE AÑADE"}, "texto": "la DA 12"}]}],
}]}]}
FLAT = {"data": {"referencias": {
    "anteriores": [{"id_norma": "BOE-A-1964-23062", "relacion": {"codigo": "210", "texto": "DEROGA"},
                    "texto": "el Decreto 4104/1964"}],
    "posteriores": [
        {"id_norma": "BOE-A-2026-20480", "relacion": {"codigo": "201", "texto": "CORRECCIÓN de errores"},
         "texto": "en el art. 10"},
        {"id_norma": "BOE-A-2023-12203", "relacion": {"codigo": "407", "texto": "SE AÑADE"}, "texto": "la DA 12"}],
}}}


class AnalisisShapesTest(unittest.TestCase):
    EXPECTED_POST = [("BOE-A-2026-20480", "201"), ("BOE-A-2023-12203", "407")]

    def test_nested_and_flat_shapes_read_alike_in_every_wrapper(self):
        record = FLAT["data"]
        for name, payload in (("nested", NESTED), ("flat", FLAT), ("flat_record_only", record),
                              ("flat_in_list", {"data": [record]}), ("bare_list", [record])):
            with self.subTest(name):
                post = verify.analisis_posteriores(payload)
                self.assertEqual([(r["id_norma"], r["relacion_codigo"]) for r in post], self.EXPECTED_POST)
                self.assertEqual(post[0]["relacion_texto"], "CORRECCIÓN de errores")
                self.assertEqual(post[0]["texto"], "en el art. 10")
                ant = verify.analisis_anteriores(payload)
                self.assertEqual([(r["id_norma"], r["relacion_codigo"]) for r in ant], [("BOE-A-1964-23062", "210")])

    def test_same_references_as_stage1_and_the_registry_packages(self):
        for payload in (NESTED, FLAT):
            record = verify.analisis_records(payload)[0]
            stage1 = [(r["direction"], r["id_norma"], r["relacion_codigo"]) for r in relations.iter_references(record)]
            entries = [(e["direction"], e["id_norma"], e["codigo"]) for e in packages.analisis_entries(record)]
            stage5 = [("anterior", r["id_norma"], r["relacion_codigo"]) for r in verify.analisis_anteriores(payload)] \
                + [("posterior", r["id_norma"], r["relacion_codigo"]) for r in verify.analisis_posteriores(payload)]
            self.assertEqual(stage1, stage5)
            self.assertEqual(entries, stage5)

    def test_entries_without_a_code_or_norm_are_skipped_not_invented(self):
        payload = {"data": {"referencias": {"posteriores": [
            {"id_norma": "BOE-A-2026-1", "relacion": "SE MODIFICA"},           # no codigo
            {"relacion": {"codigo": "201"}},                                   # no id_norma
            {"id_norma": "BOE-A-2026-2", "relacion": {"codigo": "202", "texto": "CORRECCIÓN"}}]}}}
        self.assertEqual([r["id_norma"] for r in verify.analisis_posteriores(payload)], ["BOE-A-2026-2"])


def _rows(db: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return [tuple(r) for r in conn.execute(sql)]
    finally:
        conn.close()


class SupersededAfterAuditDateTest(unittest.TestCase):
    """The quoted version (in force on D = 20261208) is superseded on 20261215; Stage 5 runs on 20261216."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="audit-es-verify-"))
        fixtures = fixture_copy(cls.tmp / "fixtures", future_version=True, sumario_days=10)
        cls.cfg = P.fixture_config(root=cls.tmp / "run", fixtures_dir=fixtures)
        cls.now = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
        cls.results = P.run(cls.cfg, backend=P.FixtureBackend(now=cls.now))
        cls.db = Path(cls.cfg.db_path)
        cls.conn = ledger.connect(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def ref_item(self) -> tuple[str, str]:
        """The published REF finding (the one quoting ``QUOTED``)."""
        for (lane, item), state in ledger.item_states(self.conn, self.cfg.run_id).items():
            record = ledger.finding_for_item(self.conn, self.cfg.run_id, item)
            if record and record.finding.detector.startswith("REF-") and state.stages[7].status == "confirmed":
                return lane, item
        self.fail("the fixture run published no REF finding")

    def test_possibly_fixed_without_any_rerun_or_repeated_model_call(self):
        lane, item = self.ref_item()
        state = ledger.item_states(self.conn, self.cfg.run_id)[(lane, item)]
        self.assertEqual(state.stages[5].status, "possibly_fixed")
        self.assertEqual(state.stages[7].status, "confirmed")
        reruns = _rows(self.db, "SELECT item_id FROM stage_event WHERE reason LIKE 'incomplete:rerun%'")
        self.assertEqual(reruns, [])
        per_stage = _rows(self.db, f"SELECT stage, COUNT(*) FROM stage_event WHERE item_id = '{item}' "
                                   "AND stage IN (3, 4) GROUP BY stage ORDER BY stage")
        self.assertEqual(per_stage, [(3, 1), (4, 1)])               # Stages 3–4 were paid once, never again
        attempts = {r[0] for r in _rows(self.db, f"SELECT attempt FROM stage_event WHERE item_id = '{item}'")}
        self.assertEqual(len(attempts), 1, attempts)                    # one attempt from Stage 2 to the review

    def test_the_record_keeps_the_audit_date_version_and_discloses_the_new_one(self):
        lane, item = self.ref_item()
        record = ledger.finding_for_item(self.conn, self.cfg.run_id, item)
        receipt = next(r for r in record.verification.receipts if r.id_bloque == QUOTED[1])
        self.assertEqual((receipt.seq, receipt.fecha_vigencia, receipt.as_of), (0, "20190306", "20261208"))
        superseded = [c for c in record.verification.corrections if c["kind"] == "superseded_since_audit"]
        self.assertEqual(len(superseded), 1)
        self.assertEqual((superseded[0]["fecha_vigencia_at_audit"], superseded[0]["fecha_vigencia_now"],
                          superseded[0]["id_norma_now"]), ("20190306", "20261215", "BOE-A-2026-30010"))
        self.assertEqual(record.possibly_fixed, record.verification.corrections)

    def test_the_card_never_calls_the_audit_date_text_current(self):
        lane, item = self.ref_item()
        record = ledger.finding_for_item(self.conn, self.cfg.run_id, item)
        pages = list(Path(self.cfg.site_dir).rglob(f"hallazgos/{record.finding.finding_id}/index.html"))
        self.assertEqual(len(pages), 1, pages)
        page = pages[0].read_text(encoding="utf-8")
        self.assertIn("contra el texto en vigor en la fecha de la auditoría", page)
        self.assertIn("ya no es el vigente", page)
        self.assertIn("15", page)                                       # the date the new wording took effect
        self.assertNotIn("Verificado contra el texto vigente", page)
        data = json.loads(next(Path(self.cfg.site_dir).rglob(f"{record.finding.finding_id}.json")).read_text("utf-8")) \
            if list(Path(self.cfg.site_dir).rglob(f"{record.finding.finding_id}.json")) else None
        if data is not None:
            entry = data.get("finding", data)
            self.assertEqual(entry["status"], "posiblemente_corregido")
            self.assertEqual(entry["superseded_since_audit"][0]["fecha_vigencia_now"], "20261215")

    def test_a_version_in_force_only_later_than_today_changes_nothing(self):
        """Stage 5 on 20261209 (the default fixture clock): the 20261215 version is not in force yet."""
        tmp = Path(tempfile.mkdtemp(prefix="audit-es-verify-early-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        cfg = P.fixture_config(root=tmp / "run", fixtures_dir=fixture_copy(tmp / "fixtures", future_version=True))
        P.run(cfg)
        conn = ledger.connect(cfg.db_path)
        self.addCleanup(conn.close)
        for (lane, item), state in ledger.item_states(conn, cfg.run_id).items():
            record = ledger.finding_for_item(conn, cfg.run_id, item)
            if record and record.finding.detector.startswith("REF-") and state.stages[7].status == "confirmed":
                self.assertEqual(state.stages[5].status, "survived")
                self.assertEqual(record.verification.corrections, [])
                break
        else:
            self.fail("the fixture run published no REF finding")


if __name__ == "__main__":
    unittest.main()
