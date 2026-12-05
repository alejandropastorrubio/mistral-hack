"""Executable wire-contract tests replacing prose schemas in docs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from despatch.analysis.models import Claim as AnalysisClaim
from despatch.contracts import (
    CheckEvent,
    ClaimEvent,
    GraphPatchEvent,
    TurnEvent,
    validate_event,
)
from despatch.graph.models import Claim as GraphClaim
from despatch.graph.reducer import apply_patch, as_sorted, empty
from despatch.hub.store import Hub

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
        for patch in patches:
            self.assertIsInstance(validate_event(patch), GraphPatchEvent)
            apply_patch(state, patch)
        expected_graph = {"nodes": expected["nodes"], "edges": expected["edges"]}
        self.assertEqual(as_sorted(state), expected_graph)
        # Idempotence: re-applying the last patch leaves state unchanged
        apply_patch(state, patches[-1])
        self.assertEqual(as_sorted(state), expected_graph)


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
