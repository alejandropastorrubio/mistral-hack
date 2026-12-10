import unittest
from datetime import date

import httpx

from . import hansard_identity as identity

TEXT = ("There is no reference to pain or suffering in this bill. "
        "The BMA survey this year shows that support from GPs has fallen.")
DAY = date(2025, 9, 19)
ROW = {"MemberName": "Baroness Coffey", "MemberId": 4098, "House": "Lords", "SittingDate": "2025-09-19",
       "ContributionTextFull": TEXT, "ContributionExtId": "ACFC58FD-9D49-4273-B607-95A7465DE47A",
       "DebateSectionExtId": "E9BB0A6B-3259-4F79-82CE-845506281E4F"}


class HansardTests(unittest.IsolatedAsyncioTestCase):
    async def lookup(self, responses, text=TEXT):
        requests = []

        def respond(req):
            if req.url.path.endswith("/History"):
                member = {"id": 4098, "houseMembershipHistory": [{"house": 2, "membershipStartDate": "2025-01-01"}],
                          "nameHistory": [{"startDate": "2025-01-01", "nameDisplayAs": "Baroness Coffey"}]}
                return httpx.Response(200, json=[{"value": member}])
            requests.append(req)
            return httpx.Response(200, json={"Results": responses[len(requests) - 1]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            result = await identity.candidate(client, text, DAY, "Lords")
        return result, requests

    async def test_two_independent_excerpts_and_unique_same_speech(self):
        result, requests = await self.lookup([[ROW], [ROW]])
        self.assertEqual(result["member_id"], 4098)
        self.assertEqual(len(result["quotes"]), 2)
        self.assertTrue(all(req.url.params["endDate"] == DAY.isoformat() for req in requests))
        self.assertNotIn("Coffey", str(requests[0].url))

    async def test_ambiguous_conflicting_off_date_and_missing_text(self):
        for alternative in ([], [ROW, ROW], [{**ROW, "MemberId": 8}], [{**ROW, "House": "Commons"}],
                            [{**ROW, "SittingDate": "2025-09-20"}], [{**ROW, "ContributionTextFull": ""}]):
            with self.subTest(alternative=alternative):
                result, _ = await self.lookup([[ROW], alternative])
                self.assertIsNone(result)

    async def test_single_fragment_cannot_trigger_a_lookup(self):
        self.assertEqual(await self.lookup([], "I agree with my colleague."), (None, []))

    async def test_directory_uses_the_chamber_and_name_on_the_sitting_date(self):
        def respond(req):
            if req.url.path.endswith("/Search"):
                return httpx.Response(200, json={"totalResults": 1, "items": [{"value": {"id": 8}}]})
            return httpx.Response(200, json=[{"value": {"id": 8, "nameHistory": [
                {"startDate": "2012-01-01", "endDate": "2024-05-30", "nameDisplayAs": "Theresa May"},
                {"startDate": "2024-08-21", "nameDisplayAs": "Baroness May of Maidenhead"}],
                "houseMembershipHistory": [
                    {"house": 1, "membershipStartDate": "1997-05-01", "membershipEndDate": "2024-05-30"},
                    {"house": 2, "membershipStartDate": "2024-08-21"}]}}])

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            when = date(2022, 2, 24)
            member = await identity.directory_candidate(client, "Theresa May", when, "Commons")
            self.assertEqual(member["member_id"], 8)
            self.assertIsNone(await identity.directory_candidate(client, "Theresa May", when, "Lords"))
            self.assertIsNone(await identity.directory_candidate(client, "Baroness May of Maidenhead", when, "Commons"))
