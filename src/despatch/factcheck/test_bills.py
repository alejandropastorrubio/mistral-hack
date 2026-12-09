"""Bills API connector and pre-sitting preload (PR 3), offline against pinned probe fixtures."""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from despatch.factcheck import statute
from despatch.factcheck.asof import AsOf
from despatch.factcheck.statute import bill_evidence, bills, index, preload
from despatch.factcheck.statute.http import USER_AGENT
from despatch.factcheck.statute_fixtures import (
    BILL_ID, BILL_TITLE, JSON, Router, bill_routes, fixture, fixture_json, paged, reset_state)
from despatch.live.sessions import SessionConfig

CHALLENGED = {"publications.parliament.uk", "bills.parliament.uk"}


def sitting(sid: str, date: str, house: str = "House of Lords", *, live: bool = False, briefing: str | None = None,
            **extra) -> SessionConfig:
    return SessionConfig(id=sid, title="Bill debate", house=house, date=date, clip_start_utc=f"{date}T10:00:00Z",
                         video="x.mp4", parliamentlive_event=None, chair="", government_parties=(),
                         briefing=briefing if briefing is not None else f"Debate on the {BILL_TITLE}.", live=live,
                         **extra)


def stages() -> list[dict]:
    return fixture_json("bills_stages_4125.json")["items"]


def publications() -> list[dict]:
    return [bills.normalize_publication(pub) for pub in fixture_json("bills_publications_4125.json")["publications"]]


