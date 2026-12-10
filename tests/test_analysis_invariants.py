"""Executable invariant tests for despatch.analysis postprocessing, filtering and briefings."""

from __future__ import annotations

import unittest

from despatch.analysis.analyzer import MIN_WORDS, is_ritual_topic, should_analyse
from despatch.analysis.briefing import briefing_for
from despatch.analysis.postprocess import estimate_t_audio, locate_quote, neutral_argument, slugify


class AnalysisInvariantTests(unittest.TestCase):
    def test_neutral_argument_replaces_judgemental_verbs_but_keeps_admitted_to(self):
        self.assertEqual(neutral_argument("Claimed the plan failed."), "Asserted the plan failed.")
        self.assertEqual(neutral_argument("Alleged £10m was cut."), "Asserted £10m was cut.")
        self.assertEqual(neutral_argument("Admitted spending rose."), "Asserted spending rose.")
        self.assertEqual(neutral_argument("Admitted to hospital last week."), "Admitted to hospital last week.")
        self.assertEqual(neutral_argument("Said welfare costs rose."), "Said welfare costs rose.")

    def test_locate_quote_exact_fuzzy_and_missing(self):
        text = "Mr Speaker, working-age welfare is costing £180 billion a year right now."
        exact = locate_quote(text, "costing £180 billion a year")
        self.assertIsNotNone(exact)
        self.assertEqual(exact[0], "costing £180 billion a year")

        fuzzy = locate_quote(text, "working age welfare is costing £180 billion")
        self.assertIsNotNone(fuzzy)
        self.assertIn("working-age welfare", fuzzy[0])

        self.assertIsNone(locate_quote(text, "completely unrelated mars colony quote"))
        self.assertIsNone(locate_quote(text, ""))

    def test_estimate_t_audio_interpolates_within_bounds(self):
        turn = {"text": "0123456789", "t_start": 100.0, "t_end": 120.0}
        self.assertEqual(estimate_t_audio(turn, 0), 100.0)
        self.assertEqual(estimate_t_audio(turn, 5), 110.0)
        self.assertEqual(estimate_t_audio(turn, 10), 120.0)

    def test_slugify_produces_stable_lowercase_slugs(self):
        self.assertEqual(slugify("Cost of Living & NHS!"), "cost-of-living-nhs")
        self.assertEqual(slugify("   "), "other")

    def test_should_analyse_filters_chair_and_short_ritual_but_keeps_figures(self):
        long_text = " ".join(["word"] * 20)
        self.assertFalse(should_analyse({"speaker": "Mr Speaker", "party": "Speaker", "text": long_text}))
        self.assertFalse(should_analyse({"speaker": "Madam Deputy Speaker", "party": None, "text": long_text}))
        self.assertTrue(should_analyse({"speaker": "Unidentified speaker", "party": None, "text": long_text}))
        self.assertFalse(
            should_analyse({"speaker": "Kemi Badenoch", "party": "Conservative", "text": "Prime Minister."})
        )
        self.assertTrue(should_analyse({"speaker": "Kemi Badenoch", "party": "Conservative", "text": "£180 billion."}))
        min_text = " ".join(["word"] * MIN_WORDS)
        self.assertTrue(should_analyse({"speaker": "Unknown (speaker_4)", "party": None, "text": min_text}))

    def test_ritual_topic_word_boundaries_avoid_policy_false_positives(self):
        for topic, tid in (
            ("Engagements", "engagements"),
            ("Points of Order", "points-of-order"),
            ("Business of the House", "business-of-the-house"),
            ("Presentation of Bills", "presentation-of-bills"),
            ("Royal Tributes", "royal-tributes"),
            ("Family Condolences", "condolences-motion"),
            ("Tribute to former MP", "other"),
        ):
            self.assertTrue(is_ritual_topic(topic, tid), f"expected ritual: {(topic, tid)}")
        for topic, tid in (
            ("Distributed Energy", "distributed-energy"),
            ("Tax Attribution", "tax-attribution"),
            ("National Insurance Contributions", "national-insurance-contributions"),
            ("Military Engagements", "military-engagements"),
            ("Small Business Rates", "small-business-rates"),
            ("Courtesy Cars", "courtesy-cars"),
        ):
            self.assertFalse(is_ritual_topic(topic, tid), f"false positive ritual drop: {(topic, tid)}")

    def test_runtime_session_briefing_loads(self):
        text = briefing_for("2026-11-18-pmqs")
        self.assertIn("Andy Burnham", text)
        self.assertIn("Kemi Badenoch", text)
        self.assertEqual(briefing_for("nonexistent-session-id"), "")


if __name__ == "__main__":
    unittest.main()
