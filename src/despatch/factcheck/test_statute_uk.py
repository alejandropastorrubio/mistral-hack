"""legislation.gov.uk point-in-time provisions against pinned CLML captures (plan 1.3, 4.5)."""

import asyncio
import unittest
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from despatch.factcheck import statute
from despatch.factcheck.asof import AsOf
from despatch.factcheck.packs import ES, UK
from despatch.factcheck.statute import uk_legislation as U
from despatch.factcheck.statute import xmlsafe
from despatch.factcheck.statute.cite import CitationRef
from despatch.factcheck.statute.http import USER_AGENT
from despatch.factcheck.statute_fixtures import ATOM, HTML, XML, Router, fixture, reset_state

TODAY = date(2026, 12, 9)
OSA = ("ukpga", 2023, 50)
WTR = ("uksi", 1998, 1833)
COV = ("uksi", 2020, 350)
UNREVISED = ("uksi", 2010, 1226)
NOT_FOUND = (404, HTML, fixture("uk_not_found_404.html"))


def ref(*path, instrument="act", as_passed=False, title="Title"):
    return CitationRef("uk", instrument, title, None, None, tuple(path), " ".join(path), "quote", as_passed)


def fetch(routes, reference, key, as_of, title="Title"):
    router = Router(routes)

    async def scenario():
        async with router.client(headers={"User-Agent": "Arco/0.1"}) as client:
            return await U.fetch_provision(client, reference, key, title, as_of, today=TODAY)

    return asyncio.run(scenario()), router


def dated(key, segment, as_of):
    return f"/{key[0]}/{key[1]}/{key[2]}/{segment}/{as_of}/data.xml"


class PathTests(unittest.TestCase):
    def test_dated_paths_per_provision_kind(self):
        self.assertEqual(U.path_for(ref("section", "86", "1"), OSA, "2024-06-01", as_passed=False, today=TODAY),
                         "/ukpga/2023/50/section/86/2024-06-01/data.xml")
        self.assertEqual(U.path_for(ref("schedule", "1", "paragraph", "1"), OSA, "2024-06-01", as_passed=False, today=TODAY),
                         "/ukpga/2023/50/schedule/1/paragraph/1/2024-06-01/data.xml")
        self.assertEqual(U.path_for(ref("regulation", "13"), WTR, "2024-06-01", as_passed=False, today=TODAY),
                         "/uksi/1998/1833/regulation/13/2024-06-01/data.xml")
        self.assertEqual(U.path_for(ref("article", "3"), ("uksi", 1987, 764), "2024-06-01", as_passed=False, today=TODAY),
                         "/uksi/1987/764/article/3/2024-06-01/data.xml")

    def test_original_text_paths(self):
        self.assertEqual(U.path_for(ref("section", "86"), OSA, "2024-06-01", as_passed=True, today=TODAY),
                         "/ukpga/2023/50/section/86/enacted/data.xml")
        si = U.path_for(ref("regulation", "13"), WTR, "2024-06-01", as_passed=True, today=TODAY)
        self.assertEqual(si, "/uksi/1998/1833/regulation/13/made/data.xml")
        self.assertNotIn("enacted", si)

    def test_never_undated_whole_act_mismatched_or_future(self):
        cases = [
            (ref(), OSA, "2024-06-01"),                                 # no provision: never the whole Act
            (ref("section", "86"), OSA, None),                          # no date: never undated current text
            (ref("section", "86"), OSA, ""),
            (ref("section", "86"), OSA, "2024-13-01"),                  # validated before any request (500 HTML)
            (ref("section", "86"), OSA, "01/06/2024"),
            (ref("section", "86"), OSA, "2026-12-10"),                  # after today: would clamp to current text
            (ref("section", "86"), ("uksi", 2023, 50), "2024-06-01"),   # SIs have no sections
            (ref("regulation", "13"), OSA, "2024-06-01"),               # Acts have no regulations
            (ref("section", "86;drop"), OSA, "2024-06-01"),
            (ref("section", "86"), ("asp", 2023, 1), "2024-06-01"),
        ]
        for reference, key, as_of in cases:
            with self.subTest(path=reference.path, key=key, as_of=as_of):
                self.assertIsNone(U.path_for(reference, key, as_of, as_passed=False, today=TODAY))

    def test_rejected_paths_make_no_request(self):
        for as_of in ("2026-12-10", "2024-02-30", "yesterday"):
            with self.subTest(as_of=as_of):
                outcome, router = fetch({}, ref("section", "86"), OSA, as_of)
                self.assertEqual((outcome.kind, outcome.reason), ("skip", "no_path"))
                self.assertEqual(router.requests, [])
        outcome, router = fetch({}, ref(), OSA, "2024-06-01")
        self.assertEqual((outcome.kind, router.requests), ("skip", []))


class ActTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_section_as_at_date(self):
        path = dated(OSA, "section/86", "2024-06-01")
        outcome, router = fetch({path: (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))}, ref("section", "86", "1"),
                                OSA, "2024-06-01", "Online Safety Act 2023")
        self.assertEqual(outcome.kind, "ok")
        self.assertEqual(router.paths, [path])
        self.assertEqual(router.requests[0].headers["user-agent"], USER_AGENT)
        self.assertEqual(router.requests[0].headers["accept"], "application/xml")
        item = outcome.item
        self.assertEqual(item["url"], "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-06-01#section-86")
        self.assertEqual(item["label"], "Online Safety Act 2023, s. 86(1) (as at 2024-06-01)")
        self.assertEqual(item["publisher"], "legislation.gov.uk")
        self.assertEqual(item["source_type"], "official")
        self.assertTrue(item["text"].startswith("86 Threshold figure\n(1) OFCOM must carry out a consultation"))
        self.assertIn("\n(2) ", item["text"])
        legal = item["legal"]
        # Window from the section's own P1group (10.1.2024), never the Body window (2024-04-01) the request echoes.
        self.assertEqual(legal["valid_from"], "2024-01-10")
        self.assertIsNone(legal["valid_to"])
        self.assertEqual(item["date"], "2024-01-10")
        self.assertEqual(legal["legal_status"], "in_force")
        self.assertEqual(legal["legal_kind"], "statute")
        self.assertEqual(legal["version"], "point_in_time")
        self.assertEqual(legal["instrument_key"], "ukpga/2023/50")
        self.assertEqual(legal["provision"], "s. 86(1)")
        self.assertEqual(legal["extent"], "E+W+S+N.I.")
        self.assertFalse(legal["retrospective_effect"] or legal["unapplied_effects"] or legal["context_only"])

    def test_not_yet_in_window_is_absent(self):
        path = dated(OSA, "section/86", "2023-12-01")
        outcome, router = fetch({path: (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))}, ref("section", "86"), OSA, "2023-12-01")
        self.assertEqual((outcome.kind, outcome.reason), ("absent", "not_yet_in_window"))
        self.assertEqual(len(router.requests), 1)

    def test_404_is_absent_with_no_current_text_fallback(self):
        path = dated(OSA, "section/86", "2023-01-01")
        outcome, router = fetch({path: NOT_FOUND}, ref("section", "86"), OSA, "2023-01-01")
        self.assertEqual((outcome.kind, outcome.reason), ("absent", "not_found_on_as_of"))
        self.assertEqual(router.paths, [path])

    def test_unrecognised_404_and_500_are_skipped_without_retry(self):
        path = dated(OSA, "section/86", "2024-06-01")
        for reply, reason in (((404, HTML, b"<html>gone</html>"), "unexpected_404"),
                              ((500, HTML, fixture("uk_server_error_500.html")), "http_500"),
                              ((200, HTML, b"<html>challenge</html>"), "content_type")):
            reset_state()
            with self.subTest(reason=reason):
                outcome, router = fetch({path: reply}, ref("section", "86"), OSA, "2024-06-01")
                self.assertEqual((outcome.kind, outcome.reason), ("skip", reason))
                self.assertEqual(router.paths, [path])

    def test_enacted_text_uses_enactment_date(self):
        path = "/ukpga/2023/50/section/86/enacted/data.xml"
        outcome, _ = fetch({path: (200, XML, fixture("uk_osa_s86_enacted.xml"))}, ref("section", "86", as_passed=True),
                           OSA, "2024-06-01", "Online Safety Act 2023")
        self.assertEqual(outcome.kind, "ok")
        self.assertEqual(outcome.item["legal"]["version"], "enacted")
        self.assertEqual(outcome.item["legal"]["valid_from"], "2023-10-26")
        self.assertTrue(outcome.item["legal"]["as_passed"])
        self.assertIn("(as enacted)", outcome.item["label"])
        self.assertEqual(outcome.item["url"], "https://www.legislation.gov.uk/ukpga/2023/50/section/86/enacted#section-86")
        early, _ = fetch({path: (200, XML, fixture("uk_osa_s86_enacted.xml"))}, ref("section", "86", as_passed=True),
                         OSA, "2023-06-01")
        self.assertEqual((early.kind, early.reason), ("absent", "made_after_as_of"))

    def test_flags(self):
        path = dated(OSA, "section/86", "2024-06-01")
        expected = {
            "uk_osa_s86_prospective.xml": ("prospective", False, False),
            # Its unapplied effect is a prospective 2026 amendment: it cannot have changed the law on 2024-06-01.
            "uk_osa_s86_unapplied.xml": ("in_force", False, False),
            "uk_osa_s86_retrospective.xml": ("in_force", False, True),
        }
        for name, (status, unapplied, retro) in expected.items():
            reset_state()
            with self.subTest(fixture=name):
                outcome, _ = fetch({path: (200, XML, fixture(name))}, ref("section", "86"), OSA, "2024-06-01")
                legal = outcome.item["legal"]
                self.assertEqual((legal["legal_status"], legal["unapplied_effects"], legal["retrospective_effect"]),
                                 (status, unapplied, retro))
        outcome, _ = fetch({path: (200, XML, fixture("uk_osa_s86_prospective.xml"))}, ref("section", "86"), OSA, "2024-06-01")
        self.assertTrue(outcome.item["label"].endswith(", not yet in force"))

    def test_extent_alternatives_fail_closed(self):
        path = dated(OSA, "section/86", "2024-06-01")
        outcome, _ = fetch({path: (200, XML, fixture("uk_osa_s86_extent_alternatives.xml"))}, ref("section", "86"), OSA, "2024-06-01")
        self.assertEqual((outcome.kind, outcome.reason, outcome.item), ("skip", "extent_ambiguous", None))

    def test_retrospective_reasons(self):
        path = dated(OSA, "section/86", "2024-06-01")
        outcome, _ = fetch({path: (200, XML, fixture("uk_osa_s86_retrospective.xml"))}, ref("section", "86"), OSA, "2024-06-01")
        self.assertEqual(outcome.item["legal"]["retrospective_reasons"], ["citation_after_as_of"])

    def test_same_year_commentary_fails_closed_unless_publication_verified(self):
        path = dated(OSA, "section/86", "2024-06-01")
        routes = {path: (200, XML, fixture("uk_osa_s86_same_year.xml"))}
        outcome, _ = fetch(routes, ref("section", "86"), OSA, "2024-06-01")
        self.assertEqual(outcome.item["legal"]["retrospective_reasons"], ["citation_same_year_unverified"])
        # A date in force is never enough: only a verified PUBLICATION date on or before as_of clears it.
        U.VERIFIED_PUBLICATION[("uksi", 2024, 1420)] = "2024-07-01"
        outcome, _ = fetch(routes, ref("section", "86"), OSA, "2024-06-01")
        self.assertTrue(outcome.item["legal"]["retrospective_effect"])
        U.VERIFIED_PUBLICATION[("uksi", 2024, 1420)] = "2024-03-01"
        outcome, _ = fetch(routes, ref("section", "86"), OSA, "2024-06-01")
        self.assertFalse(outcome.item["legal"]["retrospective_effect"])


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_schedule_paragraph_window_with_and_without_p1group(self):
        path = dated(OSA, "schedule/1/paragraph/1", "2024-06-01")
        for name in ("uk_osa_sch1_p1_2024-06-01.xml", "uk_osa_sch1_p1_no_p1group.xml"):
            with self.subTest(fixture=name):
                outcome, _ = fetch({path: (200, XML, fixture(name))}, ref("schedule", "1", "paragraph", "1"), OSA,
                                   "2024-06-01", "Online Safety Act 2023")
                self.assertEqual(outcome.kind, "ok")
                # Never the document-level <Schedules> window (2024-01-31) echoed by the request.
                self.assertEqual(outcome.item["legal"]["valid_from"], "2023-10-26")
                self.assertEqual(outcome.item["url"],
                                 "https://www.legislation.gov.uk/ukpga/2023/50/schedule/1/paragraph/1/2024-06-01#schedule-1-paragraph-1")
                self.assertEqual(outcome.item["legal"]["provision"], "Sch. 1 para. 1")


def clml(body: str) -> bytes:
    return ('<Legislation xmlns="http://www.legislation.gov.uk/namespaces/legislation">'
            '<Primary><Body RestrictStartDate="2024-05-01">' + body + "</Body></Primary></Legislation>").encode()


P1 = '<P1 id="section-5"><Pnumber>5</Pnumber><P1para><Text>The Secretary of State must publish a report every year.</Text></P1para></P1>'


