"""Re-verification of signed findings after the 24 h window (``reverify.py``, blocker B1), offline.

The base database is a full fixture run (Stage 5 on 20261209 09:00 UTC, review signed then). Each test works on
its own copy and re-checks the evidence through ``Live``: the recorded fixture payloads, re-served with a new
``fetched_at``, plus per-test changes (a changed block, anchor, analysis or BOE issue, an outage). No network, no
model: ``reverify_run`` takes no caller at all.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from despatch.audit.es import __main__ as cli
from despatch.audit.es import export, ledger, packages, reverify, verify
from despatch.audit.es import pipeline as P
from despatch.audit.es.live_source import LiveDoc, LiveSourceError

from .test_verify import EMPTY_SUMARIO, QUOTED, fixture_copy

SIGNED = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)      # Stage 5 and the simulated review
LATER = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)     # > 24 h after: the signed receipts are stale


def iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


class Live:
    """The fixture payloads re-served at ``fetched_at``, with optional per-test changes and outages."""

    def __init__(self, root: Path, fetched_at: datetime, *, blocks=None, act=None, analisis=None, sumarios=None,
                 metadatos=None, fail=()):
        self.root = root
        self.fetched_at = iso(fetched_at)
        self.base = verify.FixtureLiveSource(root, fetched_at=self.fetched_at)
        self.blocks, self.act, self.analisis_over = blocks or {}, act or {}, analisis or {}
        self.sumarios, self.metadatos_over, self.fail = sumarios or {}, metadatos or {}, set(fail)
        self.calls: list[str] = []

    def _doc(self, url: str, body: bytes) -> LiveDoc:
        return LiveDoc(url, 200, body, self.fetched_at)

    def _call(self, kind: str) -> None:
        self.calls.append(kind)
        if kind in self.fail:
            raise LiveSourceError(f"simulated outage: {kind}")

    def block_xml(self, ident, bloque):
        self._call("block")
        if (ident, bloque) in self.blocks:
            return self._doc(packages.api_block_url(ident, bloque), self.blocks[(ident, bloque)])
        return self.base.block_xml(ident, bloque)

    def indice(self, ident):
        self._call("indice")
        return self.base.indice(ident)

    def analisis(self, ident):
        self._call("analisis")
        if ident in self.analisis_over:
            return self._doc(packages.analisis_url(ident), json.dumps(self.analisis_over[ident]).encode("utf-8"))
        return self.base.analisis(ident)

    def metadatos(self, ident):
        self._call("metadatos")
        if ident in self.metadatos_over:
            return self._doc(packages.metadatos_url(ident), json.dumps(self.metadatos_over[ident]).encode("utf-8"))
        return self.base.metadatos(ident)

    def act_page(self, ident, p):
        self._call("act")
        if (ident, p) in self.act:
            return self._doc(verify.ENDPOINTS["act"][0].format(identificador=ident, p=p), self.act[(ident, p)])
        return self.base.act_page(ident, p)

    def external_page(self, url):
        self._call("external")
        return self.base.external_page(url)

    def sumario(self, day):
        self._call("sumario")
        if day in self.sumarios:
            return self._doc(f"sumario:{day}", json.dumps(self.sumarios[day]).encode("utf-8"))
        if (self.root / "sumario" / f"{day}.json").exists():
            return self.base.sumario(day)
        return self._doc(f"sumario:{day}", json.dumps(EMPTY_SUMARIO).encode("utf-8"))


def sumario_with(*items: dict) -> dict:
    return {"data": {"sumario": {"diario": [{"seccion": [{"codigo": "1", "departamento": [
        {"epigrafe": [{"item": list(items)}]}]}]}]}}}


class ReverifyCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="audit-es-reverify-"))
        cls.fixtures = fixture_copy(cls.tmp / "fixtures", future_version=True)
        cls.cfg = P.fixture_config(root=cls.tmp / "base", fixtures_dir=cls.fixtures)
        P.run(cls.cfg)                                  # Stage 5, Stage 6 and the signed review at SIGNED
        cls.live_dir = cls.fixtures / "live"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="audit-es-reverify-case-", dir=self.tmp))
        self.db = self.work / "audit.sqlite3"
        src = sqlite3.connect(self.cfg.db_path)
        dst = sqlite3.connect(self.db)
        src.backup(dst)
        src.close()
        dst.close()
        self.conn = ledger.connect(self.db)
        self.addCleanup(self.conn.close)
        self.run_id = self.cfg.run_id

    # helpers
    def live(self, at: datetime = LATER, **kw) -> Live:
        return Live(self.live_dir, at, **kw)

    def signed(self) -> dict[str, ledger.StoredRecord]:
        """finding detector family -> the signed stage 7 record of the run."""
        out = {}
        for (lane, item), state in ledger.item_states(self.conn, self.run_id).items():
            st7 = state.stages.get(7)
            if st7 and st7.status == "confirmed":
                stored = ledger.reviewed_record(self.conn, self.run_id, lane, item, st7.attempt)
                out[stored.record.finding.detector.split("-")[0]] = stored
        return out

    def records_snapshot(self) -> list[tuple]:
        return [tuple(r) for r in self.conn.execute("SELECT * FROM finding_record ORDER BY record_id")]

    def events_snapshot(self) -> list[tuple]:
        return [tuple(r) for r in self.conn.execute("SELECT * FROM stage_event ORDER BY rowid")]

    def publish(self, now: datetime):
        return export.load_published(self.conn, self.run_id, now, min_precision=0.95)

    def by_family(self, report) -> dict[str, reverify.ItemResult]:
        signed = {s.item_id: fam for fam, s in self.signed().items()}
        return {signed[r.item_id]: r for r in report.results}


class UnchangedEvidenceTest(ReverifyCase):
    def test_stale_signed_evidence_is_refused_until_reverified(self):
        self.assertEqual(set(self.signed()), {"REF", "GUIA"})
        published, problems = self.publish(SIGNED + timedelta(hours=1))
        self.assertEqual(problems, [])
        published, problems = self.publish(LATER)
        self.assertTrue(any("not within 24 h" in p for p in problems), problems)

    def test_unchanged_evidence_is_attested_and_publishable_with_the_signed_content(self):
        records, events = self.records_snapshot(), self.events_snapshot()
        signed = self.signed()
        live = self.live()
        report = reverify.reverify_run(self.conn, self.run_id, live=live, now=LATER)
        self.assertEqual((report.fresh, report.failed), (2, 0), report.to_dict())
        # The signed history is untouched: same rows, same bytes, same signer; no stage event, no model call.
        self.assertEqual(self.records_snapshot(), records)
        self.assertEqual(self.events_snapshot(), events)
        self.assertEqual({k: v.review["signed_by"] for k, v in self.signed().items()},
                         {k: v.review["signed_by"] for k, v in signed.items()})
        self.assertIn("act", live.calls)
        self.assertIn("external", live.calls)
        self.assertIn("sumario", live.calls)
        published, problems = self.publish(LATER)
        self.assertEqual(problems, [])
        self.assertEqual({p.record.finding.finding_id for p in published},
                         {s.record.finding.finding_id for s in signed.values()})
        for p in published:
            original = signed[p.record.finding.detector.split("-")[0]].record
            self.assertEqual(p.record, original)                        # content: exactly what was signed
            self.assertTrue(p.reverified)
            self.assertEqual(p.verification.receipt_digest, original.verification.receipt_digest)
            self.assertEqual(p.verification.verified_at, "2026-12-11T13:00:00+01:00")
            self.assertEqual({r.fetched_at for r in p.verification.receipts}, {iso(LATER)})
            self.assertEqual([r.model_copy(update={"fetched_at": ""}) for r in p.verification.receipts],
                             [r.model_copy(update={"fetched_at": ""}) for r in original.verification.receipts])
            entry = export.public_entry(p, export.load_copy(), self.run_id, True)
            self.assertTrue(entry["reverified"])
            self.assertEqual(entry["verified_at"], "2026-12-11T13:00:00+01:00")

    def test_attestations_are_append_only_and_scoped(self):
        reverify.reverify_run(self.conn, self.run_id, live=self.live(), now=LATER)
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE reverification SET status = 'fresh'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM reverification")
        stored = self.signed()["REF"]
        self.assertIsNotNone(reverify.latest_attestation(self.conn, self.run_id, stored.lane, stored.item_id,
                                                         stored.attempt))
        for other in (("fixture-other", stored.lane, stored.item_id, stored.attempt),
                      (self.run_id, stored.lane, stored.item_id, stored.attempt + 1),
                      (self.run_id, "detector", stored.item_id, stored.attempt)):
            self.assertIsNone(reverify.latest_attestation(self.conn, *other), other)

    def test_an_attestation_ages_out_like_a_receipt(self):
        reverify.reverify_run(self.conn, self.run_id, live=self.live(), now=LATER)
        _, problems = self.publish(LATER + timedelta(hours=25))
        self.assertTrue(any("re-verified at" in p and "not within 24 h" in p for p in problems), problems)

    def test_a_forged_or_misbound_attestation_is_refused(self):
        reverify.reverify_run(self.conn, self.run_id, live=self.live(), now=LATER)
        stored = self.signed()["REF"]
        att = reverify.latest_attestation(self.conn, self.run_id, stored.lane, stored.item_id, stored.attempt)
        for change in ({"finding_digest": "0" * 64}, {"signed_record_id": stored.record_id + 1000},
                       {"receipts": []}, {"corrigenda_through": None}):
            with self.subTest(change=sorted(change)):
                body = {**att["body"], **change}
                raw = reverify._canonical(body)
                self.conn.execute(
                    "INSERT INTO reverification (run_id, lane, item_id, attempt, signed_record_id, finding_id, "
                    "finding_digest, receipt_digest, status, reason, attested_at, attestation_json, "
                    "attestation_sha256) VALUES (?,?,?,?,?,?,?,?,'fresh',NULL,?,?,?)",
                    (self.run_id, stored.lane, stored.item_id, stored.attempt, body["signed_record_id"],
                     body["finding_id"], body["finding_digest"], body["receipt_digest"], body["attested_at"], raw,
                     reverify._sha(raw)))
                eff = reverify.effective_verification(self.conn, stored, LATER)
                self.assertTrue(eff.problems)
                self.assertEqual(eff.verification, stored.record.verification)   # never the forged timestamps
        self.conn.execute(
            "INSERT INTO reverification (run_id, lane, item_id, attempt, signed_record_id, finding_id, finding_digest, "
            "receipt_digest, status, reason, attested_at, attestation_json, attestation_sha256) "
            "VALUES (?,?,?,?,?,?,?,?,'fresh',NULL,?,?,?)",
            (self.run_id, stored.lane, stored.item_id, stored.attempt, stored.record_id, att["body"]["finding_id"],
             att["body"]["finding_digest"], att["body"]["receipt_digest"], att["body"]["attested_at"],
             reverify._canonical(att["body"]), "f" * 64))                # altered: the hash does not match
        self.assertTrue(reverify.effective_verification(self.conn, stored, LATER).problems)


class ChangedEvidenceTest(ReverifyCase):
    def assertFailed(self, report, family: str, reason_prefix: str) -> None:
        result = self.by_family(report)[family]
        self.assertEqual(result.status, "failed", result)
        self.assertTrue((result.reason or "").startswith(reason_prefix), result.reason)
        _, problems = self.publish(LATER)
        fid = self.signed()[family].record.finding.finding_id
        self.assertTrue(any(fid in p and "re-verification failed" in p for p in problems), problems)

    def test_changed_block_bytes_fail_closed(self):
        xml = (self.live_dir / "block" / QUOTED[0] / f"{QUOTED[1]}.xml").read_bytes()
        live = self.live(blocks={QUOTED: xml.replace(b"necesarias", b"urgentes")})
        report = reverify.reverify_run(self.conn, self.run_id, live=live, now=LATER)
        self.assertFailed(report, "REF", "block_changed")
        self.assertEqual(self.by_family(report)["GUIA"].status, "fresh")

    def test_changed_anchor_fails_closed(self):
        receipt = self.signed()["REF"].record.verification.receipts[0]
        p = receipt.deep_link.split("&p=")[1][:8]
        page = (self.live_dir / "act" / QUOTED[0] / f"{p}.html").read_bytes()
        live = self.live(act={(QUOTED[0], p): page.replace(b"necesarias", b"urgentes")})
        report = reverify.reverify_run(self.conn, self.run_id, live=live, now=LATER)
        self.assertFailed(report, "REF", "anchor_")

    def test_version_superseded_since_signing_fails_closed(self):
        """The 20261215 version was not in force when Stage 5 ran (so nothing was disclosed); it is now."""
        when = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        report = reverify.reverify_run(self.conn, self.run_id, live=self.live(when), now=when)
        result = self.by_family(report)["REF"]
        self.assertEqual((result.status, result.reason),
                         ("failed", f"superseded_since_signing:{QUOTED[0]}#{QUOTED[1]}"))
        self.assertEqual(self.by_family(report)["GUIA"].status, "fresh")

    def test_a_new_correction_in_the_flat_analysis_shape_fails_closed(self):
        payload = json.loads((self.live_dir / "analisis" / f"{QUOTED[0]}.json").read_text("utf-8"))
        refs = payload["data"]["referencias"]
        refs = refs[0] if isinstance(refs, list) else refs
        posteriores = refs["posteriores"] if isinstance(refs["posteriores"], list) else [refs["posteriores"]]
        posteriores.append({"id_norma": "BOE-A-2026-30020", "relacion": {"codigo": "201", "texto": "CORRECCIÓN"},
                            "texto": "de errores en el art. 21 bis"})                       # flat entry
        refs["posteriores"] = posteriores
        report = reverify.reverify_run(self.conn, self.run_id, live=self.live(analisis={QUOTED[0]: payload}), now=LATER)
        self.assertFailed(report, "REF", f"newly_corrected:{QUOTED[0]}:BOE-A-2026-30020:201")

    def test_a_new_corrigendum_in_the_boe_since_signing_fails_closed(self):
        item = {"identificador": "BOE-A-2026-30030", "titulo": "Orden de ayudas (sin mención de la ley)."}
        analysis = {"data": {"referencias": {"anteriores": {"anterior": [
            {"id_norma": QUOTED[0], "relacion": {"codigo": "270", "texto": "SE MODIFICA"}, "texto": "la DA 3"}]}}}}
        live = self.live(sumarios={"20261210": sumario_with(item)}, analisis={"BOE-A-2026-30030": analysis})
        report = reverify.reverify_run(self.conn, self.run_id, live=live, now=LATER)
        self.assertFailed(report, "REF", f"new_corrigendum:{QUOTED[0]}:BOE-A-2026-30030:modification")

    def test_a_stale_response_is_never_attested(self):
        report = reverify.reverify_run(self.conn, self.run_id, live=self.live(SIGNED), now=LATER)
        self.assertEqual(report.fresh, 0)
        self.assertTrue(all(r.reason.startswith("stale_fetch") for r in report.results), report.to_dict())

    def test_an_outage_fails_closed_and_keeps_the_other_items(self):
        report = reverify.reverify_run(self.conn, self.run_id, live=self.live(fail={"act"}), now=LATER)
        self.assertFailed(report, "REF", "infra:LiveSourceError")
        self.assertEqual(self.by_family(report)["GUIA"].status, "fresh")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reverification").fetchone()[0], 2)

    def test_a_corrigenda_outage_fails_every_item(self):
        report = reverify.reverify_run(self.conn, self.run_id, live=self.live(fail={"sumario"}), now=LATER)
        self.assertEqual({r.status for r in report.results}, {"failed"})
        self.assertTrue(all(r.reason.startswith("infra:corrigenda") for r in report.results))

    def test_an_unexpected_error_mid_batch_writes_nothing(self):
        real = reverify._check_item
        seen = []

        def flaky(item, *args, **kw):
            seen.append(item.item_id)
            if len(seen) == 2:
                raise RuntimeError("bug")
            return real(item, *args, **kw)

        with mock.patch.object(reverify, "_check_item", flaky), self.assertRaises(RuntimeError):
            reverify.reverify_run(self.conn, self.run_id, live=self.live(), now=LATER)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reverification").fetchone()[0], 0)

    def test_a_later_failure_overrides_an_earlier_fresh_attestation(self):
        reverify.reverify_run(self.conn, self.run_id, live=self.live(), now=LATER)
        self.assertEqual(self.publish(LATER)[1], [])
        report = reverify.reverify_run(self.conn, self.run_id, live=self.live(fail={"external"}), now=LATER)
        self.assertFailed(report, "GUIA", "infra:")                  # the earlier fresh one no longer counts


class RegistryEvidenceTest(unittest.TestCase):
    """Registry records (GRAPH findings) are re-read live and must be canonically identical, claims included."""

    RECORD = {"identificador": "BOE-A-2099-1", "estatus_derogacion": "S", "fecha_actualizacion": "20261201T000000Z"}

    def cache(self, record: dict):
        class Stub:
            def metadatos(self, ident):
                return LiveDoc(packages.metadatos_url(ident), 200, json.dumps({"data": [record]}).encode(),
                               iso(LATER))
        return verify._RunCache(Stub())

    def meta(self) -> dict:
        url = packages.metadatos_url("BOE-A-2099-1")
        return {"kind": packages.REGISTRY_KIND, "registry": {
            "endpoint": "metadatos", "identificador": "BOE-A-2099-1", "record_url": url,
            "claims": [{"op": "field", "path": "estatus_derogacion", "value": "S"}]}}

    def test_identical_record_and_holding_claims_pass(self):
        url = packages.metadatos_url("BOE-A-2099-1")
        sha = packages.record_sha256(self.RECORD)
        *_rest, live_sha = reverify._live_record(url, self.meta(), sha, self.cache(self.RECORD), LATER)
        self.assertEqual(live_sha, sha)

    def test_a_changed_record_or_a_failed_claim_fails(self):
        url = packages.metadatos_url("BOE-A-2099-1")
        changed = {**self.RECORD, "fecha_actualizacion": "20261210T000000Z"}
        with self.assertRaisesRegex(reverify._Changed, "registry_changed"):
            reverify._live_record(url, self.meta(), packages.record_sha256(self.RECORD), self.cache(changed), LATER)
        flipped = {**self.RECORD, "estatus_derogacion": "N"}
        with self.assertRaisesRegex(reverify._Changed, "registry_claim_failed"):
            reverify._live_record(url, self.meta(), packages.record_sha256(flipped), self.cache(flipped), LATER)


class CommandTest(ReverifyCase):
    def live_cfg(self) -> P.RunConfig:
        self.conn.close()
        return P.live_config(as_of="20261208", run_id="mvp-20261208", db_path=self.db, site_dir=self.work / "site")

    def as_fixture_run(self):
        """Live run IDs cannot start with ``fixture``; the signed fixture run stands in for the live one."""
        real = reverify.reverify_run
        return mock.patch.object(reverify, "reverify_run", lambda conn, _run_id, **kw: real(conn, self.run_id, **kw))

    def test_the_command_is_live_only(self):
        with self.assertRaisesRegex(P.PipelineError, "fixture review is simulated"):
            cli.reverify_command(self.cfg, live=self.live())

    def test_the_command_attests_and_checks_the_request_log(self):
        cfg = self.live_cfg()
        with self.as_fixture_run():
            report = cli.reverify_command(cfg, live=self.live(), now=LATER)
        self.assertEqual((report["fresh"], report["failed"]), (2, 0))

    def test_a_request_log_breach_refuses(self):
        cfg = self.live_cfg()
        log = P.request_log_path(cfg)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps({"run_id": cfg.run_id, "url": "https://www.congreso.es/x", "status": 200}) + "\n",
                       encoding="utf-8")
        with self.as_fixture_run(), self.assertRaisesRegex(P.PipelineError, "G7"):
            cli.reverify_command(cfg, live=self.live(), now=LATER)

    def test_nothing_signed_is_refused(self):
        with self.assertRaisesRegex(P.PipelineError, "no finding confirmed"):
            cli.reverify_command(self.live_cfg(), live=self.live(), now=LATER)


if __name__ == "__main__":
    unittest.main()
