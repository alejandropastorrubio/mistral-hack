"""The funnel ledger (§3.1 stage_event, G1, G4): attempts, stale downstream rows, incomplete markers, strict
item-identity closure and the signed review CSV import. Default install only (no audit group needed)."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from despatch.audit.es import ledger
from despatch.audit.es.models import (Finding, FindingRecord, Quote, QuoteReceipt, Verification, quote_sha256,
                                      receipt_digest)

RUN = "mvp-20991201"
KEY = "k3y"


def chain(conn, item, outcomes, *, lane="statute", run=RUN):
    """Writes stage 2.. outcomes in order: ``("survived", None)`` / ``("discarded", "T01")``."""
    for stage, (outcome, reason) in enumerate(outcomes, start=2):
        ledger.record_event(conn, run_id=run, lane=lane, stage=stage, item_id=item, outcome=outcome, reason=reason)


def key_for(item: str) -> str:
    return hashlib.sha256(item.encode()).hexdigest()


def verified_record(conn, item, *, severity="S2", run=RUN, title="t", explanation="e") -> FindingRecord:
    quote = Quote(url=f"https://www.boe.es/x/{item}", deep_link=f"https://www.boe.es/act/{item}",
                  identificador="BOE-A-2099-1", id_bloque="a1", seq=0,
                  text="Los plazos se computarán conforme a lo previsto")
    receipt = QuoteReceipt(url=quote.url, quote_sha256=quote_sha256(quote.text), identificador="BOE-A-2099-1",
                           id_bloque="a1", seq=0, source_sha256="0" * 64, fetched_at="2099-12-02T08:00:00Z",
                           defective=True, deep_link_rule="fecha_publicacion", deep_link_ok=True)
    fid = ledger.allocate_finding_id(conn, "REF-DER", key_for(item))
    finding = Finding(finding_id=fid, lane="statute", detector="REF-DER", category="remite_a_derogada",
                      severity=severity, title_es=title, explanation_es=explanation, quotes=[quote], is_defect=True,
                      confidence="alta")
    v = Verification(verified_at="2099-12-02T09:00:00+01:00", verified_date="20991202", receipts=[receipt],
                     receipt_digest=receipt_digest(fid, [quote], [receipt]))
    record = FindingRecord(run_id=run, item_id=item, item_key=key_for(item), attempt=1, audit_date="20991201",
                           package_sha256="p", finding=finding, verification=v)
    ledger.save_finding(conn, record, stage=6, status="survived")
    return record


class AttemptTest(unittest.TestCase):
    def setUp(self):
        self.conn = ledger.connect(":memory:")

    def state(self, item, stage, lane="statute"):
        return ledger.item_states(self.conn, RUN)[(lane, item)].stages[stage]

    def test_rerun_supersedes_downstream_rows(self):
        chain(self.conn, "a", [("survived", None)] * 4)                      # stages 2–5 at attempt 1
        self.assertEqual(ledger.next_attempt(self.conn, RUN, "statute", 3, "a"), 2)
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=3, item_id="a", outcome="survived")
        self.assertEqual(self.state("a", 3).attempt, 2)
        self.assertEqual(self.state("a", 4).status, "stale")                 # attempt 1 < 2: no longer counts
        self.assertEqual(self.state("a", 5).status, "absent")
        self.assertEqual([(p.item_id, p.status) for p in ledger.pending(self.conn, RUN, 4)], [("a", "stale")])
        self.assertIn("open: a (statute) is stale at stage 4", ledger.check_invariants(self.conn, RUN))
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=4, item_id="a", outcome="survived")
        self.assertEqual(self.state("a", 4).attempt, 2)
        self.assertEqual(self.state("a", 5).status, "stale")                 # still the attempt-1 verification
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=5, item_id="a", outcome="survived")
        self.assertEqual(self.state("a", 6).status, "pending")
        self.assertEqual(ledger.check_invariants(self.conn, RUN, complete=False), [])

    def test_rerun_that_discards_retires_the_downstream_chain(self):
        chain(self.conn, "a", [("survived", None)] * 5)
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=4, item_id="a", outcome="discarded",
                            reason="T03")
        self.assertEqual(self.state("a", 5).status, "absent")
        self.assertEqual(self.state("a", 6).status, "absent")
        self.assertEqual(ledger.check_invariants(self.conn, RUN, full_review=False), [])

    def test_incomplete_is_pending_not_discarded(self):
        chain(self.conn, "a", [("survived", None)])
        ledger.record_incomplete(self.conn, run_id=RUN, lane="statute", stage=3, item_id="a", detail="infra:timeout")
        self.assertEqual(self.state("a", 3).status, "incomplete")
        f = ledger.funnel(self.conn, RUN)
        self.assertEqual(f["lanes"]["statute"]["3"].get("discarded", 0), 0)
        self.assertEqual(f["lanes"]["statute"]["3"]["incomplete"], 1)
        self.assertEqual([p.status for p in ledger.pending(self.conn, RUN, 3)], ["incomplete"])
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=3, item_id="a", outcome="discarded",
                            reason="no_defect")
        self.assertEqual(self.state("a", 3).attempt, 2)
        self.assertEqual(ledger.check_invariants(self.conn, RUN), [])

    def test_invalidate_reopens_from_a_stage(self):
        chain(self.conn, "a", [("survived", None)] * 5)
        ledger.invalidate(self.conn, run_id=RUN, lane="statute", item_id="a", from_stage=2, why="fecha_actualizacion")
        self.assertEqual(self.state("a", 2).status, "incomplete")
        self.assertTrue(all(self.state("a", s).status == "absent" for s in (3, 4, 5, 6)))
        self.assertEqual([p.item_id for p in ledger.pending(self.conn, RUN, 2)], ["a"])
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=2, item_id="a", outcome="survived")
        self.assertEqual(self.state("a", 2).attempt, 3)
        self.assertEqual(self.state("a", 3).status, "stale")                 # the old reader output is not reused

    def test_outcome_rules(self):
        chain(self.conn, "a", [("survived", None)] * 3)
        with self.assertRaises(ledger.LedgerError):
            ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=4, item_id="b", outcome="possibly_fixed")
        with self.assertRaises(ledger.LedgerError):
            ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=5, item_id="a", outcome="discarded")
        with self.assertRaises(ledger.LedgerError):
            ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=5, item_id="a", outcome="survived",
                                cost_usd=0.1)                                 # spend without a model
        with self.assertRaises(ledger.LedgerError):                          # stage 6 before stage 5
            ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=6, item_id="a", outcome="survived")
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=5, item_id="a", outcome="possibly_fixed")
        self.assertEqual(self.state("a", 6).status, "pending")               # possibly_fixed is a survived outcome
        with self.assertRaises(ledger.LedgerError):
            ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=7, item_id="a", outcome="confirmed",
                                reviewer="abc", attempt=1)                    # initials, upper case

    def test_orphans_lanes_and_flags_break_closure(self):
        chain(self.conn, "a", [("survived", None), ("discarded", "no_defect")])
        ledger.record_event(self.conn, run_id=RUN, lane="statute", stage=4, item_id="a", outcome="survived", attempt=1)
        chain(self.conn, "b", [("survived", None)], lane="statute")
        chain(self.conn, "b", [("survived", None)], lane="detector")
        problems = ledger.check_invariants(self.conn, RUN, complete=False, flag_ids=["a", "c"])
        self.assertTrue(any(p.startswith("orphan: a") for p in problems))
        self.assertIn("lane: b appears in lanes ['detector', 'statute']", problems)
        self.assertIn("stage 2: flag c has no triage outcome", problems)
        self.assertIn("stage 2: b is not a flag of this run", problems)

    def test_finding_ids_are_stable_and_never_collide(self):
        fid = ledger.allocate_finding_id(self.conn, "REF-DER", "f" * 64)
        self.assertRegex(fid, r"^ES-REF-\d{4}$")
        rec = verified_record(self.conn, "a")
        taken = rec.finding.finding_id
        self.assertEqual(ledger.allocate_finding_id(self.conn, "REF-DER", key_for("a")), taken)   # stable
        clash = rec.item_key[:12] + "0" * 52                               # same start number, different key
        self.assertNotEqual(clash, rec.item_key)
        expected = f"ES-REF-{(int(taken[-4:]) + 1) % 10000:04d}"
        self.assertEqual(ledger.allocate_finding_id(self.conn, "REF-DER", clash), expected)


class ReviewImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = ledger.connect(self.tmp / "a.sqlite3")
        for item, sev in (("a", "S1"), ("b", "S2")):
            chain(self.conn, item, [("survived", None)] * 5)
            verified_record(self.conn, item, severity=sev)
        chain(self.conn, "c", [("survived", None), ("survived", None), ("discarded", "T01")])

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def csv(self, decisions=None, *, edit=None, sign=True, key=KEY, run=RUN) -> Path:
        rows = ledger.review_rows(self.conn, RUN)
        for row in rows:
            row.update(decision="confirmed", reviewer="ABC", reviewed_at="2099-12-02T10:00:00Z")
            row.update((decisions or {}).get(row["item_id"], {}))
        if edit:
            rows = edit(rows)
        path = self.tmp / "review.csv"
        ledger.write_review_csv(path, rows)
        if sign:
            ledger.sign_review_csv(path, run_id=run, signed_by="ABC", key=key)
        return path

    def refused(self, path, message, **kwargs):
        with self.assertRaises(ledger.ReviewImportError) as ctx:
            ledger.import_review_csv(self.conn, RUN, path, key=KEY, **kwargs)
        self.assertIn(message, str(ctx.exception))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM stage_event WHERE stage = 7").fetchone()[0], 0)

    def refused_again(self, path, message):
        before = self.conn.execute("SELECT COUNT(*) FROM stage_event WHERE stage = 7").fetchone()[0]
        with self.assertRaises(ledger.ReviewImportError) as ctx:
            ledger.import_review_csv(self.conn, RUN, path, key=KEY)
        self.assertIn(message, str(ctx.exception))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM stage_event WHERE stage = 7").fetchone()[0], before)

    def test_review_rows_cover_exactly_the_stage6_survivors(self):
        rows = ledger.review_rows(self.conn, RUN)
        self.assertEqual([r["item_id"] for r in rows], ["a", "b"])
        self.assertEqual(rows[0]["attempt"], "1")
        digest = ledger.finding_for_item(self.conn, RUN, "a").verification.receipt_digest
        self.assertEqual(rows[0]["receipt_digest"], digest)

    def test_import_writes_stage7_and_closes_the_funnel(self):
        path = self.csv({"b": {"decision": "rejected", "reason": "T02"}})
        result = ledger.import_review_csv(self.conn, RUN, path, key=KEY)
        self.assertEqual((result.reviewed, result.confirmed, result.rejected), (2, 1, 1))
        self.assertEqual(ledger.check_invariants(self.conn, RUN, full_review=True), [])
        self.assertEqual(ledger.funnel(self.conn, RUN)["review"], {"reviewed": 2, "confirmed": 1, "rejected": 1,
                                                                    "precision": 0.5})
        gate = ledger.precision_gate(self.conn, RUN)
        self.assertFalse(gate["passed"])
        row = self.conn.execute("SELECT stage, status FROM finding "
                                "WHERE json_extract(finding_json, '$.item_id') = 'a'").fetchone()
        self.assertEqual(tuple(row), (7, "confirmed"))
        self.refused_again(self.csv(), "already reviewed")

    def test_s1_must_be_individually_confirmed(self):
        ledger.import_review_csv(self.conn, RUN, self.csv({"a": {"decision": "rejected", "reason": "falso positivo"}}),
                                 key=KEY)
        gate = ledger.precision_gate(self.conn, RUN, threshold=0.5)
        self.assertEqual(len(gate["s1_not_confirmed"]), 1)
        self.assertFalse(gate["passed"])

    def test_signature_and_identity_failures_write_nothing(self):
        self.refused(self.csv(sign=False), "unsigned")
        path = self.csv()
        path.write_bytes(path.read_bytes().replace(b"ABC", b"ABD", 1))
        self.refused(path, "altered")
        self.refused(self.csv(key="other"), "altered or signed with another key")
        self.refused(self.csv(run="mvp-other"), "signed for run")
        self.refused(self.csv(edit=lambda rows: rows[:1]), "full review required")
        self.refused(self.csv(edit=lambda rows: rows + rows[:1]), "reviewed twice")
        self.refused(self.csv({"a": {"receipt_digest": "0" * 64}}), "receipt digest differs")
        self.refused(self.csv({"a": {"attempt": "2"}}), "current one is 1")
        self.refused(self.csv({"a": {"severity": "S3"}}), "severity changed")
        self.refused(self.csv({"a": {"reviewer": "a.b."}}), "initials")
        self.refused(self.csv({"a": {"decision": "rejected"}}), "needs a reason")
        self.refused(self.csv({"a": {"decision": "maybe"}}), "confirmed or rejected")
        self.refused(self.csv(edit=lambda rows: rows + [{**rows[0], "item_id": "c"}]), "not a current stage 6 survivor")

    def test_quotes_changed_after_export_are_refused(self):
        path = self.csv()
        rec = ledger.finding_for_item(self.conn, RUN, "a")
        q = rec.finding.quotes[0].model_copy(update={"text": "Los plazos se computarán conforme a lo previsto en"})
        receipt = rec.verification.receipts[0].model_copy(update={"quote_sha256": quote_sha256(q.text)})
        rec.finding.quotes[0] = q
        rec.verification.receipts[0] = receipt
        rec.verification.receipt_digest = receipt_digest(rec.finding.finding_id, rec.finding.quotes, [receipt])
        ledger.save_finding(self.conn, rec, stage=6, status="survived")
        self.refused(path, "receipt digest differs")

    def test_title_severity_or_explanation_edited_after_export_are_refused(self):
        for change in ({"title_es": "Remisión a una norma derogada (editado)"},
                       {"explanation_es": "Otra explicación que nadie revisó."}):
            path = self.csv()
            rec = ledger.finding_for_item(self.conn, RUN, "a")
            rec.finding = rec.finding.model_copy(update=change)
            ledger.save_finding(self.conn, rec, stage=6, status="survived")   # same quotes and receipts
            with self.subTest(change=change):
                self.refused(path, "finding digest differs")
        rows = ledger.review_rows(self.conn, RUN)                           # a fresh export binds the new text
        self.assertEqual(rows[0]["finding_digest"], ledger.finding_digest(ledger.finding_for_item(self.conn, RUN, "a")))

    def test_stage7_record_is_the_signed_one_and_immutable(self):
        ledger.import_review_csv(self.conn, RUN, self.csv(), key=KEY)
        stored = ledger.reviewed_record(self.conn, RUN, "statute", "a", 1)
        self.assertEqual((stored.stage, stored.status, stored.origin), (7, "confirmed", "saved"))
        self.assertEqual(stored.review["finding_digest"], ledger.finding_digest(stored.record))
        self.assertEqual((stored.review["signed_by"], stored.review["reviewer"]), ("ABC", "ABC"))
        self.assertEqual(ledger.review_binding_problems(self.conn, RUN, "statute", "a", 1, "confirmed"), [])
        for sql in ("UPDATE finding_record SET finding_json = '{}' WHERE stage = 7",
                    "DELETE FROM finding_record WHERE stage = 7"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                self.conn.execute(sql)
        self.conn.rollback()
        with self.assertRaises(ledger.LedgerError):                          # one reviewed record per attempt
            ledger.save_finding(self.conn, stored.record, stage=7, status="rejected", review=stored.review)
        with self.assertRaises(ledger.LedgerError):                          # stage 7 only through the import
            ledger.save_finding(self.conn, stored.record, stage=7, status="confirmed")
        # A later save at an earlier stage never changes what was reviewed.
        later = stored.record.model_copy(update={"finding": stored.record.finding.model_copy(update={"title_es": "x"})})
        ledger.save_finding(self.conn, later, stage=6, status="survived")
        self.assertEqual(ledger.reviewed_record(self.conn, RUN, "statute", "a", 1).record.finding.title_es, "t")

    def test_sample_mode_allows_partial_review(self):
        path = self.csv(edit=lambda rows: rows[:1])
        result = ledger.import_review_csv(self.conn, RUN, path, key=KEY, full_review=False)
        self.assertEqual(result.reviewed, 1)
        self.assertEqual(ledger.check_invariants(self.conn, RUN, full_review=False), [])
        self.assertTrue(ledger.check_invariants(self.conn, RUN, full_review=True))

    def test_manifest_is_plain_json_next_to_the_csv(self):
        path = self.csv()
        manifest = json.loads(ledger.manifest_path_for(path).read_text(encoding="utf-8"))
        self.assertEqual(set(manifest), {"run_id", "csv_sha256", "signed_by", "signed_at", "algorithm", "signature"})


class RunScopedRecordsTest(unittest.TestCase):
    """The finding_id is stable across runs (§3.4); each run keeps, reviews and gates its own records."""

    RUN_A, RUN_B = "mvp-20991201", "mvp-20991215"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = ledger.connect(self.tmp / "a.sqlite3")

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def review(self, run, decision, reason=""):
        rows = ledger.review_rows(self.conn, run)
        for row in rows:
            row.update(decision=decision, reviewer="ABC", reason=reason, reviewed_at="2099-12-16T10:00:00Z")
        path = self.tmp / f"{run}.csv"
        ledger.write_review_csv(path, rows)
        ledger.sign_review_csv(path, run_id=run, signed_by="ABC", key=KEY)
        return ledger.import_review_csv(self.conn, run, path, key=KEY), rows

    def test_two_runs_with_one_stable_id_keep_independent_reviewed_records(self):
        chain(self.conn, "a", [("survived", None)] * 5, run=self.RUN_A)
        rec_a = verified_record(self.conn, "a", run=self.RUN_A, severity="S1", title="Remisión rota (enero)")
        rows_a = ledger.review_rows(self.conn, self.RUN_A)                  # exported for run A ...
        chain(self.conn, "a", [("survived", None)] * 5, run=self.RUN_B)
        rec_b = verified_record(self.conn, "a", run=self.RUN_B, severity="S2", title="Remisión rota (diciembre)",
                                explanation="Texto distinto en la segunda ejecución.")
        self.assertEqual(rec_a.finding.finding_id, rec_b.finding.finding_id)  # same stable ID
        # ... and run B's save (which overwrote the §3.1 ``finding`` row) does not change run A's record.
        self.assertEqual(ledger.review_rows(self.conn, self.RUN_A), rows_a)
        self.assertEqual(ledger.finding_for_item(self.conn, self.RUN_A, "a").finding.title_es, "Remisión rota (enero)")
        self.assertEqual(ledger.load_finding(self.conn, rec_a.finding.finding_id).run_id, self.RUN_B)
        in_run_a = ledger.load_finding(self.conn, rec_a.finding.finding_id, run_id=self.RUN_A)
        self.assertEqual(in_run_a.finding.severity, "S1")

        result_a, _ = self.review(self.RUN_A, "confirmed")
        result_b, rows_b = self.review(self.RUN_B, "rejected", "no es un defecto")
        self.assertEqual((result_a.confirmed, result_b.rejected), (1, 1))
        self.assertNotEqual(rows_a[0]["finding_digest"], rows_b[0]["finding_digest"])
        a = ledger.reviewed_record(self.conn, self.RUN_A, "statute", "a", 1)
        b = ledger.reviewed_record(self.conn, self.RUN_B, "statute", "a", 1)
        self.assertEqual((a.status, a.record.finding.title_es, a.record.finding.severity),
                         ("confirmed", "Remisión rota (enero)", "S1"))
        self.assertEqual((b.status, b.record.finding.title_es, b.record.finding.severity),
                         ("rejected", "Remisión rota (diciembre)", "S2"))
        gate_a, gate_b = ledger.precision_gate(self.conn, self.RUN_A), ledger.precision_gate(self.conn, self.RUN_B)
        self.assertEqual((gate_a["precision"], gate_a["s1_not_confirmed"], gate_a["unbound"], gate_a["passed"]),
                         (1.0, [], [], True))
        self.assertEqual((gate_b["precision"], gate_b["s1_not_confirmed"], gate_b["passed"]), (0.0, [], False))
        for run in (self.RUN_A, self.RUN_B):
            self.assertEqual(ledger.check_invariants(self.conn, run, full_review=True), [])

    def test_legacy_finding_rows_are_backfilled_but_never_count_as_signed(self):
        legacy = self.tmp / "legacy.sqlite3"
        raw = sqlite3.connect(legacy)
        raw.executescript("CREATE TABLE finding (finding_id TEXT PRIMARY KEY, lane TEXT, stage INT, status TEXT, "
                          "finding_json TEXT);")
        raw.close()
        conn = ledger.connect(legacy)
        self.addCleanup(conn.close)
        chain(conn, "a", [("survived", None)] * 5)
        rec = verified_record(conn, "a")
        # Simulate a database written before finding_record: only the §3.1 row, here already at stage 7.
        conn.execute("DROP TRIGGER finding_record_no_delete")
        conn.execute("DELETE FROM finding_record")
        conn.execute("UPDATE finding SET stage = 7, status = 'confirmed'")
        ledger.record_event(conn, run_id=RUN, lane="statute", stage=7, item_id="a", outcome="confirmed",
                            reviewer="ABC", attempt=1)
        conn.close()
        conn = ledger.connect(legacy)                                        # backfills on connect
        self.addCleanup(conn.close)
        self.assertEqual(ledger.finding_for_item(conn, RUN, "a"), rec)
        stored = ledger.stored_records(conn, RUN, "a")
        self.assertEqual([(s.stage, s.status, s.origin) for s in stored], [(7, "confirmed", "legacy")])
        self.assertEqual(ledger.migrate_legacy_findings(conn), 0)            # idempotent
        gate = ledger.precision_gate(conn, RUN)
        self.assertFalse(gate["passed"])
        self.assertIn("finding differs from the one the reviewer signed", gate["unbound"][0])


if __name__ == "__main__":
    unittest.main()