class ExtractTests(unittest.TestCase):
    def extract(self, body, as_of=date(2024, 6, 1)):
        root = xmlsafe.parse(clml(body))
        return U.extract(root, U.provision_for(ref("section", "5")), as_of, version="dated")

    def test_nearest_ancestor_window_from_pblock(self):
        outcome = self.extract('<Part RestrictStartDate="2010-01-01"><Pblock RestrictStartDate="2020-02-02">' + P1 + "</Pblock></Part>")
        self.assertEqual((outcome.kind, outcome.item["valid_from"]), ("ok", "2020-02-02"))

    def test_root_window_alone_never_establishes_validity(self):
        outcome = self.extract(P1)
        self.assertEqual((outcome.kind, outcome.reason), ("skip", "clml_shape"))

    def test_window_end_gates_and_is_never_shown(self):
        ended = self.extract('<P1group RestrictStartDate="2020-01-01" RestrictEndDate="2024-06-01">' + P1 + "</P1group>")
        self.assertEqual((ended.kind, ended.reason), ("absent", "window_ended"))
        open_window = self.extract('<P1group RestrictStartDate="2020-01-01" RestrictEndDate="2025-01-01">' + P1 + "</P1group>")
        self.assertEqual(open_window.kind, "ok")

    def test_bad_window_dates_skip(self):
        outcome = self.extract('<P1group RestrictStartDate="2020-02-30">' + P1 + "</P1group>")
        self.assertEqual((outcome.kind, outcome.reason), ("skip", "clml_dates"))

    def test_repealed_status_and_match_false(self):
        repealed = self.extract('<P1group RestrictStartDate="2020-01-01" Status="Repealed">' + P1 + "</P1group>")
        self.assertEqual(repealed.item["legal_status"], "repealed")
        unmatched = self.extract('<P1group RestrictStartDate="2020-01-01" Match="false">' + P1 + "</P1group>")
        self.assertTrue(unmatched.flags["unapplied_effects"])

    def test_commentary_dates_after_as_of(self):
        body = ('<P1group RestrictStartDate="2020-01-01"><P1 id="section-5"><Pnumber>5</Pnumber><P1para><Text>'
                '<CommentaryRef Ref="c1"/>The Secretary of State must publish a report every year.</Text></P1para></P1></P1group>'
                '</Body><Commentaries><Commentary id="c1" Type="F"><Para><Text>Words substituted (1.7.2024) by '
                '<Citation Class="UnitedKingdomPublicGeneralAct" Year="2023" Number="1" URI="http://www.legislation.gov.uk/id/ukpga/2023/1">'
                'Act</Citation></Text></Para></Commentary></Commentaries><Body>')
        outcome = self.extract(body)
        self.assertTrue(outcome.flags["retrospective_effect"])
        self.assertEqual(outcome.flags["retrospective_reasons"], ["effect_after_as_of"])

    def test_commentary_outside_scope_is_ignored(self):
        body = ('<P1group RestrictStartDate="2020-01-01">' + P1 + '</P1group></Body><Commentaries>'
                '<Commentary id="c9" Type="F"><Para><Text>(1.7.2030) <Citation Class="UnitedKingdomPublicGeneralAct" '
                'Year="2030" Number="1"/></Text></Para></Commentary></Commentaries><Body>')
        self.assertFalse(self.extract(body).flags["retrospective_effect"])


class StatutoryInstrumentTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_regulation_as_at_date(self):
        path = dated(WTR, "regulation/13", "2024-06-01")
        outcome, _ = fetch({path: (200, XML, fixture("uk_wtr_reg13_2024-06-01.xml"))}, ref("regulation", "13", instrument="si"),
                           WTR, "2024-06-01", "Working Time Regulations 1998")
        legal = outcome.item["legal"]
        self.assertEqual((legal["instrument"], legal["valid_from"], legal["legal_status"]), ("si", "2024-01-01", "in_force"))
        self.assertFalse(legal["retrospective_effect"])
        self.assertIn("(A1) This regulation applies to", outcome.item["text"])

    def test_dated_versions_return_historically_distinct_text(self):
        texts = {}
        for as_of, name in (("2020-01-01", "uk_wtr_reg13_2020-01-01.xml"), ("2024-06-01", "uk_wtr_reg13_2024-06-01.xml")):
            outcome, _ = fetch({dated(WTR, "regulation/13", as_of): (200, XML, fixture(name))},
                               ref("regulation", "13", instrument="si"), WTR, as_of)
            texts[as_of] = outcome.item["text"]
        self.assertNotIn("(A1)", texts["2020-01-01"])
        self.assertIn("(A1)", texts["2024-06-01"])

    def test_regulation_before_commencement_is_absent(self):
        outcome, _ = fetch({dated(WTR, "regulation/13", "1998-08-15"): (200, XML, fixture("uk_wtr_reg13_1998-08-15.xml"))},
                           ref("regulation", "13", instrument="si"), WTR, "1998-08-15")
        self.assertEqual((outcome.kind, outcome.reason), ("absent", "not_yet_in_window"))

    def test_revoked_regulation_is_labelled_repealed(self):
        outcome, _ = fetch({dated(COV, "regulation/6", "2020-08-01"): (200, XML, fixture("uk_cov_reg6_2020-08-01.xml"))},
                           ref("regulation", "6", instrument="si"), COV, "2020-08-01", "Coronavirus Regulations")
        self.assertEqual(outcome.item["legal"]["legal_status"], "repealed")
        self.assertTrue(outcome.item["label"].endswith(", repealed"))

    def test_unrevised_si_uses_verified_as_made_text_as_context_only(self):
        dated_path = dated(UNREVISED, "regulation/2", "2015-01-01")
        made_path = "/uksi/2010/1226/regulation/2/made/data.xml"
        outcome, router = fetch({dated_path: NOT_FOUND, made_path: (200, XML, fixture("uk_unrevised_reg2_made.xml"))},
                                ref("regulation", "2", instrument="si"), UNREVISED, "2015-01-01", "The 2010 Regulations")
        self.assertEqual(outcome.kind, "ok")
        self.assertEqual(router.paths, [dated_path, made_path])
        legal = outcome.item["legal"]
        self.assertTrue(legal["context_only"])
        self.assertEqual((legal["version"], legal["valid_from"]), ("made", "2010-04-08"))
        self.assertIn("as made; later amendments not shown", outcome.item["label"])
        self.assertEqual(outcome.item["url"], "https://www.legislation.gov.uk/uksi/2010/1226/regulation/2/made#regulation-2")

    def test_unrevised_si_made_after_as_of_is_absent(self):
        dated_path = dated(UNREVISED, "regulation/2", "2010-01-01")
        made_path = "/uksi/2010/1226/regulation/2/made/data.xml"
        outcome, _ = fetch({dated_path: NOT_FOUND, made_path: (200, XML, fixture("uk_unrevised_reg2_made.xml"))},
                           ref("regulation", "2", instrument="si"), UNREVISED, "2010-01-01")
        self.assertEqual((outcome.kind, outcome.reason), ("absent", "made_after_as_of"))

    def test_revised_si_404_never_falls_back_to_made(self):
        dated_path = dated(WTR, "regulation/13", "1998-07-01")
        made_path = "/uksi/1998/1833/regulation/13/made/data.xml"
        outcome, router = fetch({dated_path: NOT_FOUND, made_path: (200, XML, fixture("uk_wtr_reg13_made.xml"))},
                                ref("regulation", "13", instrument="si"), WTR, "1998-07-01")
        self.assertEqual((outcome.kind, outcome.reason, outcome.item), ("absent", "revised_si", None))
        self.assertEqual(router.paths, [dated_path, made_path])

    def test_unknown_revision_state_fails_closed(self):
        draft = fixture("uk_unrevised_reg2_made.xml").replace(b'DocumentStatus Value="final"', b'DocumentStatus Value="revised"')
        self.assertNotEqual(draft, fixture("uk_unrevised_reg2_made.xml"))
        dated_path = dated(UNREVISED, "regulation/2", "2015-01-01")
        outcome, _ = fetch({dated_path: NOT_FOUND, "/uksi/2010/1226/regulation/2/made/data.xml": (200, XML, draft)},
                           ref("regulation", "2", instrument="si"), UNREVISED, "2015-01-01")
        self.assertEqual((outcome.kind, outcome.reason), ("skip", "revision_state_unknown"))
        missing, router = fetch({dated_path: NOT_FOUND, "/uksi/2010/1226/regulation/2/made/data.xml": NOT_FOUND},
                                ref("regulation", "2", instrument="si"), UNREVISED, "2015-01-01")
        self.assertEqual((missing.kind, len(router.requests)), ("absent", 2))

    def test_explicit_as_made_claim_is_not_context_only(self):
        made_path = "/uksi/1998/1833/regulation/13/made/data.xml"
        outcome, router = fetch({made_path: (200, XML, fixture("uk_wtr_reg13_made.xml"))},
                                ref("regulation", "13", instrument="si", as_passed=True), WTR, "2024-06-01")
        self.assertEqual(router.paths, [made_path])
        self.assertFalse(outcome.item["legal"]["context_only"])
        self.assertEqual(outcome.item["legal"]["valid_from"], "1998-07-30")