class PureHelperTests(unittest.TestCase):
    def test_print_is_type_5_only_and_amendment_papers_are_not_prints(self):
        pubs = {pub["id"]: pub for pub in publications()}
        self.assertTrue(bills.is_print(pubs[67252]))
        self.assertFalse(bills.is_print(pubs[67374]))   # type 7 marshalled list
        self.assertFalse(bills.is_print(pubs[68219]))   # written evidence

    def test_only_api_host_files_of_the_same_publication_are_downloadable(self):
        pubs = {pub["id"]: pub for pub in publications()}
        self.assertEqual([file["id"] for file in bills.downloadable(pubs[67252])], [8605, 8625, 8626])
        self.assertEqual(bills.downloadable(pubs[68175]), [])   # Commons: links only
        self.assertEqual(bills.pick_file(bills.downloadable(pubs[67252]))["id"], 8626)  # XML first
        forged = {**pubs[67252], "files": [{"id": 1, "filename": "x.xml",
                                            "downloadUrl": "https://publications.parliament.uk/x.xml"},
                                           {"id": 2, "filename": "y.xml",
                                            "downloadUrl": "/api/v1/Publications/1/Documents/2/Download"}]}
        self.assertEqual(bills.downloadable(forged), [])

    def test_history_uses_sittings_up_to_as_of_never_current_stage(self):
        info = fixture_json("bills_bill_4125.json")
        self.assertEqual(bills.stage_at(stages(), "2026-07-20"), ("Lords", "3rd reading"))
        self.assertEqual(bills.stage_at(stages(), "2026-06-17"), ("Lords", "Committee stage"))
        self.assertEqual(bills.houses_at(info, stages(), "2026-08-01"), {"Lords"})
        self.assertEqual(bills.houses_at(info, stages(), "2026-09-09"), {"Lords", "Commons"})
        unknown = [{"id": 1, "house": "Lords", "stageSittings": [{"date": None}, {"date": "garbage"}]},
                   {"id": 2, "house": "Unassigned", "stageSittings": [{"date": "2026-01-01"}]}]
        self.assertEqual(bills.known_stages(unknown), [])

    def test_stage_print_group_and_decision_sitting(self):
        by_id = {stage["id"]: stage for stage in stages()}
        pubs = publications()
        self.assertEqual(bills.stage_print_group(by_id[20891], pubs),   # Report: tabled on HL Bill 1
                         "Lords|2026-05-14|hl bill 1|as introduced")
        self.assertEqual(bills.stage_print_group(by_id[21054], pubs),   # 3R: on HL Bill 40
                         "Lords|2026-07-13|hl bill 40|as amended on report")
        # Commons Report (2026-12-16): Bill 160 "as introduced" and "as amended in Public Bill Committee" are both
        # dated 2026-10-20 in the real feed: two prints on one day are never chosen between by date.
        self.assertIsNone(bills.stage_print_group(by_id[21255], pubs))
        self.assertEqual(bills.stage_print_group(by_id[20743], pubs), None)
        self.assertEqual(bills.decision_sitting(by_id[20891]), "2026-07-13")
        self.assertEqual(bills.decision_sitting(by_id[20758]), "")   # two sittings: unknown, never guessed

    def test_print_groups_use_the_official_number_and_version_never_the_day_alone(self):
        pubs = {pub["id"]: pub for pub in publications()}
        self.assertEqual(bills.group_key(pubs[67415]), bills.group_key(pubs[67417]), "pdf and xml of Bill 132")
        self.assertNotEqual(bills.group_key(pubs[68175]), bills.group_key(pubs[68180]), "same day, another version")
        self.assertEqual(bills.print_identity("HL Bill 40 (as amended on Report)"), ("hl bill 40", "as amended on report"))
        self.assertEqual(bills.print_identity("Bill 160 2026-27 (as introduced) - xml download"),
                         ("bill 160", "as introduced"))
        untitled = {**pubs[67252], "title": "Print"}
        self.assertTrue(bills.group_key(untitled).endswith("|pub-67252"), "no number: a group of its own")

    def test_decisions_keep_raw_undecided_values_and_readable_labels(self):
        self.assertEqual(bills.decision_label("Agreed"), "agreed to")
        self.assertEqual(bills.decision_label("NotMoved"), "not moved")
        for raw in ("NoDecision", "QuestionProposed", "", None, "SomethingNew"):
            self.assertIsNone(bills.decision_label(raw))
        row = {"decision": "QuestionProposed", "decision_sitting_date": "2026-07-13"}
        self.assertFalse(index.decision_visible(row, AsOf("2026-07-20", False, "date")))
        self.assertTrue(index.decision_visible({**row, "decision": "Withdrawn"}, AsOf("2026-07-20", False, "date")))
        self.assertFalse(index.decision_visible({**row, "decision": "Withdrawn"}, AsOf("2026-07-13", False, "date")),
                         "a same-day decision never precedes the claim")

    def test_titles_match_exactly_after_legitimate_prefixes_and_suffixes_only(self):
        self.assertEqual(bills.normalize_title("Debate on the Civil Aviation Bill [HL]: Second Reading"),
                         "civil aviation bill")
        self.assertEqual(bills.normalize_title("Third reading of the Civil Aviation Bill"), "civil aviation bill")
        self.assertNotEqual(bills.normalize_title("Regional Civil Aviation Bill"), "civil aviation bill",
                            "leading words of a title are never dropped")
        found = fixture_json("bills_search_two_matches.json")["items"]
        lords = bills.exact_matches(found, BILL_TITLE, originating="Lords")
        self.assertEqual([item["billId"] for item in lords], [4125])

    def test_amendment_target_and_text(self):
        items = fixture_json("bills_amendments_4125_20891.json")["items"]
        targets = {item["amendmentId"]: bills.amendment_target(item) for item in items}
        self.assertEqual(targets[10036750], "clause/1")
        self.assertIsNone(targets[10036627])   # new clause: no printed text to attach to
        self.assertIsNone(targets[10036964])   # no clause number
        self.assertTrue(all(item["id"] == 0 for item in items))
        text = bills.amendment_text(fixture_json("bills_amendment_10036750.json"))
        self.assertTrue(text)
        self.assertNotIn("<", text)

    def test_exact_title_match_ignores_hl_marker_and_case(self):
        found = fixture_json("bills_search_civil_aviation.json")["items"]
        self.assertEqual([item["billId"] for item in bills.exact_matches(found, "civil aviation (consumer protection "
                                                                                  "and regulatory reform) bill")], [4125])


class PreloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()

    async def run_preload(self, cfg, routes=None, **kwargs):
        router = Router(routes or bill_routes())
        async with router.client() as client:
            status = await preload.preload_session(cfg, None, client, **kwargs)
        return status, router

    def assert_honest(self, router):
        hosts = {request.url.host for request in router.requests}
        self.assertEqual(hosts, {"bills-api.parliament.uk"})
        self.assertFalse(hosts & CHALLENGED)
        self.assertTrue(all(request.headers["user-agent"] == USER_AGENT for request in router.requests))
        self.assertFalse(any(request.url.path.endswith("/Amendments/0") for request in router.requests))

    async def test_lords_sitting_indexes_the_latest_admissible_print_and_raw_amendments(self):
        cfg = sitting("lords-3r", "2026-07-20")
        status, router = await self.run_preload(cfg)
        self.assert_honest(router)
        self.assertEqual(status["state"], "done")
        self.assertEqual([item["bill_id"] for item in status["resolved"]], ["4125"])
        self.assertEqual(status["resolved"][0]["house"], "Lords")
        self.assertEqual(status["resolved"][0]["stage"], "3rd reading")   # history, not today's currentStage
        rows = index.session_bills(cfg.id)
        self.assertEqual(rows[0]["print_id"], "api:4125:67252:8626")
        self.assertEqual(rows[0]["source"], "auto")
        # Amendment details are addressed by amendmentId; raw observations keep their decision unstripped.
        detail_paths = [r.url.path for r in router.requests if "/Amendments/" in r.url.path]
        self.assertIn("/api/v1/Bills/4125/Stages/20891/Amendments/10036750", detail_paths)
        stored = index.read(lambda conn: [dict(row) for row in conn.execute(
            "SELECT * FROM amendment WHERE amendment_id='10036750'")], [])
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["decision"], "Agreed")
        self.assertEqual(stored[0]["decision_sitting_date"], "2026-07-13")
        self.assertEqual(stored[0]["print_group"], "Lords|2026-05-14|hl bill 1|as introduced")
        self.assertEqual(stored[0]["observed_as_of"], "2026-07-20")

    async def test_commons_print_behind_a_challenge_is_needs_upload_and_never_fetched(self):
        cfg = sitting("commons-2r", "2026-09-09", "House of Commons")
        status, router = await self.run_preload(cfg)
        self.assert_honest(router)
        self.assertEqual(status["resolved"], [])
        self.assertEqual(len(status["needs_upload"]), 1)
        needed = status["needs_upload"][0]
        self.assertTrue(needed["url"].startswith("https://publications.parliament.uk/"))
        self.assertEqual((needed["publication_id"], needed["house"], needed["display_date"]),
                         ("67415", "Commons", "2026-07-21"))
        # Only the Lords print (served by the API host) is downloaded; the Commons one never is.
        self.assertEqual({r.url.path for r in router.requests if "Download" in r.url.path},
                         {"/api/v1/Publications/67252/Documents/8626/Download"})
        claim = {"id": "c", "session": cfg.id, "quote": f"Clause 7 of the {BILL_TITLE} sets up a review."}
        self.assertEqual(bill_evidence.bill_items(claim, cfg, AsOf("2026-09-09", False, "date"),
                                                  jurisdiction="uk"), [])

    async def test_ambiguous_title_stays_unresolved(self):
        routes = bill_routes()
        found = fixture_json("bills_search_two_matches.json")
        for item in found["items"]:
            if item["billId"] == 4999:
                item["originatingHouse"] = "Lords"   # two Lords Bills with one short title: never guessed
        routes["/api/v1/Bills"] = (200, JSON, json.dumps(found).encode())
        routes["/api/v1/Bills/4999/Stages"] = paged(stages())
        status, router = await self.run_preload(sitting("lords-amb", "2026-07-20"), routes)
        self.assert_honest(router)
        self.assertEqual(status["resolved"], [])
        self.assertEqual(status["unresolved"][0]["reason"], "unresolved")
        self.assertEqual(index.session_bills("lords-amb")[0]["detail"]["reason"], "ambiguous")

    async def test_originating_house_from_the_hl_marker_excludes_a_same_titled_commons_bill(self):
        routes = bill_routes()
        routes["/api/v1/Bills"] = (200, JSON, fixture("bills_search_two_matches.json"))
        routes["/api/v1/Bills/4999/Stages"] = paged(stages())
        status, router = await self.run_preload(sitting("lords-hl", "2026-07-20"), routes)
        self.assertEqual([item["bill_id"] for item in status["resolved"]], ["4125"])
        self.assertFalse(any("/Bills/4999" in r.url.path for r in router.requests))

    async def test_bill_not_yet_in_the_sitting_house_is_not_matched(self):
        # On 2026-08-01 the Bill had sat only in the Lords: a Commons sitting does not match it.
        status, _ = await self.run_preload(sitting("commons-early", "2026-08-01", "House of Commons"))
        self.assertEqual(status["resolved"], [])
        self.assertEqual(len(status["unresolved"]), 1)

    async def test_no_sources_no_writes(self):
        cfg = sitting("nothing", "2026-07-20", briefing="Questions to the Prime Minister.")
        status, router = await self.run_preload(cfg)
        self.assertEqual(router.requests, [])
        self.assertFalse(index.exists())
        self.assertEqual(status["state"], "idle")

    async def test_manual_binding_by_id_skips_search(self):
        cfg = sitting("manual-id", "2026-07-20", briefing="",
                      bills=({"jurisdiction": "uk", "bill_id": "4125", "title": "Civil Aviation Bill"},))
        status, router = await self.run_preload(cfg)
        self.assertFalse(any(request.url.path == "/api/v1/Bills" for request in router.requests))
        self.assertEqual(status["resolved"][0]["source"], "manual")

    async def test_replay_and_live_print_admission_differ_on_the_frbr_date(self):
        # HL Bill 40: displayDate 2026-07-13, AKN FRBR published 2026-07-14.
        replay = sitting("report-replay", "2026-07-13")
        claim = {"id": "c", "session": replay.id, "quote": "Clause 7 of this Bill only asks for a review."}
        during = "2026-07-13T15:00:00.000000+00:00"   # the warm-up ran while the live sitting was on
        with patch.object(index, "now_utc", return_value=during):
            await self.run_preload(replay)
            [older] = bill_evidence.bill_items(claim, replay, AsOf("2026-07-13", False, "date"), jurisdiction="uk")
            live = sitting("report-live", "2026-07-13", live=True)
            await self.run_preload(live)
            items = bill_evidence.bill_items(claim | {"session": live.id}, live, AsOf("2026-07-13", True, "date"),
                                             jurisdiction="uk")
        # Replay: HL Bill 40's own date (2026-07-14) is after the sitting, so the latest print actually admissible,
        # HL Bill 1, is the evidence; never HL Bill 40 before its date.
        self.assertEqual(older["legal"]["print_date"], "2026-05-14")
        self.assertEqual(older["legal"]["print_id"], "api:4125:66343:8253")
        self.assertEqual([item["legal"]["print_id"] for item in items], ["api:4125:67252:8626"],
                         "live: our own observation during the sitting counts")

    async def test_live_exception_never_admits_what_was_first_seen_after_the_sitting(self):
        # The same live sitting, but its first warm-up ran weeks later (today's clock): no observation grace.
        live = sitting("report-late", "2026-07-13", live=True)
        await self.run_preload(live)
        claim = {"id": "c", "session": live.id, "quote": "Clause 7 of this Bill only asks for a review."}
        items = bill_evidence.bill_items(claim, live, AsOf("2026-07-13", True, "date"), jurisdiction="uk")
        self.assertEqual([item["legal"]["print_id"] for item in items], ["api:4125:66343:8253"],
                         "HL Bill 40, first seen weeks after the sitting, is never admitted by observation")
        row = {"source": "api", "format": "", "display_date": "2026-07-14", "first_seen_utc": "2026-07-13T22:30:00+00:00"}
        as_of = AsOf("2026-07-13", True, "date")
        # 23:30 London on the sitting day is within it; 00:30 the next day (23:30 UTC) is not.
        bound = index.sitting_end_utc(as_of, "Europe/London", now="2026-08-30T10:00:00.000000+00:00")
        self.assertEqual(bound[:19], "2026-07-13T23:00:00")
        self.assertTrue(index.print_admitted(row, as_of, session="s", bound=bound))
        self.assertFalse(index.print_admitted({**row, "first_seen_utc": "2026-07-13T23:30:00+00:00"}, as_of,
                                              session="s", bound=bound))
        self.assertFalse(index.print_admitted({**row, "display_date": "2026-07-15"}, as_of, session="s", bound=bound),
                         "at most one day ahead")
        amendment = {"first_seen_utc": "2026-08-01T10:00:00+00:00", "stage_last_sitting": "2026-07-20"}
        self.assertFalse(index.amendment_admitted(amendment, as_of, bound=bound))

    async def test_preload_budget_leaves_a_partial_index_and_releases_the_lease(self):
        routes = bill_routes()
        slow = routes[f"/api/v1/Bills/{BILL_ID}/Publications"]

        async def stall(request):
            await asyncio.sleep(5)
            return httpx.Response(*slow[:1], headers={"content-type": slow[1]}, content=slow[2])

        class Slow(Router):
            async def handle(self, request):
                self.requests.append(request)
                if request.url.path.endswith("/Publications"):
                    return await stall(request)
                return Router.__call__(self, request)

        router = Slow(routes)
        cfg = sitting("budget", "2026-07-20")
        async with httpx.AsyncClient(transport=httpx.MockTransport(router.handle)) as client:
            status = await preload.preload_session(cfg, None, client, budget_s=0.3)
        self.assertEqual(status["state"], "partial")
        self.assertEqual(index.lease(cfg.id)["state"], "partial")
        self.assertTrue(index.acquire_lease(cfg.id, "next-owner"), "a finished preload never blocks a restart")

    async def test_claim_path_never_waits_for_the_title_search_it_schedules(self):
        cfg = sitting("claim-path", "2026-07-20")
        release = asyncio.Event()
        routes = bill_routes()
        search = routes["/api/v1/Bills"]

        class Gated(Router):
            async def handle(self, request):
                self.requests.append(request)
                if request.url.path == "/api/v1/Bills":
                    await release.wait()   # the 8-14 s live search, held open
                    return httpx.Response(200, headers={"content-type": search[1]}, content=search[2])
                return Router.__call__(self, request)

        router = Gated(routes)
        claim = {"id": "c", "session": cfg.id, "quote": f"Clause 7 of the {BILL_TITLE} asks for a review."}
        with patch.object(preload, "ENABLED", True):
            async with httpx.AsyncClient(transport=httpx.MockTransport(router.handle)) as client:
                found = await asyncio.wait_for(statute.legal_evidence(client, claim, cfg,
                                                                      AsOf("2026-07-20", False, "date")), 2)
                self.assertEqual(found, [], "the claim returns while the warm-up's search is still pending")
                [task] = list(preload._tasks)
                self.assertFalse(task.done())
                release.set()
                await task
                again = await statute.legal_evidence(client, claim, cfg, AsOf("2026-07-20", False, "date"))
        self.assertEqual([item["legal"]["ref"] for item in again], ["clause/7"], "title-only: resolved by the warm-up")
        self.assertEqual(sum(1 for r in router.requests if r.url.path == "/api/v1/Bills"), 1)

    async def test_ensure_resolves_a_manual_id_in_the_background(self):
        cfg = sitting("ensure", "2026-07-20", briefing="", bills=({"bill_id": "4125", "title": BILL_TITLE},))
        router = Router(bill_routes())
        claim = {"id": "c", "session": cfg.id, "quote": "Clause 7 of this Bill only asks for a review."}
        with patch.object(preload, "ENABLED", True):
            async with router.client() as client:
                first = await statute.legal_evidence(client, claim, cfg, AsOf("2026-07-20", False, "date"))
                self.assertEqual(first, [], "the claim never waits for the warm-up")
                await asyncio.gather(*list(preload._tasks))
                second = await statute.legal_evidence(client, claim, cfg, AsOf("2026-07-20", False, "date"))
        self.assertEqual([item["legal"]["ref"] for item in second], ["clause/7"])
        self.assertFalse(any(request.url.path == "/api/v1/Bills" for request in router.requests))


class LabelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()

    async def test_labels_use_the_print_and_the_sitting_never_todays_bill_state(self):
        cfg = sitting("labels", "2026-07-20")
        router = Router(bill_routes())
        async with router.client() as client:
            await preload.preload_session(cfg, None, client)
        claim = {"id": "c", "session": cfg.id, "quote": "Clause 7 of the Civil Aviation (Consumer Protection and "
                                                        "Regulatory Reform) Bill only asks for a review."}
        items = bill_evidence.bill_items(claim, cfg, AsOf("2026-07-20", False, "date"), jurisdiction="uk")
        self.assertEqual(items[0]["label"], f"{BILL_TITLE}, Clause 7 (as printed 2026-07-13)")
        info = fixture_json("bills_bill_4125.json")
        for item in items:
            self.assertNotIn(info["currentHouse"], item["label"])
            self.assertNotIn(json.dumps(info["currentStage"])[:20], item["label"])
            self.assertEqual(item["legal"]["legal_kind"], "bill")
            self.assertEqual(item["legal"]["legal_status"], "printed")
            self.assertEqual(item["source_type"], "official")



class AknTests(unittest.TestCase):
    """UK Akoma Ntoso Bill prints: what is a clause, what is not, and the print's own date."""

    def setUp(self):
        self.raw = fixture("akn_bill_4125_hl40_trimmed.xml")

    def variant(self, old: bytes, new: bytes) -> bytes:
        self.assertIn(old, self.raw)
        return self.raw.replace(old, new)

    def test_clauses_and_schedule_paragraphs_with_quoted_amendments_kept_inline(self):
        from despatch.factcheck.statute import akn

        found = akn.extract(self.raw)
        self.assertEqual([item.ref for item in found.provisions],
                         ["clause/1", "clause/7", "clause/11", "schedule/1/paragraph/1", "schedule/1/paragraph/2"])
        clause11 = next(item for item in found.provisions if item.ref == "clause/11")
        self.assertIn("“34A Allocation of slots", clause11.text)   # the inserted section stays in its parent
        self.assertNotIn("clause/34A", [item.ref for item in found.provisions])
        schedule = next(item for item in found.provisions if item.ref == "schedule/1/paragraph/2")
        self.assertIn("for “on the CMA” substitute", schedule.text)
        self.assertEqual(found.frbr_date, "2026-07-14")              # "published", never the 9999 draft date
        self.assertEqual(found.title, BILL_TITLE)

    def test_print_date_fails_closed(self):
        from despatch.factcheck.statute import akn

        published = b'date="2026-07-14T14:48:50Z" name="published"'
        cases = {
            "absent": self.raw.replace(published, b'date="2026-07-14T14:48:50Z" name="other"'),
            "naive": self.raw.replace(published, b'date="2026-07-14T14:48:50" name="published"'),
            "unparseable": self.raw.replace(published, b'date="soon" name="published"'),
        }
        for reason, raw in cases.items():
            with self.subTest(reason=reason):
                found = akn.extract(raw)
                self.assertIsNone(found.frbr_date)
                self.assertEqual(found.frbr_reason, reason)
        first = self.raw.index(published)
        inconsistent = self.raw[:first] + b'date="2026-07-20T09:00:00Z" name="published"' + self.raw[first + len(published):]
        found = akn.extract(inconsistent)
        self.assertEqual((found.frbr_date, found.frbr_reason), (None, "inconsistent"))
        late_evening = self.raw.replace(published, b'date="2026-07-13T23:30:00Z" name="published"')
        self.assertEqual(akn.extract(late_evening).frbr_date, "2026-07-14", "the London calendar day (BST)")

    def test_unsafe_or_foreign_xml_is_refused(self):
        from despatch.factcheck.statute import akn, xmlsafe

        doctype = self.variant(b"<?xml version='1.0' encoding='utf-8'?>",
                               b"<?xml version='1.0'?><!DOCTYPE a [<!ENTITY x 'y'>]>")
        utf16 = "﻿".encode("utf-16-le") + self.raw.decode("utf-8").replace("utf-8", "utf-16").encode("utf-16-le")
        for raw in (doctype, utf16):
            with self.assertRaises((xmlsafe.UnsafeXML, akn.AknError)):
                akn.extract(raw)
        with self.assertRaises(akn.AknError):
            akn.extract(b"<?xml version='1.0'?><akomaNtoso xmlns='http://docs.oasis-open.org/legaldocml/ns/akn/3.0'>"
                        b"<act><body/></act></akomaNtoso>")
        with self.assertRaises((xmlsafe.UnsafeXML, akn.AknError)):
            akn.extract(self.raw, max_bytes=1000)

    def test_a_long_clause_is_sliced_with_its_cited_subsection_first(self):
        from despatch.factcheck import statute
        from despatch.factcheck.asof import AsOf
        from despatch.factcheck.statute import bill_evidence

        text = "\n".join(f"({n}) " + "The Secretary of State may make provision. " * 40 for n in range(1, 13))
        provision = {"ref": "clause/12", "heading": "Long clause", "text": text, "url": "https://x.gov.uk/b#clause-12",
                     "publisher": "UK Parliament Bills", "ord": 1}
        chosen = {"bill_key": "bill:uk:4125", "print_id": "api:x", "source": "api", "display_date": "2026-07-13",
                  "title": BILL_TITLE, "jurisdiction": "uk"}
        item = bill_evidence.clause_item(provision, chosen, AsOf("2026-07-20", False, "date"), subs=("11",), how="ref")
        self.assertGreater(len(item["text"]), statute.MAX_ITEM_CHARS)
        capped = statute.cap_items([item])
        self.assertTrue(all(len(piece["text"]) <= statute.MAX_ITEM_CHARS for piece in capped))
        self.assertIn("(11)", capped[0]["text"])
        self.assertTrue(capped[0]["url"].startswith("https://x.gov.uk/b#clause-12-slice-"))
        self.assertLessEqual(len(capped), statute.MAX_ITEMS)


if __name__ == "__main__":
    unittest.main()
