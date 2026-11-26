"""E1 fact sheets, E2 official sources and their health tests, E3 earlier fact-checks: offline, on recorded responses.

    uv run --no-sync python -m unittest src/despatch/factcheck/test_official.py

Fixtures in fixtures/ are real API responses trimmed to a few periods, except google_claimreview_example.json,
which follows the documented ClaimReview API schema (no key was available to record one).
"""

import asyncio
import json
import os
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from despatch.factcheck import debunked, factsheet, official, worker

FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text())


def transport(routes: dict):
    """A MockTransport that answers by URL substring; anything else is a 404."""
    def handler(request: httpx.Request):
        for part, body in routes.items():
            if part in str(request.url):
                if isinstance(body, int):
                    return httpx.Response(body)
                return httpx.Response(200, json=body)
        return httpx.Response(404)
    return httpx.MockTransport(handler)


class Series(unittest.TestCase):
    def test_parsers(self):
        ons = official.parse_ons(fixture("ons_d7g7.json"))
        self.assertEqual(ons[-1].period, "2026-10")
        self.assertEqual(ons[-1].value, 3.6)
        self.assertEqual(ons[-1].released, date(2026, 11, 18))
        es = official.parse_eurostat(fixture("eurostat_hicp_es.json"))
        self.assertEqual([o.period for o in es], ["2026-08", "2026-09", "2026-10"])
        ine = official.parse_ine(fixture("ine_ipc290750.json"))
        self.assertEqual(ine[-1].period, "2026-10")

    def test_only_periods_published_by_the_sitting(self):
        s = official.BY_ID["ons-cpi"]
        obs = official.parse_ons(fixture("ons_d7g7.json"))
        before = official.available(obs, s, date(2026, 11, 17))
        self.assertEqual(before[-1].period, "2026-09")          # October's figure came out on the 18th
        doc = official.series_doc(s, obs, date(2026, 11, 18))
        self.assertIn("October 2026: 3.6", doc["text"])
        self.assertEqual(doc["url"], "https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/d7g7/mm23")
        self.assertTrue(worker.trusted_url(doc["url"]))
        self.assertIsNone(official.series_doc(s, obs, date(2025, 1, 1)))

    def test_matching(self):
        ids = lambda text, c="UK": [s.id for s in official.matching_series({"argument": text}, c)]
        self.assertEqual(ids("Inflation has more than doubled"), ["ons-cpi"])
        self.assertIn("ons-unemployment", ids("unemployment is the highest in a decade"))
        self.assertEqual(ids("La inflación está disparada", "ES"), ["eurostat-hicp-es", "ine-cpi"])
        self.assertEqual(ids("The deal puts the Union first"), [])


class Health(unittest.IsolatedAsyncioTestCase):
    async def test_current_ok_legacy_stale_missing_dead(self):
        routes = {"DATOS_SERIE/IPC290750": fixture("ine_ipc290750.json"), "DATOS_SERIE/IPC251856": fixture("ine_ipc251856_legacy.json"),
                  "prc_hicp_minr": fixture("eurostat_hicp_es.json"), "prc_hicp_manr": 400}
        async with httpx.AsyncClient(transport=transport(routes)) as client:
            today = date(2026, 11, 26)
            ok = await official.series_health(client, official.BY_ID["ine-cpi"], today)
            stale = await official.series_health(client, official.BY_ID["ine-cpi-legacy"], today)
            dead = await official.series_health(client, official.BY_ID["eurostat-hicp-es-legacy"], today)
            fine = await official.series_health(client, official.BY_ID["eurostat-hicp-es"], today)
        self.assertEqual((ok["status"], ok["latest"]), ("ok", "2026-10"))
        self.assertEqual((stale["status"], stale["latest"]), ("stale", "2025-12"))
        self.assertEqual(dead["status"], "dead")
        self.assertEqual(fine["status"], "ok")

    async def test_document_source(self):
        async with httpx.AsyncClient(transport=transport({"writtenquestions": fixture("written_answer_unemployment.json")})) as client:
            docs = await official.written_answers(client, "unemployment", date(2026, 11, 25), 1)
        self.assertEqual(len(docs), 1)
        self.assertTrue(docs[0]["url"].startswith("https://questions-statements.parliament.uk/written-questions/detail/"))
        self.assertIn("Answer:", docs[0]["text"])
        self.assertTrue(worker.trusted_url(docs[0]["url"]))


