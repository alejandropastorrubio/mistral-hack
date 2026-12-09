"""Lords amendment papers (PR 3, plan 1.3/2.3): explicit, verified paper membership for mid-stage replays.

Offline against two trimmed real papers of Bill 4125 (`bills_paper_67195_report_trimmed.pdf`, the Report marshalled
list of 2026-07-09 with amendments 17-19; `bills_paper_67214_report_supplementary_trimmed.pdf`, amendment 39A of
2026-07-10). The Lords Report stage sat once, on 2026-07-13.
"""

from __future__ import annotations

import threading
import unittest

from despatch.factcheck.asof import AsOf
from despatch.factcheck.statute import bill_evidence, bills, index, papers, preload
from despatch.factcheck.statute.http import USER_AGENT
from despatch.factcheck.statute_fixtures import (
    BILL_TITLE, Router, amendment_detail, bill_routes, fixture, fixture_json, reset_state)
from despatch.live.sessions import SessionConfig

REPORT = 20891
REPORT_PAPER = "/api/v1/Publications/67195/Documents/8592/Download"
SUPPLEMENTARY_PAPER = "/api/v1/Publications/67214/Documents/8596/Download"
PDF = "application/pdf"
HL1 = "Lords|2026-05-14|hl bill 1|as introduced"
QUOTE = "Clause 1 of this Bill lets the Secretary of State make regulations."
# The real wording of amendment 17 (10036632) and 39A (10037046), probed 2026-12-09
TEXT_17 = "Clause 1, page 3, line 1, leave out subsection (7)"
TEXT_39A = "Clause 6, page 6, line 17, leave out “or could be used”"


def sitting(sid: str, day: str) -> SessionConfig:
    return SessionConfig(id=sid, title="Bill debate", house="House of Lords", date=day, clip_start_utc=f"{day}T10:00:00Z",
                         video="x.mp4", parliamentlive_event=None, chair="", government_parties=(),
                         briefing=f"Debate on the {BILL_TITLE}.")


def paper(name: str = "bills_paper_67195_report_trimmed.pdf") -> papers.Paper:
    found = papers.parse(fixture(name), threading.Event())
    assert found is not None
    return found


def supplementary_pub() -> dict:
    """Publication 67214 as the Bills API lists it (probed 2026-12-09)."""
    return {"id": 67214, "house": "Lords", "displayDate": "2026-07-10T00:00:00",
            "title": "HL Bill 1–R–I(a) Amendment for Report (Supplementary to the Marshalled List)",
            "publicationType": {"id": 7}, "links": [],
            "files": [{"id": 8596, "filename": "5902001—R—I(a).pdf", "contentType": "application/pdf",
                       "contentLength": 93416, "downloadUrl": SUPPLEMENTARY_PAPER}]}


def routes(*, report: bytes | None = None, details: dict | None = None, amendments: dict | None = None,
           publications: list[dict] | None = None) -> dict:
    found = bill_routes(details={10036632: amendment_detail(10036632, REPORT, number="17", decision="NotMoved",
                                                            text=TEXT_17), **(details or {})},
                        amendments=amendments, publications=publications)
    found[REPORT_PAPER] = (200, PDF, report if report is not None else fixture("bills_paper_67195_report_trimmed.pdf"))
    found[SUPPLEMENTARY_PAPER] = (200, PDF, fixture("bills_paper_67214_report_supplementary_trimmed.pdf"))
    return found


def stored(amendment_id: str) -> list[dict]:
    return index.read(lambda conn: [dict(row) for row in conn.execute(
        "SELECT * FROM amendment WHERE amendment_id=? ORDER BY observed_as_of", (amendment_id,))], [])