class NotFoundPageTests(unittest.TestCase):
    def test_only_the_legislation_404_page_counts(self):
        page = fixture("uk_not_found_404.html")
        self.assertTrue(U.is_not_found_page(404, "text/html; charset=utf-8", page))
        self.assertFalse(U.is_not_found_page(200, "text/html", page))
        self.assertFalse(U.is_not_found_page(404, "application/xml", page))
        self.assertFalse(U.is_not_found_page(404, "text/html", fixture("boe_eli_error_page.html")))
        self.assertFalse(U.is_not_found_page(404, "text/html", fixture("uk_server_error_500.html")))


def feed_router(name, doc_type="ukpga", year=2010):
    return Router({f"/{doc_type}/{year}/data.feed": (200, ATOM, fixture(name))})


class TitleFeedTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def run_find(self, router, *args, **kwargs):
        async def scenario():
            async with router.client() as client:
                return await U.find_by_title(client, *args, **kwargs)
        return asyncio.run(scenario())

    def test_exact_unique_title_on_the_year_path(self):
        router = feed_router("uk_feed_ukpga_2010_equality.xml")
        hit = self.run_find(router, "ukpga", 2010, "Equality Act 2010")
        self.assertEqual((hit.doc_type, hit.year, hit.number), ("ukpga", 2010, 15))
        query = parse_qs(router.requests[0].url.query.decode())
        self.assertEqual(query, {"title": ["Equality Act"]})  # year in the path; a `year=` query is ignored upstream
        self.assertEqual(router.requests[0].headers["user-agent"], USER_AGENT)

    def test_non_exact_title_is_rejected(self):
        self.assertIsNone(self.run_find(feed_router("uk_feed_ukpga_2010_equality.xml"), "ukpga", 2010, "Equality Act 2006"))
        self.assertIsNone(self.run_find(feed_router("uk_feed_ukpga_2010_equality.xml"), "ukpga", 2010, "Equality"))
        self.assertIsNone(self.run_find(feed_router("uk_feed_nomatch.xml"), "ukpga", 2010, "Zzqx Nonexistent Act 2010"))

    def test_duplicate_exact_titles_are_rejected(self):
        raw = fixture("uk_feed_ukpga_2010_equality.xml").decode()
        start, end = raw.index("<entry>"), raw.index("</entry>") + len("</entry>")
        twin = raw[start:end].replace("/id/ukpga/2010/15", "/id/ukpga/2010/99")
        doubled = (raw[:end] + twin + raw[end:]).replace("<openSearch:totalResults>1<", "<openSearch:totalResults>2<")
        router = Router({"/ukpga/2010/data.feed": (200, ATOM, doubled.encode())})
        self.assertIsNone(self.run_find(router, "ukpga", 2010, "Equality Act 2010"))

    def test_more_pages_than_read_means_uniqueness_unproven(self):
        router = feed_router("uk_feed_uksi_working_time_trimmed.xml", "uksi", 2020)
        hits, more = U.parse_title_feed(xmlsafe.parse(fixture("uk_feed_uksi_working_time_trimmed.xml")))
        self.assertTrue(more)  # totalResults 27 > 20 per page (leg:morePages is a page count, not a flag)
        self.assertEqual(hits[0].title, "The Working Time (Coronavirus) (Amendment) Regulations 2020 (revoked)")
        self.assertEqual(U.normalize_title(hits[0].title), "working time (coronavirus) (amendment) regulations 2020")
        self.assertIsNone(self.run_find(router, "uksi", 2020, "The Working Time (Coronavirus) (Amendment) Regulations 2020",
                                        max_pages=1))

    def test_verify_publication_needs_publication_date_on_or_before_as_of(self):
        router = feed_router("uk_feed_ukpga_2010_equality.xml")

        async def verify(as_of):
            async with router.client() as client:
                return await U.verify_publication(client, "UnitedKingdomPublicGeneralAct", 2010, 15, "Equality Act 2010", as_of)

        self.assertFalse(asyncio.run(verify("2010-06-01")))  # made 2010-04-08 but published 2011-02-24
        self.assertNotIn(("ukpga", 2010, 15), U.VERIFIED_PUBLICATION)
        self.assertTrue(asyncio.run(verify("2011-03-01")))
        self.assertEqual(U.VERIFIED_PUBLICATION[("ukpga", 2010, 15)], "2011-02-24")


