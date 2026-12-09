"""Stage 6 (§3.7): the corrigenda sweep (S9, R10 shapes, Sunday 404s), already-corrected vs possibly-fixed,
pending bills, duplicate collapse across resumed runs, receipt integrity and Negative Findings. Recorded
fixtures plus an in-memory BOE stub; no network, no spend."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from despatch.audit.es import agents, ledger, novelty, verify
from despatch.audit.es.verify import LiveDoc, LiveSourceError

from .test_agents import KEY, LIVE, NOW, build_review_db, corpus, fixture_caller

NORMS = {"BOE-A-2099-7001": {"numero_oficial": "90/2099"}, "BOE-A-2099-7002": {"numero_oficial": "91/2099"}}


def sumario(*items, nested=False, seccion=None) -> dict:
    """A sumario payload; ``nested`` puts each item in its own department with a dict (not list) container.
    ``seccion`` adds the section fields (e.g. ``{"codigo": "2A"}``)."""
    if nested:
        deps = [{"nombre": "D", "epigrafe": {"item": it}} for it in items]
    else:
        deps = {"nombre": "D", "item": list(items)}
    return {"status": {"code": "200"},
            "data": {"sumario": {"diario": {"seccion": {**(seccion or {}), "departamento": deps}}}}}


def analisis(*refs) -> dict:
    anterior = [{"id_norma": n, "relacion": {"codigo": c, "texto": "x"}, "texto": t} for n, c, t in refs]
    return {"data": {"referencias": {"anteriores": {"anterior": anterior[0] if len(anterior) == 1 else anterior}}}}


class StubBOE:
    """``sumarios``/``analises`` map a key to a payload, an HTTP status or an exception; missing keys are 404."""

    def __init__(self, sumarios=None, analises=None):
        self.sumarios = sumarios or {}
        self.analises = analises or {}
        self.calls: list[str] = []

    def _doc(self, table, key, url):
        self.calls.append(url)
        value = table.get(key, 404)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return LiveDoc(url, value, b"", "2099-12-04T08:00:00Z")
        return LiveDoc(url, 200, json.dumps(value).encode(), "2099-12-04T08:00:00Z")

    def sumario(self, day):
        return self._doc(self.sumarios, day, f"sumario:{day}")

    def analisis(self, ident):
        return self._doc(self.analises, ident, f"analisis:{ident}")


def corrigenda_stub() -> StubBOE:
    """20991201 (a Tuesday) is the recorded fixture day (7020 corrects art. 12 of 7002); 20991202 is an issue
    without items; 20991203 has a correction of art. 6 of 7001, a modification of 7001, a correction whose
    analysis is missing (title only), a look-alike number (190/2099) and an unrelated order."""
    day1 = json.loads((LIVE / "sumario" / "20991201.json").read_text(encoding="utf-8"))
    return StubBOE(
        sumarios={"20991201": day1, "20991202": sumario(), "20991203": sumario(
            {"identificador": "BOE-A-2099-7030", "titulo": "Corrección de errores de la Ley 90/2099, de 1 de enero."},
            {"identificador": "BOE-A-2099-7031", "titulo": "Ley 95/2099, por la que se modifica la Ley 90/2099."},
            {"identificador": "BOE-A-2099-7032", "titulo": "Corrección de erratas de la Ley 90/2099."},
            {"identificador": "BOE-A-2099-7034", "titulo": "Corrección de errores de la Ley 190/2099."},
            {"identificador": "BOE-A-2099-7033", "titulo": "Orden por la que se convocan premios."},
            nested=True)},
        analises={
            "BOE-A-2099-7020": json.loads((LIVE / "analisis" / "BOE-A-2099-7020.json").read_text(encoding="utf-8")),
            "BOE-A-2099-7030": analisis(("BOE-A-2099-7001", "201", "del art. 6")),
            "BOE-A-2099-7031": analisis(("BOE-A-2099-7001", "210", "modifica el art. 9"),
                                        ("BOE-A-2099-7999", "210", "otra norma")),
        })


class SweepTest(unittest.TestCase):
    def test_sumario_items_any_container_shape(self):
        day1 = json.loads((LIVE / "sumario" / "20991201.json").read_text(encoding="utf-8"))
        self.assertEqual([i["identificador"] for i in novelty.sumario_items(day1)],
                         ["BOE-A-2099-7020", "BOE-A-2099-7021"])
        one = {"identificador": "BOE-A-1", "titulo": "t"}
        for payload in (sumario(one), sumario(one, nested=True), [sumario(one), sumario(one)]):
            self.assertEqual(novelty.sumario_items(payload), [one])

    def test_days_between_crosses_months_and_years(self):
        self.assertEqual(novelty.days_between("20991230", "21000102"), ["20991230", "20991231", "21000101", "21000102"])
        self.assertEqual(novelty.days_between("20991202", "20991201"), [])

    def test_sweep_classifies_corrections_modifications_and_titles(self):
        source = corrigenda_stub()
        hits = novelty.corrigenda_sweep(source, since="20991201", until="20991203", norms=NORMS)
        self.assertEqual([(c.boe_item, c.kind, c.texto) for c in hits["BOE-A-2099-7002"]],
                         [("BOE-A-2099-7020", "correction", "del art. 12")])
        self.assertEqual([(c.boe_item, c.kind, c.relacion_codigo) for c in hits["BOE-A-2099-7001"]],
                         [("BOE-A-2099-7030", "correction", "201"), ("BOE-A-2099-7031", "modification", "210"),
                          ("BOE-A-2099-7032", "title_match", None)])
        self.assertNotIn("BOE-A-2099-7999", hits)                            # not one of the finding's norms
        self.assertIn("sumario:20991202", source.calls)
        # Titles are not evidence: every legislative item is read through its analysis, once.
        for item in ("7020", "7021", "7030", "7031", "7032", "7033", "7034"):
            self.assertEqual(source.calls.count(f"analisis:BOE-A-2099-{item}"), 1, item)

    def test_unrelated_looking_title_whose_analysis_touches_the_norm(self):
        source = StubBOE(
            sumarios={"20991201": sumario(
                {"identificador": "BOE-A-2099-7040",
                 "titulo": "Real Decreto 12/2099, por el que se aprueba el Reglamento de premios culturales."},
                {"identificador": "BOE-A-2099-7041", "titulo": "Resolución sobre subvenciones."},
                seccion={"codigo": "1", "nombre": "I. Disposiciones generales"})},
            analises={"BOE-A-2099-7040": analisis(("BOE-A-2099-7002", "210", "modifica el art. 12"))})
        hits = novelty.corrigenda_sweep(source, since="20991201", until="20991201", norms=NORMS)
        self.assertEqual([(c.boe_item, c.kind, c.relacion_codigo, c.texto) for c in hits["BOE-A-2099-7002"]],
                         [("BOE-A-2099-7040", "modification", "210", "modifica el art. 12")])
        self.assertNotIn("BOE-A-2099-7001", hits)

    def test_missing_analysis_falls_back_to_a_title_naming_the_norm(self):
        source = StubBOE(sumarios={"20991201": sumario(
            {"identificador": "BOE-A-2099-7042", "titulo": "Ley 96/2099, de reforma de la Ley 91/2099."})})
        hits = novelty.corrigenda_sweep(source, since="20991201", until="20991201", norms=NORMS)
        self.assertEqual([(c.boe_item, c.kind) for c in hits["BOE-A-2099-7002"]], [("BOE-A-2099-7042", "title_match")])

    def test_personnel_and_non_legislative_items_are_not_analysed(self):
        appointment = {"identificador": "BOE-A-2099-7050", "titulo": "Real Decreto 1/2099, por el que se nombra."}
        source = StubBOE(sumarios={
            "20991201": sumario(appointment, seccion={"codigo": "2A", "nombre": "II. Autoridades y personal"}),
            "20991203": sumario({"identificador": "BOE-B-2099-1", "titulo": "Anuncio de licitación."},
                                {"identificador": "BOE-A-2099-7051", "titulo": "Orden de tasas."},
                                seccion={"codigo": "3", "nombre": "III. Otras disposiciones"})},
            analises={"BOE-A-2099-7051": analisis(("BOE-A-2099-7001", "211", "añade el art. 9 bis"))})
        source.sumarios["20991202"] = sumario()
        hits = novelty.corrigenda_sweep(source, since="20991201", until="20991203", norms=NORMS)
        self.assertNotIn("analisis:BOE-A-2099-7050", source.calls)
        self.assertNotIn("analisis:BOE-B-2099-1", source.calls)
        self.assertEqual([c.boe_item for c in hits["BOE-A-2099-7001"]], ["BOE-A-2099-7051"])   # section III is read

    def test_only_a_sunday_404_means_no_issue(self):
        quiet = StubBOE(sumarios={"20991205": sumario()})                    # Saturday issue, Sunday 404
        self.assertEqual(novelty.corrigenda_sweep(quiet, since="20991205", until="20991206", norms=NORMS), {})
        with self.assertRaisesRegex(LiveSourceError, "Monday to Saturday"):
            novelty.corrigenda_sweep(StubBOE(), since="20991207", until="20991207", norms=NORMS)   # a Monday

    def test_bounds_and_cache_never_fake_a_complete_sweep(self):
        items = ({"identificador": f"BOE-A-2099-{n}", "titulo": "Orden."} for n in range(8000, 8005))
        day = {"20991201": sumario(*items)}
        analises = {f"BOE-A-2099-{n}": analisis() for n in range(8000, 8005)}
        cache = novelty.MemorySweepCache()
        with self.assertRaisesRegex(LiveSourceError, "bound of 3"):
            novelty.corrigenda_sweep(StubBOE(sumarios=day, analises=analises),
                                     since="20991201", until="20991201", norms=NORMS, cache=cache, max_fetches=3)
        resumed = StubBOE(sumarios={}, analises={f"BOE-A-2099-{n}": analisis() for n in range(8000, 8005)})
        self.assertEqual(novelty.corrigenda_sweep(resumed, since="20991201", until="20991201", norms=NORMS, cache=cache,
                                                  max_fetches=3), {})
        self.assertEqual(resumed.calls, ["analisis:BOE-A-2099-8003", "analisis:BOE-A-2099-8004"])   # the rest is cached
        with self.assertRaisesRegex(LiveSourceError, "day bound"):
            novelty.corrigenda_sweep(StubBOE(), since="20990101", until="20991231", norms=NORMS)
        garbled = StubBOE(sumarios={"20991201": sumario({"identificador": "BOE-A-2099-7030", "titulo": "Orden."})})
        garbled.analises["BOE-A-2099-7030"] = 200                            # 200 with an empty body
        with self.assertRaisesRegex(LiveSourceError, "unparseable"):
            novelty.corrigenda_sweep(garbled, since="20991201", until="20991201", norms=NORMS)
        failed = novelty.MemorySweepCache()
        with self.assertRaises(LiveSourceError):
            novelty.corrigenda_sweep(StubBOE(sumarios={"20991201": 503}), since="20991201", until="20991201",
                                     norms=NORMS, cache=failed)
        self.assertEqual(failed.entries, {})                                 # failures are never cached

    def test_sweep_infrastructure_failures_raise(self):
        for stub in (StubBOE(sumarios={"20991201": 503}),
                     StubBOE(sumarios={"20991201": LiveSourceError("timeout")}),
                     StubBOE(sumarios={"20991201": sumario({"identificador": "BOE-A-2099-7030",
                                                             "titulo": "Corrección de errores de la Ley 90/2099."})},
                             analises={"BOE-A-2099-7030": 429})):
            with self.subTest(calls=stub.sumarios), self.assertRaises(LiveSourceError):
                novelty.corrigenda_sweep(stub, since="20991201", until="20991201", norms=NORMS)


class Stage6Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = build_review_db(self.tmp / "audit.sqlite3")
        self.run_id = corpus()["run_id"]
        self.adapter = agents.FixtureAdapter.from_file(Path(__file__).parent / "fixtures" / "review" / "replies.json")
        self.caller = fixture_caller(self.conn, self.adapter)
        live = verify.FixtureLiveSource(LIVE, fetched_at="2099-12-02T08:59:00Z")
        for _ in range(2):                                                    # the second pass retries F6
            agents.run_stage3(self.conn, self.run_id, audit_date="20991201", caller=self.caller)
        agents.run_stage4(self.conn, self.run_id, caller=self.caller)
        verify.run_stage5(self.conn, self.run_id, live=live, caller=self.caller, now=NOW)
        self.assertEqual([p.item_id for p in ledger.pending(self.conn, self.run_id, 6)], ["F1", "F4", "F5"])

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def state(self, item, stage=6):
        return ledger.item_states(self.conn, self.run_id)[("statute", item)].stages[stage]

    def stage6_calls(self):
        return [r.item_id for r in self.adapter.calls if r.stage == 6]

    def test_corrigenda_discard_flag_and_pending_bill(self):
        bills = [{"bill_id": "121/000009", "title": "Proyecto de Ley", "bocg_date": "20991120", "stage": "Comisión",
                  "source_url": "https://www.congreso.es/x", "targets": [{"identificador": "BOE-A-2099-7001",
                                                                          "id_bloque": "a5"}]},
                 {"bill_id": "121/000010", "targets": [{"identificador": "BOE-A-2099-7001", "id_bloque": "a9"}]}]
        summary = novelty.run_stage6(self.conn, self.run_id, caller=self.caller, corrigenda=corrigenda_stub(),
                                     until="20991203", bills=bills, now=NOW)
        # F4 quotes art. 6 of 7001, which 7030 corrects: T08, discarded before collapse (so F1 stays the card).
        self.assertEqual((self.state("F4").status, self.state("F4").row.reason), ("discarded", "already_corrected"))
        f4 = ledger.finding_for_item(self.conn, self.run_id, "F4")
        self.assertEqual(f4.possibly_fixed[0]["boe_item"], "BOE-A-2099-7030")
        # F1 (art. 5) is only touched: it survives, flagged for the reviewer, with the bill annotated.
        self.assertEqual(self.state("F1").status, "possibly_fixed")
        f1 = ledger.finding_for_item(self.conn, self.run_id, "F1")
        self.assertEqual([c["kind"] for c in f1.possibly_fixed], ["correction", "modification", "title_match"])
        self.assertEqual(f1.pending_bill["bill_id"], "121/000009")
        self.assertEqual(f1.other_occurrences, [])
        self.assertEqual(self.state("F5").row.reason, "adversary_upheld")
        self.assertEqual(sorted(self.stage6_calls()), ["F1", "F5"])           # no adversary call for a discard
        self.assertEqual((summary.possibly_fixed, summary.discarded), (1, 2))
        self.assertEqual(ledger.funnel(self.conn, self.run_id)["lanes"]["statute"]["6"]["possibly_fixed"], 1)
        self.assertEqual([r["item_id"] for r in ledger.review_rows(self.conn, self.run_id)], ["F1"])
        self.assertEqual(ledger.check_invariants(self.conn, self.run_id, full_review=False), [])

    def test_sweep_is_cached_in_the_database_across_resumed_runs(self):
        first = corrigenda_stub()
        novelty.run_stage6(self.conn, self.run_id, caller=self.caller, corrigenda=StubBOE(sumarios={"20991201": 500}),
                           until="20991201", now=NOW)
        novelty.run_stage6(self.conn, self.run_id, caller=self.caller, corrigenda=first, until="20991201", now=NOW)
        self.assertIn("sumario:20991201", first.calls)
        cached = self.conn.execute("SELECT kind, key, status FROM corrigenda_cache ORDER BY kind, key").fetchall()
        self.assertIn(("sumario", "20991201", 200), [tuple(r) for r in cached])
        self.assertIn(("analisis", "BOE-A-2099-7020", 200), [tuple(r) for r in cached])
        self.assertNotIn("analisis", {r[0] for r in cached if r[1] == "BOE-A-2099-7021"})   # 404: asked again later
        again = StubBOE()
        hits = novelty.corrigenda_sweep(again, since="20991201", until="20991201", norms=NORMS,
                                        cache=novelty.DbSweepCache(self.conn))
        self.assertEqual([c.boe_item for c in hits["BOE-A-2099-7002"]], ["BOE-A-2099-7020"])
        self.assertEqual(again.calls, ["analisis:BOE-A-2099-7021"])

    def test_sweep_failure_leaves_every_item_incomplete(self):
        novelty.run_stage6(self.conn, self.run_id, caller=self.caller, corrigenda=StubBOE(sumarios={"20991201": 500}),
                           until="20991201", now=NOW)
        self.assertEqual([self.state(i).status for i in ("F1", "F4", "F5")], ["incomplete"] * 3)
        self.assertEqual(self.stage6_calls(), [])
        self.assertNotIn("discarded", ledger.funnel(self.conn, self.run_id)["lanes"]["statute"]["6"])
        novelty.run_stage6(self.conn, self.run_id, caller=self.caller, corrigenda=corrigenda_stub(), until="20991201",
                           now=NOW)
        self.assertEqual(self.state("F1").status, "survived")
        self.assertEqual(self.state("F4").row.reason, "duplicate_of:" + ledger.finding_for_item(
            self.conn, self.run_id, "F1").finding.finding_id)
        self.assertEqual(ledger.check_invariants(self.conn, self.run_id, full_review=False), [])

    def test_resumed_run_keeps_one_card_per_root_cause(self):
        novelty.run_stage6(self.conn, self.run_id, caller=self.caller, limit=1, now=NOW)
        self.assertEqual(self.state("F1").status, "survived")
        self.assertEqual(self.state("F4").status, "pending")
        novelty.run_stage6(self.conn, self.run_id, caller=self.caller, now=NOW)
        f1 = ledger.finding_for_item(self.conn, self.run_id, "F1").finding.finding_id
        self.assertEqual(self.state("F4").row.reason, f"duplicate_of:{f1}")
        self.assertEqual(ledger.finding_for_item(self.conn, self.run_id, "F4").duplicate_of, f1)
        self.assertEqual(self.stage6_calls(), ["F1", "F5"])                   # the duplicate never reaches a model

    def test_quotes_edited_after_verification_go_back_to_stage5(self):
        rec = ledger.finding_for_item(self.conn, self.run_id, "F1")
        rec.finding.quotes[0] = rec.finding.quotes[0].model_copy(update={"text": rec.finding.quotes[0].text + " y más"})
        ledger.save_finding(self.conn, rec, stage=5, status="survived")
        summary = novelty.run_stage6(self.conn, self.run_id, caller=self.caller, now=NOW)
        self.assertEqual(summary.rerun, 1)
        self.assertEqual(self.state("F1", 5).status, "incomplete")
        self.assertEqual(self.state("F1").status, "absent")
        self.assertNotIn("F1", self.stage6_calls())

    def test_negative_findings_follow_the_published_basis(self):
        novelty.run_stage6(self.conn, self.run_id, caller=self.caller, now=NOW)
        coverage = [{"detector": "REF", "identificador": "BOE-A-2099-7001", "checked_at": "20991201"},
                    {"detector": "REF-DER", "identificador": "BOE-A-2099-7003", "checked_at": "20991201"}]
        neg = novelty.negative_findings(self.conn, self.run_id, coverage=coverage)
        self.assertEqual(neg["basis"], "stage6_survived")
        self.assertEqual([c["identificador"] for c in neg["zero_survivor_checks"]], ["BOE-A-2099-7003"])
        rows = ledger.review_rows(self.conn, self.run_id)
        rows[0].update(decision="rejected", reviewer="ABC", reason="la remisión es correcta")
        path = self.tmp / "review.csv"
        ledger.write_review_csv(path, rows)
        ledger.sign_review_csv(path, run_id=self.run_id, signed_by="ABC", key=KEY)
        ledger.import_review_csv(self.conn, self.run_id, path, key=KEY)
        neg = novelty.negative_findings(self.conn, self.run_id, coverage=coverage)
        self.assertEqual(neg["basis"], "stage7_confirmed")
        # Nothing confirmed, but 7001 is still not "clean": F1 was rejected on the merits, its duplicate F4 never was.
        self.assertEqual([c["identificador"] for c in neg["zero_survivor_checks"]], ["BOE-A-2099-7003"])
        self.assertEqual([(c["identificador"], c["reasons"]) for c in neg["flags_not_examined"]],
                         [("BOE-A-2099-7001", {"duplicate_of": 1})])
        self.assertEqual([(r["item_id"], r["reason"], r["reviewer"]) for r in neg["rejected"]],
                         [("F1", "la remisión es correcta", "ABC")])


class CoverageClaimsTest(unittest.TestCase):
    """§3.7.5: "checked, nothing found" only where every flag of this run was refuted on the merits."""

    RUN, OTHER = "mvp-20991201", "mvp-20991215"
    COVER = [{"detector": "REF", "identificador": "BOE-A-2099-7001", "checked_at": "20991201"},
             {"detector": "REF-DER", "identificador": "BOE-A-2099-7003", "checked_at": "20991201"},
             {"detector": "TEXT-DUP", "identificador": "BOE-A-2099-7004", "checked_at": "20991201"}]

    def setUp(self):
        self.conn = ledger.connect(":memory:")

    def flag(self, flag_id, detector, ident):
        self.conn.execute("INSERT OR REPLACE INTO flag VALUES (?, 'statute', ?, 'P2', ?)",
                          (flag_id, detector, json.dumps({"source": {"identificador": ident, "id_bloque": "a1"}})))

    def chain(self, item, outcomes, run=None):
        for stage, (outcome, reason) in enumerate(outcomes, start=2):
            ledger.record_event(self.conn, run_id=run or self.RUN, lane="statute", stage=stage, item_id=item,
                                outcome=outcome, reason=reason)

    def claims(self, run=None):
        return ledger.coverage_claims(self.conn, run or self.RUN, self.COVER)

    def test_non_merit_discards_are_not_clean(self):
        self.flag("a", "REF-DER", "BOE-A-2099-7001")
        self.chain("a", [("discarded", "tier_cap")])
        self.flag("b", "REF-NULL", "BOE-A-2099-7001")
        self.chain("b", [("survived", None), ("discarded", "package:no_text")])
        self.flag("c", "REF-DER", "BOE-A-2099-7003")
        self.chain("c", [("survived", None), ("survived", None), ("discarded", "T02")])     # refuted on the merits
        self.flag("d", "TEXT-DUP", "BOE-A-2099-7004")
        self.chain("d", [("survived", None), ("discarded", "no_valid_quote:no_match")])
        out = self.claims()
        self.assertEqual([c["identificador"] for c in out["clean"]], ["BOE-A-2099-7003"])
        self.assertEqual([(c["identificador"], c["reasons"]) for c in out["not_examined"]],
                         [("BOE-A-2099-7001", {"package:no_text": 1, "tier_cap": 1}),
                          ("BOE-A-2099-7004", {"no_valid_quote:no_match": 1})])

    def test_open_items_already_corrected_and_t08_are_not_refutations(self):
        self.flag("a", "REF-DER", "BOE-A-2099-7003")
        self.chain("a", [("survived", None), ("survived", None), ("discarded", "T08")])
        self.flag("b", "REF-DER", "BOE-A-2099-7001")
        self.chain("b", [("survived", None)] * 4 + [("discarded", "already_corrected")])
        self.flag("c", "TEXT-DUP", "BOE-A-2099-7004")
        self.chain("c", [("survived", None)])                                # pending at stage 3
        reasons = {c["identificador"]: c["reasons"] for c in self.claims()["not_examined"]}
        self.assertEqual(reasons, {"BOE-A-2099-7001": {"already_corrected": 1}, "BOE-A-2099-7003": {"T08": 1},
                                   "BOE-A-2099-7004": {"pending": 1}})
        self.assertEqual(self.claims()["clean"], [])

    def test_flags_are_attributed_per_run(self):
        # Another run's flags on the same norm (and the shared, flag_id-keyed ``flag`` table) do not count here.
        self.flag("x", "REF-DER", "BOE-A-2099-7003")
        self.chain("x", [("discarded", "tier_cap")], run=self.OTHER)
        self.assertEqual(len(self.claims()["clean"]), 3)
        self.assertEqual([c["identificador"] for c in self.claims(self.OTHER)["not_examined"]], ["BOE-A-2099-7003"])
        # An item of this run that cannot be attributed (no flag row, no record) withholds every clean claim.
        self.chain("ghost", [("discarded", "tier_cap")])
        out = self.claims()
        self.assertEqual((out["clean"], out["unattributed"]), ([], ["ghost"]))
        self.assertTrue(all(c["reasons"] == {"unattributed_flags": 1} for c in out["not_examined"]))

    def test_a_pair_with_a_finding_is_neither_clean_nor_unexamined(self):
        self.flag("a", "REF-DER", "BOE-A-2099-7001")
        self.chain("a", [("survived", None)] * 5)
        self.flag("b", "REF-NULL", "BOE-A-2099-7001")
        self.chain("b", [("discarded", "tier_cap")])
        out = ledger.coverage_claims(self.conn, self.RUN, self.COVER, published_stage=6)
        self.assertNotIn("BOE-A-2099-7001", [c["identificador"] for c in out["clean"] + out["not_examined"]])


if __name__ == "__main__":
    unittest.main()