class FactSheet(unittest.IsolatedAsyncioTestCase):
    async def test_order_of_business_and_build_and_lookup(self):
        routes = {"whatson-api": fixture("whatson_2026-11-26.json"), "timeseries/d7g7": fixture("ons_d7g7.json")}
        async with httpx.AsyncClient(transport=transport(routes)) as client:
            topics = await factsheet.order_of_business(client, "2026-11-26", "House of Commons")
            self.assertIn("Ofgem January Price Cap", topics)
            self.assertNotIn("Access to stroke services in remote areas", topics)     # Westminster Hall
            cfg = SimpleNamespace(id="s-test", date="2026-11-26", house="House of Commons", title="Questions", uk_commons=True)
            sheet = await factsheet.build(client, cfg)
        self.assertEqual(list(sheet["series"]), ["ons-cpi"])          # the other series 404 here
        docs = factsheet.lookup(sheet, {"argument": "Inflation is 3.6 per cent", "session": "2026-11-26-x"})
        self.assertEqual(docs[0]["series"], "ons-cpi")
        self.assertTrue(docs[0]["factsheet"])
        self.assertEqual(factsheet.lookup(sheet, {"argument": "The deal puts the Union first", "session": "2026-11-26-x"}), [])

    async def test_worker_switch(self):
        with patch.object(worker, "OFFICIAL", False):
            self.assertEqual(await worker.official_evidence(None, {"argument": "Inflation is 3.6%"}), [])


class Debunked(unittest.TestCase):
    def test_claimreview_match_date_and_rating(self):
        data = fixture("google_claimreview_example.json")
        found = debunked.parse_google(data, "Child poverty has fallen since 2010, the minister said", date(2026, 11, 18))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["rating"], found[0]["corrected"], found[0]["date"]), ("Misleading", True, "2024-05-09"))
        self.assertEqual(debunked.parse_google(data, "Child poverty has fallen since 2010", date(2024, 1, 1)), [])   # reviewed after the sitting
        self.assertEqual(debunked.parse_google(data, "Bus fares are capped at two pounds", None), [])

    def test_full_fact_through_exa(self):
        data = fixture("exa_fullfact_child_poverty.json")
        found = debunked.parse_exa_fullfact(data, "Child poverty has fallen since 2010", date(2026, 11, 18))
        self.assertGreaterEqual(len(found), 1)
        self.assertEqual(found[0]["publisher"], "Full Fact")
        self.assertTrue(found[0]["url"].startswith("https://fullfact.org/"))
        self.assertEqual(debunked.parse_exa_fullfact(data, "Child poverty has fallen since 2010", date(2024, 1, 1)), [])

    def test_full_fact_claim_boxes_and_strict_corrected_badge(self):
        text = ("Angela Rayner is wrong on tuition fees – Full Fact\n\nAbbas Panjwani\n\n10 December 2019\n\n# Angela Rayner is wrong on tuition fees\n\n"
                " By Abbas Panjwani • 2 mins \n\n## What was claimed\n\nLabour did not triple tuition fees.\n\n## Our verdict\n\n"
                " Incorrect. Labour tripled fees from £1,000 per year to £3,000 per year in 2006.\n\n>\n> “we didn't triple tuition fees.”")
        data = {"results": [{"url": "https://fullfact.org/election-2019/angela-rayner-wrong-tuition-fees/", "publishedDate": "2019-12-10T00:00:00Z",
                             "title": "Angela Rayner is wrong on tuition fees – Full Fact", "text": text}]}
        self.assertEqual(debunked.claim_pairs(text)[0][0], "Labour did not triple tuition fees.")
        ours = "Stated the previous Conservative government slashed youth services, cut the education maintenance allowance, and trebled tuition fees."
        found = debunked.parse_exa_fullfact(data, ours, date(2026, 11, 18))
        self.assertTrue(found and found[0]["rating"].startswith("Incorrect."))
        self.assertFalse(found[0]["corrected"])          # same topic, a different (opposite) claim: no "Already corrected" badge
        same = debunked.parse_exa_fullfact(data, "Labour did not triple tuition fees, they were £1,000", date(2026, 11, 18))
        self.assertTrue(same[0]["corrected"])
        self.assertFalse(debunked.verdict_line(" By Grace Rahman • Europe • 2 mins \nThe backstop is temporary.").startswith("By"))

    def test_off_without_keys(self):
        with patch.dict(os.environ, {"EXA_API_KEY": "", "GOOGLE_FACTCHECK_API_KEY": ""}):
            self.assertFalse(debunked.enabled())
            self.assertEqual(asyncio.run(debunked.already_checked(None, {"argument": "x"})), [])

    def test_google_called_only_with_key(self):
        seen = []

        def handler(request):
            seen.append(request.url.params.get("key"))
            return httpx.Response(200, json=fixture("google_claimreview_example.json"))

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await debunked.google(client, {"argument": "Child poverty has fallen since 2010", "session": "2026-11-18-pmqs"})
        with patch.dict(os.environ, {"GOOGLE_FACTCHECK_API_KEY": "k"}):
            self.assertEqual(len(asyncio.run(run())), 1)
        self.assertEqual(seen, ["k"])


class AttachPrior(unittest.IsolatedAsyncioTestCase):
    async def test_adds_matches_to_the_check(self):
        async def found():
            return [{"publisher": "Full Fact", "date": "2024-05-08", "corrected": True}]
        task = asyncio.create_task(found())
        check = {}
        await worker.attach_prior(check, task, wait=1)
        self.assertEqual(check["already_checked"][0]["publisher"], "Full Fact")
        await worker.attach_prior(check := {}, None)
        self.assertNotIn("already_checked", check)


if __name__ == "__main__":
    unittest.main()
