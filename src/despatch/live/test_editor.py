"""E8 editor mode: decisions, what briefings/alerts use, and alerts in editor mode."""
import os
import unittest
from unittest import mock

from despatch.alerts.rules import Rule, SittingContext, match_event
from despatch.live import editor

CHECK = {"type": "check", "claim_id": "c_1", "session": "s", "status": "misleading", "final": True}


class EditorTest(unittest.TestCase):
    def test_review_event_validates(self):
        with self.assertRaises(ValueError):
            editor.review_event("s", {"claim_id": "c_1", "decision": "maybe"}, CHECK)
        with self.assertRaises(ValueError):
            editor.review_event("s", {"claim_id": "c_1", "decision": "confirm"}, {**CHECK, "final": False})
        ev = editor.review_event("s", {"claim_id": "c_1", "decision": "override", "status": "misleading"}, CHECK)
        self.assertEqual(ev["decision"], "confirm")          # overriding to the same verdict is a confirmation
        ev = editor.review_event("s", {"claim_id": "c_1", "decision": "override", "status": "supported"}, CHECK)
        self.assertEqual((ev["status"], ev["original_status"]), ("supported", "misleading"))

    def test_effective_verdict(self):
        review = editor.review_event("s", {"claim_id": "c_1", "decision": "override", "status": "supported"}, CHECK)
        self.assertEqual(editor.effective(CHECK, None, editor=False), "misleading")
        self.assertIsNone(editor.effective(CHECK, None, editor=True))          # editor mode: unreviewed stays out
        self.assertEqual(editor.effective(CHECK, review, editor=True), "supported")
        later = {**CHECK, "status": "contradicted"}                            # the checker changed its mind
        self.assertIsNone(editor.effective(later, review, editor=True))
        self.assertEqual(editor.effective(later, review, editor=False), "contradicted")

    def test_alerts_in_editor_mode(self):
        rule = Rule(triggers=["false_claim"])
        ctx = SittingContext("s")
        with mock.patch.dict(os.environ, {"DESPATCH_EDITOR_MODE": "0"}):
            self.assertEqual(len(match_event(rule, CHECK, ctx)), 1)
        with mock.patch.dict(os.environ, {"DESPATCH_EDITOR_MODE": "1"}):
            self.assertEqual(match_event(rule, CHECK, ctx), [])
            confirm = editor.review_event("s", {"claim_id": "c_1", "decision": "confirm"}, CHECK)
            self.assertEqual(len(match_event(rule, confirm, ctx)), 1)
            cleared = editor.review_event("s", {"claim_id": "c_1", "decision": "override", "status": "supported"}, CHECK)
            self.assertEqual(match_event(rule, cleared, ctx), [])


if __name__ == "__main__":
    unittest.main()