class SeedTests(unittest.TestCase):
    def test_bundled_seed_table_loads_and_is_small(self):
        self.assertLessEqual(statute.SEED_PATH.stat().st_size, 40 * 1024)
        table = statute.seed_table()
        self.assertGreater(len(table), 100)
        self.assertEqual(table.get("equality act 2010"), ("ukpga", 2010, 15))
        for doc_type, year, number in table.values():
            self.assertIn(doc_type, {"ukpga", "uksi"})
            self.assertTrue(1200 < year < 2100 and number > 0)

    def test_resolution_order(self):
        with patch.object(statute, "_seed", {"online safety act 2023": ("ukpga", 2023, 50),
                                             "working time regulations 1998": ("uksi", 1998, 1833)}):
            self.assertEqual(statute.resolve_uk(CitationRef("uk", "si", "S.I. 2010/1226", 2010, "1226", ("regulation", "2"), "", "quote")),
                             ("uksi", 2010, 1226))
            self.assertEqual(statute.resolve_uk(CitationRef("uk", "act", "Employment Rights Act 1996", 1996, "18", (), "", "quote")),
                             ("ukpga", 1996, 18))
            self.assertEqual(statute.resolve_uk(CitationRef("uk", "act", "The Online Safety Act 2023", 2023, None, (), "", "quote")),
                             ("ukpga", 2023, 50))
            # Seed hits must agree on year and on Act vs SI.
            self.assertIsNone(statute.resolve_uk(CitationRef("uk", "si", "Online Safety Act 2023", 2023, None, (), "", "quote")))
            self.assertIsNone(statute.resolve_uk(CitationRef("uk", "act", "Online Safety Act 2023", 2022, None, (), "", "quote")))
            self.assertIsNone(statute.resolve_uk(CitationRef("uk", "act", "Unknown Act 2023", 2023, None, (), "", "quote")))


SEED = {"online safety act 2023": ("ukpga", 2023, 50)}
S86 = dated(OSA, "section/86", "2024-06-01")


class LegalEvidenceTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        self.seed = patch.object(statute, "_seed", SEED)
        self.seed.start()
        self.addCleanup(self.seed.stop)

    def evidence(self, router, claim, as_of="2024-06-01", **kwargs):
        async def scenario():
            async with router.client(headers={"User-Agent": "Arco/0.1"}) as client:
                return await statute.legal_evidence(client, claim, None, as_of, **kwargs)
        return asyncio.run(scenario())

    def test_quote_citation_becomes_one_item(self):
        router = Router({S86: (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))})
        items = self.evidence(router, {"id": "c1", "quote": "Section 86 of the Online Safety Act 2023 sets the threshold."}, pack=UK)
        self.assertEqual([item["url"] for item in items], ["https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-06-01#section-86"])
        self.assertEqual(items[0]["legal"]["as_of"], "2024-06-01")
        self.assertEqual(router.paths, [S86])

    def test_turn_window_binds_title(self):
        router = Router({S86: (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))})
        turn = "We passed the Online Safety Act 2023. Section 86 sets the threshold figure. It works."
        items = self.evidence(router, {"quote": "Section 86 sets the threshold figure."}, turn=turn)
        self.assertEqual(len(items), 1)
        self.assertEqual(self.evidence(Router(), {"quote": "Section 86 sets the threshold figure."}), [])

    def test_hot_cache_is_keyed_by_as_of(self):
        router = Router({S86: (200, XML, fixture("uk_osa_s86_2024-06-01.xml")),
                         dated(OSA, "section/86", "2023-01-01"): NOT_FOUND})
        claim = {"quote": "Section 86 of the Online Safety Act 2023 sets the threshold."}
        self.assertEqual(len(self.evidence(router, claim)), 1)
        self.assertEqual(len(self.evidence(router, claim)), 1)
        self.assertEqual(self.evidence(router, claim, as_of="2023-01-01"), [])
        self.assertEqual(self.evidence(router, claim, as_of="2023-01-01"), [])
        self.assertEqual(len(router.requests), 2)  # one fetch per (provision, as_of), absences cached too

    def test_title_only_bill_and_unknown_refs_make_no_request(self):
        router = Router()
        for quote in ("The Online Safety Act 2023 is working.", "Clause 44 of the Renters' Rights Bill is wrong.",
                      "Section 9 of the Unheard Of Act 2023 says so."):
            with self.subTest(quote=quote):
                self.assertEqual(self.evidence(router, {"quote": quote}), [])
        self.assertEqual(router.requests, [])

    def test_no_date_unknown_jurisdiction_or_disabled_returns_nothing(self):
        router = Router()
        claim = {"quote": "Section 86 of the Online Safety Act 2023 sets the threshold."}
        self.assertEqual(self.evidence(router, claim, as_of=None), [])
        self.assertEqual(self.evidence(router, {**claim, "session": "x"}, as_of="2024-06-01",
                                       pack=type("P", (), {"code": "fr"})()), [])
        with patch.object(statute, "ENABLED", False):
            self.assertEqual(self.evidence(router, claim), [])
        self.assertEqual(router.requests, [])

    def test_hard_budget_cancels_slow_lookups(self):
        class Slow(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                await asyncio.sleep(10)
                return httpx.Response(200)

        async def scenario():
            async with httpx.AsyncClient(transport=Slow()) as client:
                loop = asyncio.get_running_loop()
                started = loop.time()
                items = await statute.legal_evidence(client, {"quote": "Section 86 of the Online Safety Act 2023 says so."},
                                                     None, "2024-06-01", budget_s=0.2)
                return items, loop.time() - started

        items, elapsed = asyncio.run(scenario())
        self.assertEqual(items, [])
        self.assertLess(elapsed, 1.5)
        self.assertEqual(statute.LIVE_BUDGET_S, 4.0)

    def test_spanish_pack_routes_to_boe_only(self):
        router = Router()
        self.evidence(router, {"quote": "Section 86 of the Online Safety Act 2023 sets the threshold."}, pack=ES)
        self.assertTrue(all(request.url.host == "www.boe.es" for request in router.requests))


class SlicingTests(unittest.TestCase):
    def item(self, url, chars, lines=1):
        line = ("x" * (chars // lines - 1) + "\n") * lines
        return {"url": url, "label": "L", "text": line.rstrip("\n"), "legal": {"provision": "s. 1"}}

    def test_cap_items_slices_and_keeps_urls_unique(self):
        big = self.item("https://www.legislation.gov.uk/ukpga/2023/50/section/1/2024-06-01#section-1", 15000, lines=6)
        small = self.item("https://www.legislation.gov.uk/ukpga/2023/50/section/2/2024-06-01#section-2", 500)
        items = statute.cap_items([big, small, dict(small)])
        urls = [item["url"] for item in items]
        self.assertEqual(len(urls), len(set(urls)))
        # Each cited provision gets its leading slice before any provision gets a second one.
        self.assertEqual(urls, [big["url"] + "-slice-1", small["url"], big["url"] + "-slice-2"])
        self.assertTrue(all(len(item["text"]) <= statute.MAX_ITEM_CHARS for item in items))
        self.assertLessEqual(sum(len(item["text"]) for item in items), statute.MAX_TOTAL_CHARS)
        self.assertEqual([item["legal"].get("slice") for item in items], [1, None, 2])

    def test_cap_items_limits(self):
        items = statute.cap_items([self.item(f"https://www.boe.es/buscar/act.php?id=X#a{i}", 7000) for i in range(5)])
        self.assertEqual(len(items), 2)  # 3 × 7,000 would pass the 20,000 combined cap
        self.assertLessEqual(len(statute.cap_items([self.item(f"https://x.test/#a{i}", 100) for i in range(5)])), statute.MAX_ITEMS)


def leg_doc(body: str, title: str = "Online Safety Act 2023", metadata: str = "") -> bytes:
    """A minimal dated CLML document: `dc:title`, optional metadata (e.g. unapplied effects) and a body."""
    return ('<Legislation xmlns="http://www.legislation.gov.uk/namespaces/legislation" '
            'xmlns:ukm="http://www.legislation.gov.uk/namespaces/metadata" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<ukm:Metadata><dc:title>{title}</dc:title>{metadata}</ukm:Metadata>'
            f'<Primary><Body RestrictStartDate="2024-05-01">{body}</Body></Primary></Legislation>').encode()


def p2(number: str, text: str, attrs: str = "", inner: str = "") -> str:
    return f'<P2 {attrs}><Pnumber>{number}</Pnumber><P2para><Text>{text}</Text>{inner}</P2para></P2>'


def p3(number: str, text: str, attrs: str = "") -> str:
    return f'<P3 {attrs}><Pnumber>{number}</Pnumber><P3para><Text>{text}</Text></P3para></P3>'


def section(number: str, children: str, heading: str = "Threshold figure", attrs: str = 'RestrictStartDate="2020-01-01"') -> str:
    return (f'<P1group {attrs}><Title>{heading}</Title><P1 id="section-{number}"><Pnumber>{number}</Pnumber>'
            f'<P1para>{children}</P1para></P1></P1group>')


NESTED = (p2("1", "OFCOM must carry out a consultation on the threshold figure.",
             inner=p3("a", "consulting such persons as they consider appropriate,") + p3("b", "and publishing the result."))
          + p2("2", "The Secretary of State must make regulations specifying the threshold figure."))


class PinpointTests(unittest.TestCase):
    """A nested pinpoint is asserted only when that exact subsection exists in the text on `as_of`."""

    def setUp(self):
        reset_state()

    def outcome(self, *path, body=NESTED):
        return fetch({S86: (200, XML, leg_doc(section("86", body)))}, ref("section", "86", *path), OSA, "2024-06-01",
                     "Online Safety Act 2023")[0]

    def test_existing_nested_pinpoint_is_kept(self):
        outcome = self.outcome("1", "b")
        self.assertEqual(outcome.item["label"], "Online Safety Act 2023, s. 86(1)(b) (as at 2024-06-01)")
        self.assertEqual((outcome.item["legal"]["provision"], outcome.item["legal"]["pinpoint"]), ("s. 86(1)(b)", "1/b"))
        start, end = outcome.item["legal"]["pinpoint_span"]
        self.assertEqual(outcome.item["text"][start:end], "(b) and publishing the result.")
        self.assertNotIn("pinpoint_unverified", outcome.item["legal"])

    def test_nonexistent_nested_pinpoint_is_never_asserted(self):
        for path, shown, unverified in ((("1", "z"), "s. 86(1)", "z"), (("9", "a"), "s. 86", "9/a"), (("2", "a"), "s. 86(2)", "a")):
            with self.subTest(path=path):
                reset_state()
                outcome = self.outcome(*path)
                self.assertEqual(outcome.item["label"], f"Online Safety Act 2023, {shown} (as at 2024-06-01)")
                self.assertEqual(outcome.item["legal"]["provision"], shown)
                self.assertEqual(outcome.item["legal"]["pinpoint_unverified"], unverified)

    def test_children_not_in_force_on_as_of_are_left_out(self):
        body = (NESTED + p2("3", "A subsection inserted later and not yet law.", 'RestrictStartDate="2025-01-01"')
                + p2("4", "A prospective subsection never commenced.", 'Status="Prospective"')
                + p2("5", "A subsection repealed before the sitting.", 'RestrictEndDate="2023-01-01"')
                + p2("6", "A subsection with an unreadable window.", 'RestrictStartDate="2024-02-30"'))
        outcome = self.outcome("3", body=body)
        text = outcome.item["text"]
        for phrase in ("inserted later", "prospective subsection", "repealed before", "unreadable window"):
            self.assertNotIn(phrase, text)
        self.assertIn("(2) The Secretary of State", text)
        self.assertEqual(outcome.item["legal"]["excluded_children"], 4)
        self.assertEqual((outcome.item["legal"]["provision"], outcome.item["legal"]["pinpoint_unverified"]), ("s. 86", "3"))

    def test_nested_match_false_flags_unapplied_effects(self):
        outcome = self.outcome(body=NESTED + p2("3", "Text that does not match the requested version.", 'Match="false"'))
        self.assertTrue(outcome.item["legal"]["unapplied_effects"])
        self.assertFalse(self.outcome(body=NESTED).item["legal"]["unapplied_effects"])


def unapplied(year: str, in_force: str = "", provisions: str = "s. 86(1)") -> str:
    return (f'<ukm:UnappliedEffects><ukm:UnappliedEffect AffectingYear="{year}" AffectedProvisions="{provisions}" '
            f'AffectingClass="UnitedKingdomPublicGeneralAct" AffectingNumber="3">{in_force}</ukm:UnappliedEffect>'
            '</ukm:UnappliedEffects>')


class UnappliedEffectDateTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def flagged(self, metadata: str) -> bool:
        reset_state()
        outcome, _ = fetch({S86: (200, XML, leg_doc(section("86", NESTED), metadata=metadata))}, ref("section", "86"),
                           OSA, "2024-06-01")
        return outcome.item["legal"]["unapplied_effects"]

    def test_only_effects_that_could_apply_on_as_of_flag_the_text(self):
        dated = '<ukm:InForceDates><ukm:InForce Date="{}"/></ukm:InForceDates>'
        cases = {
            unapplied("2024", dated.format("2024-03-01")): True,                    # in force before the sitting
            unapplied("2024", dated.format("2024-09-01")): False,                   # comes into force later
            unapplied("2026", dated.format("2026-01-01")): False,                   # instrument after the sitting
            unapplied("2023"): True,                                                # no in-force data: unknown
            unapplied("2023", '<ukm:InForceDates><ukm:InForce Prospective="true"/></ukm:InForceDates>'): False,
            unapplied("2023", '<ukm:InForceDates><ukm:InForce/></ukm:InForceDates>'): True,   # undated, not prospective
            unapplied("2023", dated.format("2023-02-30")): True,                    # unreadable date: fail closed
            unapplied("abc", dated.format("2025-01-01")): True,                     # unknown year: fail closed
            unapplied("2024", dated.format("2024-03-01"), provisions="s. 99"): False,  # another provision
        }
        for metadata, expected in cases.items():
            with self.subTest(metadata=metadata):
                self.assertEqual(self.flagged(metadata), expected)


class TitleAndChapterTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        patcher = patch.object(statute, "_seed", {"online safety act 2023": ("ukpga", 2023, 50)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_document_title_must_match_the_spoken_title(self):
        routes = {S86: (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))}
        router = Router(routes)

        async def scenario(expect):
            async with router.client() as client:
                return await U.fetch_provision(client, ref("section", "86"), OSA, expect, "2024-06-01", today=TODAY,
                                               expect_title=expect)

        self.assertEqual(asyncio.run(scenario("Online Safety Act 2023")).kind, "ok")
        self.assertEqual(asyncio.run(scenario("The Online Safety Act 2023")).kind, "ok")
        self.assertEqual((asyncio.run(scenario("Equality Act 2010")).reason), "title_mismatch")

    def test_spoken_chapter_must_belong_to_the_spoken_title(self):
        wrong = CitationRef("uk", "act", "Online Safety Act 2023", 2023, "12", ("section", "86"), "", "quote")
        self.assertIsNone(statute.resolve_uk(wrong))
        right = CitationRef("uk", "act", "Online Safety Act 2023", 2023, "50", ("section", "86"), "", "quote")
        self.assertEqual(statute.resolve_uk(right), OSA)
        unseeded = CitationRef("uk", "act", "Obscure Act 2023", 2023, "12", ("section", "1"), "", "quote")
        self.assertEqual(statute.resolve_uk(unseeded), ("ukpga", 2023, 12))  # provisional: the fetch checks dc:title

    def test_unseeded_chapter_pointing_at_another_act_yields_nothing(self):
        path = dated(("ukpga", 2023, 12), "section/1", "2024-06-01")
        router = Router({path: (200, XML, leg_doc(section("1", NESTED), title="Some Other Act 2023"))})

        async def scenario():
            async with router.client() as client:
                return await statute.legal_evidence(client, {"quote": "Section 1 of the Obscure Act 2023 (c. 12) says so."},
                                                    None, "2024-06-01")

        self.assertEqual(asyncio.run(scenario()), [])
        self.assertEqual(router.paths, [path])
        self.assertEqual(asyncio.run(self._spoken_mismatch()), [])

    async def _spoken_mismatch(self):
        router = Router()
        async with router.client() as client:
            items = await statute.legal_evidence(client, {"quote": "Section 86 of the Online Safety Act 2023 (c. 12) says so."},
                                                 None, "2024-06-01")
        self.assertEqual(router.requests, [])
        return items


class OriginalCutoffTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        patcher = patch.object(statute, "_seed", SEED)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_original_paths_need_a_valid_past_cutoff(self):
        for as_of in (None, "", "2024-13-01", "2026-12-10"):
            with self.subTest(as_of=as_of):
                self.assertIsNone(U.path_for(ref("section", "86"), OSA, as_of, as_passed=True, today=TODAY))

    def test_original_request_without_a_real_cutoff_is_never_fetched(self):
        enacted = "/ukpga/2023/50/section/86/enacted/data.xml"
        claim = {"quote": "Section 86 of the Online Safety Act 2023 as originally enacted required it."}
        for as_of, requested in ((AsOf("2024-06-01", False, "none"), []), (AsOf("2024-06-01", False, "date"), [enacted])):
            with self.subTest(source=as_of.source):
                reset_state()
                router = Router({enacted: (200, XML, fixture("uk_osa_s86_enacted.xml"))})

                async def scenario():
                    async with router.client() as client:
                        return await statute.legal_evidence(client, claim, None, as_of)

                items = asyncio.run(scenario())
                self.assertEqual(router.paths, requested)
                self.assertEqual([item["legal"]["version"] for item in items], ["enacted"] * len(requested))


class FacadeReviewTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        patcher = patch.object(statute, "_seed", SEED)
        patcher.start()
        self.addCleanup(patcher.stop)

    def evidence(self, router, claim, as_of="2024-06-01", **kwargs):
        async def scenario():
            async with router.client() as client:
                return await statute.legal_evidence(client, claim, None, as_of, **kwargs)
        return asyncio.run(scenario())

    def test_hot_cache_keeps_each_cited_pinpoint_label(self):
        router = Router({S86: (200, XML, leg_doc(section("86", NESTED)))})
        labels = []
        for cited in ("86(1)(a)", "86(1)(b)", "86(1)(a)", "86(9)"):
            items = self.evidence(router, {"quote": f"Section {cited} of the Online Safety Act 2023 says so."})
            labels.append(items[0]["legal"]["provision"])
        self.assertEqual(labels, ["s. 86(1)(a)", "s. 86(1)(b)", "s. 86(1)(a)", "s. 86"])
        self.assertEqual(len(router.requests), 3)  # the repeated pinpoint came from the hot cache

    def test_cited_subsection_leads_even_beyond_the_first_slice(self):
        filler = "".join(p2(str(index), f"Subsection {index} " + "says something long. " * 40) for index in range(1, 40))
        body = filler + p2("40", "This is the cited subsection about the threshold figure.")
        router = Router({S86: (200, XML, leg_doc(section("86", body)))})
        items = self.evidence(router, {"quote": "Section 86(40) of the Online Safety Act 2023 sets the threshold."})
        self.assertGreater(len(items), 1)
        self.assertIn("(40) This is the cited subsection", items[0]["text"])
        self.assertNotEqual(items[0]["legal"]["slice"], 1)
        self.assertEqual(items[0]["legal"]["provision"], "s. 86(40)")
        self.assertLessEqual(sum(len(item["text"]) for item in items), statute.MAX_TOTAL_CHARS)

    def test_unfetchable_refs_never_take_a_slot(self):
        router = Router({S86: (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))})
        quote = ("Clause 1 of the Renters' Rights Bill, section 9 of the Unheard Of Act 2023, clause 3 of the Renters' "
                 "Rights Bill and section 86 of the Online Safety Act 2023 all matter.")
        items = self.evidence(router, {"quote": quote})
        self.assertEqual([item["legal"]["provision"] for item in items], ["s. 86"])
        self.assertEqual(router.paths, [S86])

    def test_title_only_definition_needs_a_verified_interpretation_section(self):
        interpretation = section("86", p2("1", "In this Act a threshold figure means the amount set by regulations."),
                                 heading="Interpretation")
        definition = {"quote": "The Online Safety Act 2023 defines the threshold figure as a fixed amount."}
        with patch.object(statute, "_interpretation", {}):
            router = Router()
            self.assertEqual(self.evidence(router, definition), [])
            self.assertEqual(router.requests, [])
        with patch.object(statute, "_interpretation", {OSA: "86"}):
            router = Router({S86: (200, XML, leg_doc(interpretation))})
            items = self.evidence(router, definition)
            self.assertEqual([item["legal"]["provision"] for item in items], ["s. 86"])
            self.assertEqual(self.evidence(Router(), {"quote": "The Online Safety Act 2023 is working."}), [])
            reset_state()
            wrong_heading = Router({S86: (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))})
            self.assertEqual(self.evidence(wrong_heading, definition), [])  # "Threshold figure" is no interpretation section

    def test_cancellation_and_errors_drain_every_spawned_lookup(self):
        started = []

        class Hanging(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                started.append(request)
                await asyncio.sleep(30)
                return httpx.Response(200)

        quote = "Section 86 of the Online Safety Act 2023 and section 85 of the Online Safety Act 2023 say so."

        async def cancelled():
            async with httpx.AsyncClient(transport=Hanging()) as client:
                task = asyncio.create_task(statute.legal_evidence(client, {"quote": quote}, None, "2024-06-01"))
                while len(started) < 2:
                    await asyncio.sleep(0.01)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                return [other for other in asyncio.all_tasks() if other is not asyncio.current_task()]

        self.assertEqual(asyncio.run(cancelled()), [])
        self.assertFalse(any(breaker._probing for breaker in statute.http.BREAKERS.values()))

        async def failing():
            async def boom(*args, **kwargs):
                raise RuntimeError("bug")
            with patch.object(statute.uk_legislation, "fetch_provision", boom):
                async with httpx.AsyncClient(transport=Hanging()) as client:
                    items = await statute.legal_evidence(client, {"quote": quote}, None, "2024-06-01")
            return items, [other for other in asyncio.all_tasks() if other is not asyncio.current_task()]

        self.assertEqual(asyncio.run(failing()), ([], []))


class CurrentVariantTests(unittest.TestCase):
    UK_KEY = ("uk", "ukpga/2023/50")

    def urls(self, resolved, as_of, *urls):
        items = [{"url": url, "text": "t"} for url in urls] + [{"url": "https://www.legislation.gov.uk/ukpga/2023/50/section/86", "legal": {"provision": "s. 86"}, "text": "t"}]
        return [item["url"] for item in statute.drop_current_variants(items, resolved, as_of) if not item.get("legal")]

    def test_uk_undated_and_later_versions_of_the_resolved_act_are_dropped(self):
        replay = AsOf("2024-06-01", False, "date")
        kept = self.urls({self.UK_KEY}, replay,
                         "https://www.legislation.gov.uk/ukpga/2023/50/section/86",           # current text
                         "https://www.legislation.gov.uk/ukpga/2023/50/contents",             # current contents
                         "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2025-01-01",  # after the sitting
                         "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-01-10",  # historical: kept
                         "https://www.legislation.gov.uk/ukpga/2023/50/section/86/enacted",     # as enacted: kept
                         "https://www.legislation.gov.uk/ukpga/2010/15/section/1",              # unrelated Act: kept
                         "https://www.gov.uk/guidance/online-safety-act")                       # not legislation: kept
        self.assertEqual(kept, ["https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-01-10",
                                "https://www.legislation.gov.uk/ukpga/2023/50/section/86/enacted",
                                "https://www.legislation.gov.uk/ukpga/2010/15/section/1",
                                "https://www.gov.uk/guidance/online-safety-act"])

    def test_live_sittings_keep_the_fallback_unless_a_provision_was_admitted(self):
        live = AsOf("2024-06-01", True, "date")
        current = "https://www.legislation.gov.uk/ukpga/2023/50/section/86"
        self.assertEqual(self.urls({self.UK_KEY}, live, current), [current])
        self.assertEqual(self.urls({self.UK_KEY, ("admitted", *self.UK_KEY)}, live, current), [])
        self.assertEqual(self.urls(set(), AsOf("2024-06-01", False, "date"), current), [current])

    def test_boe_consolidated_variants_of_the_resolved_norm_are_dropped(self):
        resolved = {("es", "ley", "12/2023"), ("es_id", "BOE-A-2023-12203")}
        kept = self.urls(resolved, AsOf("2024-06-01", False, "date"),
                         "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203",                 # consolidated: dropped
                         "https://www.boe.es/eli/es/l/2023/05/24/12/con",                         # consolidated ELI
                         "https://www.boe.es/datosabiertos/api/legislacion-consolidada/id/BOE-A-2023-12203/texto",
                         "https://www.boe.es/buscar/doc.php?id=BOE-A-2023-12203",                 # as published: kept
                         "https://www.boe.es/eli/es/l/2023/05/24/12",                             # original ELI: kept
                         "https://www.boe.es/buscar/act.php?id=BOE-A-2015-11430")                 # unrelated norm: kept
        self.assertEqual(kept, ["https://www.boe.es/buscar/doc.php?id=BOE-A-2023-12203",
                                "https://www.boe.es/eli/es/l/2023/05/24/12",
                                "https://www.boe.es/buscar/act.php?id=BOE-A-2015-11430"])

    def test_the_facade_reports_what_it_resolved(self):
        reset_state()
        with patch.object(statute, "_seed", SEED):
            router = Router({S86: NOT_FOUND})
            resolved: set = set()

            async def scenario():
                async with router.client() as client:
                    return await statute.legal_evidence(client, {"quote": "Section 86 of the Online Safety Act 2023 says so."},
                                                        None, "2024-06-01", resolved=resolved)

            self.assertEqual(asyncio.run(scenario()), [])
        self.assertEqual(resolved, {self.UK_KEY})  # resolved but absent on as_of: replays still drop today's text


if __name__ == "__main__":
    unittest.main()
