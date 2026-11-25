"""Tests for E4-E7: two checkers and a judge, quote found in the source, confidence, and correction history."""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from despatch.factcheck import verify
from despatch.factcheck.worker import Source, Verdict, apply_verdict, guard_verdict, panel_verdict, process

URL = "https://www.gov.uk/figures"
TEXT = "The department reported that spending on working age welfare was £180 billion in 2025 according to the Office for Budget Responsibility."
EVIDENCE = [{"url": URL, "label": "Official", "text": TEXT}]
CLAIM = {"id": "c_1", "session": "s", "argument": "Welfare costs 180 billion", "numbers": ["£180 billion/year"]}


def verdict(status, quote=TEXT[:60]):
    return Verdict(status=status, summary=f"{status} summary", conclusion=f"{status}.", sources=[Source(url=URL, label="x", quote=quote)] if quote else [])


class QuoteTests(unittest.TestCase):
    def test_quote_found_tolerates_typography_and_case(self):
        self.assertTrue(verify.quote_in("SPENDING on working-age welfare", "spending on working\u2013age welfare"))
        self.assertFalse(verify.quote_in("short", "short"))
        self.assertFalse(verify.quote_in("a quote with [...] an elision", "a quote with [...] an elision"))

    def test_figures_skip_years(self):
        self.assertEqual(verify.claim_figures({"numbers": ["£180 billion/year", "2027-28", "25,000 work placements"]}), ["180", "25000"])
        self.assertTrue(verify.figure_in(["25000"], "about 25,000 placements"))
        self.assertFalse(verify.figure_in(["180"], "1800 people"))

    def test_guard_marks_sources_and_hides_unfound_quotes(self):
        good = guard_verdict(verdict("supported"), EVIDENCE, claim=CLAIM)
        self.assertEqual(good.status, "supported")
        self.assertTrue(good.sources[0].quote_found)
        self.assertTrue(good.sources[0].figure_found)
        mixed = Verdict(status="context", summary="s", sources=[Source(url=URL, label="x", quote="A sentence that is not in the source at all")])
        result = guard_verdict(mixed, EVIDENCE)
        self.assertEqual((result.sources[0].quote_found, result.sources[0].quote), (False, ""))
        self.assertEqual(guard_verdict(Verdict(status="supported", summary="s", sources=mixed.sources), EVIDENCE).status, "unverified")

    def test_quote_in_full_text_counts_when_outside_the_excerpt(self):
        excerpt = [{"url": URL, "label": "Official", "text": "unrelated excerpt " * 5}]
        result = guard_verdict(verdict("supported"), excerpt, full={URL: TEXT})
        self.assertTrue(result.sources[0].quote_found)


class ConfidenceTests(unittest.TestCase):
    def test_agreement_and_found_quotes_raise_confidence(self):
        found = [Source(url=URL, label="x", quote="q", quote_found=True)]
        missing = [Source(url=URL, label="x", quote="", quote_found=False)] + found
        agree = verify.confidence("supported", panel="agree", sources=found)
        self.assertGreater(agree, verify.confidence("supported", panel="single", sources=found))
        self.assertGreater(verify.confidence("supported", panel="single", sources=found), verify.confidence("supported", panel="judge", sources=found))
        self.assertGreater(agree, verify.confidence("supported", panel="agree", sources=missing))
        self.assertTrue(all(0 <= verify.confidence(s, panel=p, sources=[]) <= 1 for s in verify.CAUTION for p in ("agree", "judge", "quick")))

    def test_most_cautious(self):
        self.assertEqual(verify.most_cautious("supported", "context"), "context")
        self.assertEqual(verify.most_cautious("contradicted", "unverified"), "unverified")


