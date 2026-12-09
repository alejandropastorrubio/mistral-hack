"""Executable wire-contract tests replacing prose schemas in docs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from despatch.analysis.models import Claim as AnalysisClaim
from despatch.contracts import (
    CheckEvent,
    ClaimEvent,
    GraphPatchEvent,
    TranslationEvent,
    TurnEvent,
    validate_event,
)
from despatch.graph.models import Claim as GraphClaim
from despatch.graph.reducer import apply_patch, as_sorted, empty
from despatch.hub.store import Hub
from despatch.factcheck.prechecked import fingerprint
from despatch.translate.schema import compute_source_hash
from despatch.translate.service import TranslatorService

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class ContractFixtureTests(unittest.TestCase):
    def test_turns_fixture_conforms_to_contract(self):
        rows = _load_jsonl(FIXTURES / "turns_pmqs_2026-11-18.jsonl")
        self.assertGreater(len(rows), 0)
        for row in rows:
            parsed = validate_event(row)
            self.assertIsInstance(parsed, TurnEvent)

    def test_claims_fixture_conforms_to_contract_and_consumers(self):
        rows = _load_jsonl(FIXTURES / "claims_example.jsonl")
        self.assertGreater(len(rows), 0)
        for row in rows:
            self.assertIsInstance(validate_event(row), ClaimEvent)
            AnalysisClaim.model_validate(row)
            GraphClaim.model_validate(row)

    def test_checks_fixture_conforms_to_contract(self):
        rows = _load_jsonl(FIXTURES / "checks_example.jsonl")
        self.assertGreater(len(rows), 0)
        for row in rows:
            self.assertIsInstance(validate_event(row), CheckEvent)

    def test_graph_live_patches_conform_and_reproduce_snapshot(self):
        patches = _load_jsonl(FIXTURES / "graph_live_example.jsonl")
        expected = json.loads((FIXTURES / "graph_live_snapshot.json").read_text(encoding="utf-8"))
        state = empty()
        for event in patches:
            self.assertIsInstance(validate_event(event), GraphPatchEvent)
            apply_patch(state, event)
        expected_graph = {"nodes": expected["nodes"], "edges": expected["edges"]}
        self.assertEqual(as_sorted(state), expected_graph)
        # Idempotence: re-applying the last patch leaves state unchanged
        apply_patch(state, patches[-1])
        self.assertEqual(as_sorted(state), expected_graph)


class TranslationContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_translator_success_and_failure_conform_to_contract(self):
        translator = TranslatorService(sessions_fn=dict)
        event = {
            "type": "claim", "session": "s", "id": "c_1", "source_lang": "zh", "revision": 2,
            "argument": "公开预算",
        }

        def respond(_model, schema, *_args):
            return schema.model_validate({"argument": "Publish the budget", "topic": "", "quote_en": ""})

        with patch.object(translator, "_call_model", AsyncMock(side_effect=respond)):
            success = await translator.translate_event(event, "en", publish=False)
        parsed = validate_event(success)
        self.assertIsInstance(parsed, TranslationEvent)
        self.assertEqual(parsed.fields["argument"], "Publish the budget")
        self.assertEqual(parsed.revision, event["revision"])
        self.assertIsNone(parsed.status)
        with self.assertRaises(ValidationError):
            validate_event({key: value for key, value in success.items() if key != "fields"})

        with patch.object(translator, "_call_model", AsyncMock(side_effect=ValueError)):
            failure = await translator.translate_event(event, "en", publish=False)
        parsed = validate_event(failure)
        self.assertIsInstance(parsed, TranslationEvent)
        self.assertEqual(parsed.status, "failed")
        self.assertEqual(parsed.fields, {})
        self.assertEqual(parsed.source_hash, success["source_hash"])


class CheckClaimFingerprintTests(unittest.TestCase):
    CHECK = {"type": "check", "claim_id": "c_1", "session": "2026-11-18-pmqs", "status": "context",
             "summary": "Context.", "sources": [{"label": "GOV.UK", "url": "https://www.gov.uk/x", "quote": "A quote"}]}

    def test_claim_fp_is_optional_and_validated(self):
        claim = {"type": "claim", "id": "c_1", "session": "2026-11-18-pmqs", "argument": "x", "checkable": True}
        stamped = {**self.CHECK, "claim_fp": fingerprint(claim)[:16]}
        self.assertEqual(CheckEvent.model_validate(stamped).claim_fp, fingerprint(claim)[:16])
        self.assertIsNone(CheckEvent.model_validate(self.CHECK).claim_fp)  # legacy checks still validate
        self.assertIsNone(validate_event(self.CHECK).claim_fp)
        for bad in ("short", "0123456789ABCDEF", "0123456789abcdef0", 123):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                CheckEvent.model_validate({**self.CHECK, "claim_fp": bad})

    def test_claim_fp_does_not_change_source_hash(self):
        stamped = {**self.CHECK, "claim_fp": "0123456789abcdef"}
        self.assertEqual(compute_source_hash(stamped), compute_source_hash(self.CHECK))
        self.assertNotEqual(compute_source_hash({**self.CHECK, "summary": "Other"}), compute_source_hash(self.CHECK))



class CheckSourceLegalFieldTests(unittest.TestCase):
    """PR 2: optional legal provenance on check sources (copied from evidence, never from model output)."""

    LEGAL = {"label": "Online Safety Act 2023, s. 86 (as at 2024-06-01)",
             "url": "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-06-01#section-86",
             "quote": "OFCOM must carry out a consultation", "provision": "s. 86(1)", "as_of": "2024-06-01",
             "legal_kind": "statute", "legal_status": "in_force"}

    def check(self, *sources):
        return {**CheckClaimFingerprintTests.CHECK, "status": "supported", "sources": list(sources)}

    def test_legal_fields_validate(self):
        for kind, status in (("statute", "in_force"), ("statute", "prospective"), ("statute", "repealed"),
                             ("statute_es", "vacatio"), ("bill", "printed"), ("amendment", "tabled")):
            with self.subTest(kind=kind, status=status):
                event = self.check({**self.LEGAL, "legal_kind": kind, "legal_status": status})
                source = CheckEvent.model_validate(event).sources[0]
                self.assertEqual((source.legal_kind, source.legal_status, source.provision, source.as_of),
                                 (kind, status, "s. 86(1)", "2024-06-01"))
        for bad in ({"legal_kind": "treaty"}, {"legal_status": "maybe"}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                CheckEvent.model_validate(self.check({**self.LEGAL, **bad}))

    def test_legacy_sources_still_validate(self):
        legacy = self.check({"label": "GOV.UK", "url": "https://www.gov.uk/x", "quote": "q"})
        source = CheckEvent.model_validate(legacy).sources[0]
        self.assertIsNone(source.provision)
        self.assertIsNone(source.legal_status)
        self.assertIsNotNone(validate_event(self.check(self.LEGAL)))

    def test_legal_fields_do_not_change_source_hash(self):
        plain = {key: value for key, value in self.LEGAL.items() if key in {"label", "url", "quote"}}
        self.assertEqual(compute_source_hash(self.check(self.LEGAL)), compute_source_hash(self.check(plain)))


class CheckReviewMarkerTests(unittest.TestCase):
    """PR 4: optional second-reader markers on checks; additive, validated, and outside `source_hash`."""

    def check(self, **extra):
        legal = CheckSourceLegalFieldTests().check(CheckSourceLegalFieldTests.LEGAL)
        return {**legal, "status": "contradicted", **extra}

    def test_review_markers_validate(self):
        for review, checks in (("second_read", [1, 7]), ("second_read_timeout", [])):
            with self.subTest(review=review):
                event = CheckEvent.model_validate(self.check(review=review, review_checks=checks))
                self.assertEqual((event.review, event.review_checks), (review, checks))
        for bad in ({"review": "reviewed"}, {"review_checks": ["two"]}, {"review_checks": "1"}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                CheckEvent.model_validate(self.check(**bad))

    def test_legacy_checks_without_markers_still_validate(self):
        event = CheckEvent.model_validate(self.check())
        self.assertIsNone(event.review)
        self.assertEqual(event.review_checks, [])
        self.assertIsNotNone(validate_event({**self.check(), "status": "checking", "review": None}))

    def test_review_markers_and_provision_do_not_change_source_hash(self):
        plain = self.check()
        marked = self.check(review="second_read", review_checks=[2, 4])
        self.assertEqual(compute_source_hash(marked), compute_source_hash(plain))
        wire = {"label", "url", "quote"}
        stripped = {**plain, "sources": [{key: value for key, value in source.items() if key in wire}
                                         for source in plain["sources"]]}
        self.assertEqual(compute_source_hash(stripped), compute_source_hash(marked))

    def test_hub_keeps_review_markers(self):
        hub = Hub()
        event = {**self.check(review="second_read_timeout", review_checks=[]), "status": "context"}
        hub.publish([event])
        stored = hub.state(event["session"])["checks"][0]
        self.assertEqual(stored["review"], "second_read_timeout")


class ContractGuardrailTests(unittest.TestCase):
    def test_decisive_check_requires_valid_source_url(self):
        for status in ("supported", "contradicted", "misleading"):
            with self.assertRaises(ValidationError):
                CheckEvent.model_validate({
                    "type": "check",
                    "id": "k_1",
                    "claim_id": "c_1",
                    "session": "s",
                    "status": status,
                    "summary": "No source",
                    "sources": [],
                })
            with self.assertRaises(ValidationError):
                CheckEvent.model_validate({
                    "type": "check",
                    "id": "k_1",
                    "claim_id": "c_1",
                    "session": "s",
                    "status": status,
                    "summary": "Non-http URL",
                    "sources": [{"label": "Bad", "url": "ftp://example.com/doc"}],
                })
            ok = CheckEvent.model_validate({
                "type": "check",
                "id": "k_1",
                "claim_id": "c_1",
                "session": "s",
                "status": status,
                "summary": "Sourced",
                "sources": [{"label": "OBR", "url": "https://obr.uk/report"}],
            })
            self.assertEqual(ok.status, status)

    def test_hub_rejects_unsourced_decisive_check_all_or_nothing(self):
        hub = Hub()
        with self.assertRaises(ValueError):
            hub.publish([{
                "type": "check",
                "id": "k_1",
                "claim_id": "c_1",
                "session": "s",
                "status": "contradicted",
                "sources": [],
            }])
        self.assertEqual(hub.seq, 0)

    def test_hub_log_replay_downgrades_corrupted_unsourced_decisive_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "events.jsonl"
            log.write_text(
                json.dumps({
                    "type": "check",
                    "id": "k_legacy",
                    "claim_id": "c_1",
                    "session": "s",
                    "status": "supported",
                    "sources": [],
                }) + "\n",
                encoding="utf-8",
            )
            hub = Hub(log)
            try:
                checks = hub.state("s")["checks"]
                self.assertEqual(len(checks), 1)
                self.assertEqual(checks[0]["status"], "unverified")
            finally:
                if hub._log:
                    hub._log.close()

    def test_hub_state_returns_deep_copies_without_aliasing_internal_dicts(self):
        hub = Hub()
        hub.publish([
            {"type": "claim", "id": "c_1", "session": "s", "argument": "Said x.", "t_audio": 1.0},
            {
                "type": "check",
                "id": "k_1",
                "claim_id": "c_1",
                "session": "s",
                "status": "supported",
                "sources": [{"label": "OBR", "url": "https://obr.uk/report"}],
            },
        ])
        snap = hub.state("s")
        snap["claims"][0]["check"] = {"mutated": True}
        snap["checks"][0]["sources"].clear()
        snap2 = hub.state("s")
        self.assertNotIn("check", snap2["claims"][0])
        self.assertEqual(len(snap2["checks"][0]["sources"]), 1)

    def test_live_graph_patch_rejects_political_edges_and_legacy_fields(self):
        with self.assertRaises(ValidationError):
            GraphPatchEvent.model_validate({
                "type": "graph.patch",
                "session": "s",
                "t_audio": 10.0,
                "add_edges": [{"source": "a", "target": "b", "kind": "rebuts"}],
            })
        with self.assertRaises(ValidationError):
            GraphPatchEvent.model_validate({
                "type": "graph.patch",
                "session": "s",
                "t_audio": 10.0,
                "add_nodes": [{"id": "arg:1", "kind": "argument", "label": "X", "depth": 2, "topic_id": "welfare"}],
            })
        with self.assertRaises(ValidationError):
            GraphPatchEvent.model_validate({
                "type": "graph.patch",
                "session": "s",
                "t_audio": 10.0,
                "add_nodes": [{
                    "id": "mp:welfare/cuts/1",
                    "kind": "mp",
                    "label": "MP",
                    "depth": 2,
                    "topic_id": "welfare",
                    "check_status": "supported",
                }],
            })


if __name__ == "__main__":
    unittest.main()