class PaperParserTests(unittest.TestCase):
    def test_the_real_report_papers_parse_to_numbered_entries_with_their_own_context(self):
        found = paper()
        self.assertEqual((found.print_number, found.stage, found.printed_date), ("hl bill 1", "report", "2026-07-09"))
        self.assertEqual(bills.normalize_title(found.title), bills.normalize_title(BILL_TITLE))
        self.assertEqual(sorted(found.entries), ["1", "17", "18", "19"])
        self.assertEqual(found.entries["18"][0].location, (1, 3, 4))
        supplementary = paper("bills_paper_67214_report_supplementary_trimmed.pdf")
        self.assertEqual((supplementary.printed_date, sorted(supplementary.entries)), ("2026-07-10", ["39A"]))

    def test_membership_needs_number_location_print_stage_and_the_whole_wording(self):
        report = paper()
        text_18 = bills.printed_text(fixture_json("bills_amendment_10036750.json"))
        ok = {"number": "18", "text": text_18, "where": (1, 3, 4), "print_number": "hl bill 1", "stage": "report"}
        self.assertTrue(papers.member(report, **ok))
        self.assertTrue(papers.member(report, **{**ok, "number": "17", "text": TEXT_17, "where": (1, 3, 1)}))
        self.assertTrue(papers.member(paper("bills_paper_67214_report_supplementary_trimmed.pdf"), number="39A",
                                      text=TEXT_39A, where=(6, 6, 17), print_number="hl bill 1", stage="report"))
        refused = {
            "a reused number with other wording": {"number": "17"},
            "the number without its letter suffix": {"number": "18A"},
            "another location": {"where": (1, 3, 5)},
            "another print": {"print_number": "hl bill 40"},
            "another stage": {"stage": "committee"},
            "a prefix of the wording": {"text": text_18[:60]},
            "longer wording": {"text": text_18 + " and (Consultation)"},
            "no number": {"number": None},
        }
        for reason, change in refused.items():
            with self.subTest(reason):
                self.assertFalse(papers.member(report, **{**ok, **change}))

    def test_a_short_phrase_never_proves_membership_even_when_everything_else_agrees(self):
        short = "Clause 1, page 2, line 4, leave out “or CMA”"   # amendment 7, as printed
        listed = papers.Paper("hl bill 1", "report", "2026-07-09", BILL_TITLE,
                              {"7": (papers.Entry("7", (1, 2, 4), papers.squash(short)),)})
        self.assertFalse(papers.member(listed, number="7", text=short, where=(1, 2, 4), print_number="hl bill 1",
                                       stage="report"))

    def test_a_number_printed_twice_in_one_paper_proves_nothing(self):
        entry = papers.Entry("17", (1, 3, 1), papers.squash(TEXT_17))
        twice = papers.Paper("hl bill 1", "report", "2026-07-09", BILL_TITLE, {"17": (entry, entry)})
        self.assertFalse(papers.member(twice, number="17", text=TEXT_17, where=(1, 3, 1), print_number="hl bill 1",
                                       stage="report"))

    def test_unsupported_or_unsafe_bytes_are_refused(self):
        with self.assertRaises(papers.PaperError):
            papers.parse(b"<html>challenge</html>", threading.Event())
        with self.assertRaises(papers.PaperError):
            papers.parse(b"%PDF-1.7" + b"0" * (papers.MAX_BYTES + 1), threading.Event())

    def test_selection_is_bounded_lords_pdf_only_and_never_reads_title_as_membership(self):
        stage_rows = fixture_json("bills_stages_4125.json")["items"]
        report = next(stage for stage in stage_rows if stage["id"] == REPORT)
        pubs = [bills.normalize_publication(pub) for pub in
                fixture_json("bills_publications_4125.json")["publications"] + [supplementary_pub()]]
        big = bills.normalize_publication({**supplementary_pub(), "id": 67215, "displayDate": "2026-07-11T00:00:00",
                                           "files": [{**supplementary_pub()["files"][0], "id": 1, "contentLength":
                                                      papers.MAX_BYTES + 1, "downloadUrl":
                                                      "/api/v1/Publications/67215/Documents/1/Download"}]})
        linked = bills.normalize_publication({**supplementary_pub(), "id": 67216, "displayDate": "2026-07-11T00:00:00",
                                              "files": [], "links": [{"url": "https://bills.parliament.uk/x.pdf"}]})
        picked = preload.paper_candidates(report, stage_rows, pubs + [big, linked], HL1, AsOf("2026-07-12", False,
                                                                                                "date"))
        self.assertEqual([item["pub"]["id"] for item in picked], [67214, 67195])   # newest first, at most two
        early = preload.paper_candidates(report, stage_rows, pubs, HL1, AsOf("2026-07-09", False, "date"))
        self.assertEqual([item["pub"]["id"] for item in early], [67195], "a paper dated after the replay is unread")
        commons = next(stage for stage in stage_rows if stage["id"] == 21255)
        self.assertFalse(preload.needs_paper_proof(commons, AsOf("2026-12-10", False, "date")))
        self.assertFalse(preload.needs_paper_proof(report, AsOf("2026-07-10", True, "date")), "live uses first_seen")
        self.assertFalse(preload.needs_paper_proof(report, AsOf("2026-07-13", False, "date")), "the stage has sat")
        self.assertTrue(preload.needs_paper_proof(report, AsOf("2026-07-12", False, "date")))


class PaperObservationTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def row(self, observed: str, text: str = TEXT_17, **extra) -> dict:
        return {"bill_id": "4125", "amendment_id": "10036632", "observed_as_of": observed, "stage_id": str(REPORT),
                "target_ref": "clause/1", "text": text, "number": "17", "house": "Lords", "stage_label": "Report stage",
                "stage_last_sitting": "2026-07-13", "print_group": HL1, "decision": "NotMoved", **extra}

    def test_proof_is_recorded_on_one_observation_only_and_never_after_its_sitting(self):
        index.store_amendments([self.row("2026-07-10"), self.row("2026-07-11")])
        self.assertEqual(index.record_paper_membership([{**self.row("2026-07-10"), "paper_date": "2026-07-09"}]), 1)
        self.assertEqual([row["paper_date"] for row in stored("10036632")], ["2026-07-09", ""])
        self.assertEqual(index.record_paper_membership([{**self.row("2026-07-11"), "paper_date": "2026-07-12"}]), 0,
                         "a paper dated after the observation's own sitting")
        self.assertEqual(index.record_paper_membership(
            [{**self.row("2026-07-11", text="Clause 1, page 3, line 1, leave out subsection (6)"),
              "paper_date": "2026-07-09"}]), 0, "verified against other wording than the stored observation")

    def test_a_refresh_keeps_the_proof_only_for_unchanged_wording(self):
        index.store_amendments([self.row("2026-07-10")])
        index.record_paper_membership([{**self.row("2026-07-10"), "paper_date": "2026-07-09"}])
        index.store_amendments([self.row("2026-07-10", decision="Withdrawn")])
        self.assertEqual(stored("10036632")[0]["paper_date"], "2026-07-09")
        index.store_amendments([self.row("2026-07-10", print_group="Lords|2026-07-13|hl bill 40|as amended on report")])
        self.assertEqual(stored("10036632")[0]["paper_date"], "", "another print: the proof does not carry over")

    def test_a_later_sittings_proof_is_not_admitted_for_an_earlier_replay(self):
        index.store_amendments([self.row("2026-07-12")])
        index.record_paper_membership([{**self.row("2026-07-12"), "paper_date": "2026-07-10"}])
        merged = index.merge_observations(stored("10036632"), "2026-07-09")
        self.assertFalse(index.amendment_admitted(merged, AsOf("2026-07-09", False, "date")))
        self.assertTrue(index.amendment_admitted(merged, AsOf("2026-07-10", False, "date")))


class PaperPreloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()
        papers.clear()

    async def preload(self, cfg, found: dict) -> Router:
        router = Router(found)
        async with router.client() as client:
            await preload.preload_session(cfg, None, client)
        return router

    def amendments(self, cfg, day: str) -> list[dict]:
        items = bill_evidence.bill_items({"id": "c", "session": cfg.id, "quote": QUOTE}, cfg, AsOf(day, False, "date"),
                                         jurisdiction="uk")
        # Report-stage amendments only (the Committee stage had finished: its amendments are admitted by its sittings)
        return [item for item in items if item["legal"]["legal_kind"] == "amendment"
                and f"/Stages/{REPORT}/" in item["url"]]

    def assert_honest(self, router: Router) -> None:
        self.assertEqual({request.url.host for request in router.requests}, {"bills-api.parliament.uk"})
        self.assertTrue(all(request.headers["user-agent"] == USER_AGENT for request in router.requests))

    async def test_a_replay_before_report_admits_only_the_amendments_its_marshalled_list_prints(self):
        cfg = sitting("report-eve", "2026-07-10")
        router = await self.preload(cfg, routes())
        self.assert_honest(router)
        self.assertEqual(router.paths.count(REPORT_PAPER), 1)
        self.assertNotIn("/api/v1/Publications/67283/Documents/8613/Download", router.paths)   # running list
        self.assertNotIn("/api/v1/Publications/67374/Documents/8647/Download", router.paths)   # after the replay
        self.assertEqual(stored("10036750")[0]["paper_date"], "2026-07-09")
        self.assertEqual(stored("10036632")[0]["paper_date"], "2026-07-09")
        # Amendment 2 (10036573) is listed in the paper with other wording than its (derived) API detail: unproven.
        self.assertEqual(stored("10036573")[0]["paper_date"], "")
        found = {item["legal"]["amendment_id"]: item for item in self.amendments(cfg, "2026-07-10")}
        self.assertEqual(set(found), {"10036750", "10036632"})
        self.assertEqual(found["10036750"]["date"], "2026-07-09")
        self.assertIsNone(found["10036750"]["legal"]["decision"], "decided at the 2026-07-13 sitting")
        self.assertIn("tabled; not decided by 2026-07-10", found["10036750"]["label"])

    async def test_without_a_verifiable_paper_a_mid_stage_replay_gets_no_amendments(self):
        cfg = sitting("report-eve", "2026-07-10")
        router = await self.preload(cfg, routes(report=b"%PDF-1.7 truncated"))
        self.assertEqual(router.paths.count(REPORT_PAPER), 1)
        self.assertEqual([row["paper_date"] for row in stored("10036750")], [""])
        self.assertEqual(self.amendments(cfg, "2026-07-10"), [])

    async def test_a_paper_published_after_the_replay_is_never_read_or_used(self):
        cfg = sitting("report-early", "2026-07-08")
        router = await self.preload(cfg, routes())
        self.assertNotIn(REPORT_PAPER, router.paths)
        self.assertEqual(self.amendments(cfg, "2026-07-08"), [])

    async def test_a_reused_number_in_the_stage_listing_proves_nothing_for_it(self):
        listed = fixture_json("bills_amendments_4125_20891.json")["items"]
        twin = {**listed[17], "amendmentId": 20000018}   # a second "18" in the same stage
        cfg = sitting("report-eve", "2026-07-10")
        await self.preload(cfg, routes(amendments={REPORT: listed + [twin]}))
        self.assertEqual(stored("10036750")[0]["paper_date"], "")
        self.assertEqual(stored("10036632")[0]["paper_date"], "2026-07-09")

    async def test_a_refresh_keeps_the_proof_and_reads_a_parsed_paper_once_per_process(self):
        cfg = sitting("report-eve", "2026-07-10")
        await self.preload(cfg, routes())
        router = await self.preload(cfg, routes())
        self.assertNotIn(REPORT_PAPER, router.paths, "parsed once per process")
        papers.clear()
        router = await self.preload(cfg, routes(report=b"%PDF-1.7 truncated"))
        self.assertEqual(router.paths.count(REPORT_PAPER), 1)   # amendment 2 is still unproven: one more try
        self.assertEqual(stored("10036750")[0]["paper_date"], "2026-07-09", "the verified proof is kept")
        self.assertEqual({item["legal"]["amendment_id"] for item in self.amendments(cfg, "2026-07-10")},
                         {"10036750", "10036632"})

    async def test_the_supplementary_paper_is_read_first_and_a_commons_link_only_paper_never(self):
        pubs = fixture_json("bills_publications_4125.json")["publications"] + [supplementary_pub()]
        cfg = sitting("report-eve2", "2026-07-11")
        router = await self.preload(cfg, routes(publications=pubs))
        self.assert_honest(router)
        downloads = [path for path in router.paths if path.startswith("/api/v1/Publications/")]
        papers_read = [path for path in downloads if path in {REPORT_PAPER, SUPPLEMENTARY_PAPER}]
        self.assertEqual(papers_read, [SUPPLEMENTARY_PAPER, REPORT_PAPER])
        self.assertEqual(stored("10036750")[0]["paper_date"], "2026-07-09")


if __name__ == "__main__":
    unittest.main()