class CorrectionTests(unittest.TestCase):
    def test_changed_final_verdict_keeps_history(self):
        book = verify.Corrections()
        key = ("s", "c_1")
        self.assertEqual(book.record(key, {"status": "supported", "conclusion": "Yes."}, CLAIM), [])
        self.assertEqual(book.record(key, {"status": "supported", "conclusion": "Yes again."}, CLAIM), [])
        history = book.record(key, {"status": "contradicted", "conclusion": "No."}, {**CLAIM, "argument": "Changed"})
        self.assertEqual([(h["status"], h["conclusion"]) for h in history], [("supported", "Yes again.")])
        self.assertIn("transcribed again", history[0]["reason"])
        self.assertTrue(history[0]["at"].endswith("Z"))
        self.assertEqual(len(book.record(key, {"status": "context", "conclusion": "Partly."}, CLAIM)), 2)


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def run_panel(self, a, b, judge=None):
        with patch("despatch.factcheck.worker.DUAL_CHECK", True), \
             patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock, **a), \
             patch("despatch.factcheck.worker.run_second_editor", new_callable=AsyncMock, **b), \
             patch("despatch.factcheck.worker.run_judge", new_callable=AsyncMock, **(judge or {"side_effect": AssertionError("judge not expected")})) as judged:
            return await panel_verdict(None, CLAIM, "{}", EVIDENCE, {}), judged

    async def test_agreement_publishes_primary_without_judge(self):
        result, judged = await self.run_panel({"return_value": verdict("supported")}, {"return_value": verdict("supported")})
        self.assertEqual(result.status, "supported")
        self.assertIsNone(result.disagreement)
        self.assertGreaterEqual(result.confidence, 0.8)
        judged.assert_not_awaited()

    async def test_disagreement_goes_to_judge(self):
        from despatch.factcheck.worker import JudgeVerdict
        ruling = JudgeVerdict(status="context", summary="s", conclusion="c", sources=verdict("context").sources, reason="The source gives the figure but not the timeframe.")
        result, judged = await self.run_panel({"return_value": verdict("supported")}, {"return_value": verdict("context")}, {"return_value": ruling})
        self.assertEqual(result.status, "context")
        self.assertEqual(result.disagreement, {"a": "supported", "b": "context", "judge_reason": "The source gives the figure but not the timeframe."})
        self.assertLess(result.confidence, 0.6)
        judged.assert_awaited_once()

    async def test_judge_failure_shows_more_cautious_verdict(self):
        result, _ = await self.run_panel({"return_value": verdict("supported")}, {"return_value": verdict("unverified", quote=None)}, {"side_effect": RuntimeError("down")})
        self.assertEqual(result.status, "unverified")
        self.assertIn("more cautious", result.disagreement["judge_reason"])

    async def test_second_checker_alone_never_publishes_a_firm_verdict(self):
        result, _ = await self.run_panel({"side_effect": RuntimeError("down")}, {"return_value": verdict("supported")})
        self.assertEqual(result.status, "context")
        self.assertLessEqual(result.confidence, 0.5)

    async def test_switch_off_runs_one_checker(self):
        with patch("despatch.factcheck.worker.DUAL_CHECK", False), \
             patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock, return_value=verdict("supported")), \
             patch("despatch.factcheck.worker.run_second_editor", new_callable=AsyncMock) as second:
            result = await panel_verdict(None, CLAIM, "{}", EVIDENCE, {})
        self.assertEqual(result.panel["mode"], "single")
        second.assert_not_awaited()

    def test_apply_verdict_adds_optional_fields_only_when_set(self):
        check = {"confidence": 0.9, "disagreement": {"a": "x"}}
        apply_verdict(check, Verdict(status="context", summary="s"), final=False)
        self.assertNotIn("confidence", check)
        self.assertNotIn("disagreement", check)
        apply_verdict(check, guard_verdict(verdict("supported"), EVIDENCE).model_copy(update={"confidence": 0.8}), final=True)
        self.assertEqual(check["confidence"], 0.8)
        self.assertTrue(check["sources"][0]["quote_found"])

    async def test_reprocessed_claim_publishes_history(self):
        claim = {"type": "claim", "id": "c_hist", "session": "s_hist", "checkable": True, "argument": "A"}
        client = AsyncMock()
        client.get.return_value = httpx.Response(200, json={"turns": []}, request=httpx.Request("GET", "http://test/state"))
        rounds = [Verdict(status="supported", summary="Yes", conclusion="Yes."), Verdict(status="contradicted", summary="No", conclusion="No.")]
        with patch("despatch.factcheck.worker.corrections", verify.Corrections()), patch("despatch.factcheck.worker.DEEP_FALLBACK", False), \
             patch("despatch.factcheck.worker.RETRIEVER", "web"), patch("despatch.factcheck.worker.publish", new_callable=AsyncMock) as publish:
            for result in rounds:
                with patch("despatch.factcheck.worker.investigate", new_callable=AsyncMock, return_value=result):
                    await process(client, None, {**claim, "argument": result.summary}, MagicMock())
        events = [call.args[1] for call in publish.await_args_list]
        self.assertNotIn("history", events[1])
        self.assertNotIn("history", events[2])  # re-checking is not a correction yet
        self.assertEqual(events[-1]["status"], "contradicted")
        self.assertEqual(events[-1]["history"][0]["conclusion"], "Yes.")


if __name__ == "__main__":
    unittest.main()
