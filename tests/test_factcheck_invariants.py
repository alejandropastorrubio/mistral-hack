"""Additional invariant tests for despatch.factcheck guardrails."""

from __future__ import annotations

import json
import unittest

from despatch.contracts import DECISIVE_CHECK_STATUSES, CheckEvent
from despatch.factcheck.worker import Source, Verdict, guard_verdict, initial_check, search_results
from despatch.hub.store import Hub


class _FakeWebResponse:
    def __init__(self, entries: dict):
        self._entries = entries

    def model_dump(self, **kwargs):
        return {
            "outputs": [
                {
                    "type": "tool.execution",
                    "name": "web_search",
                    "info": {"result": json.dumps(self._entries)},
                }
            ]
        }


class FactcheckInvariantTests(unittest.TestCase):
    def test_hansard_excluded_as_independent_web_search_source(self):
        resp = _FakeWebResponse({
            "a": {"url": "https://hansard.parliament.uk/commons/2019-01-15/debates/x", "title": "Hansard"},
            "b": {"url": "https://commonslibrary.parliament.uk/research-briefings/cbp-1234/", "title": "Library"},
        })
        found = search_results(resp)
        self.assertEqual([item["url"] for item in found], ["https://commonslibrary.parliament.uk/research-briefings/cbp-1234/"])

    def test_guard_verdict_rejects_elided_and_too_short_quotes(self):
        evidence = [{
            "url": "https://www.gov.uk/doc",
            "label": "GOV.UK",
            "text": "The official spending figure was £180 billion in 2026.",
        }]
        elided = Verdict(
            status="supported",
            summary="Yes",
            sources=[Source(
                label="GOV.UK",
                url="https://www.gov.uk/doc",
                quote="The official [...] £180 billion in 2026.",
            )],
        )
        self.assertEqual(guard_verdict(elided, evidence).status, "unverified")

        too_short = Verdict(
            status="supported",
            summary="Yes",
            sources=[Source(label="GOV.UK", url="https://www.gov.uk/doc", quote="£180 billion")],
        )
        self.assertEqual(guard_verdict(too_short, evidence).status, "unverified")

    def test_initial_check_conforms_to_contract(self):
        claim = {"id": "c_0011_5", "session": "2026-11-18-pmqs", "t_audio": 521.4}
        chk = initial_check(claim)
        parsed = CheckEvent.model_validate(chk)
        self.assertEqual(parsed.id, "k_0011_5")
        self.assertEqual(parsed.status, "checking")
        self.assertNotIn(parsed.status, DECISIVE_CHECK_STATUSES)
        self.assertIs(parsed.final, False)
        hub = Hub()
        hub.publish([chk])
        self.assertEqual(hub.state(claim["session"])["checks"][0]["status"], "checking")


if __name__ == "__main__":
    unittest.main()
