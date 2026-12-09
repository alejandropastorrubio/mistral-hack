"""Hindsight leak suite (plan 4.5): with `as_of = D`, nothing published, commenced or rewritten after D reaches the
evidence handed to the editor. PR 2 covers Acts, SIs and BOE norms; PR 3 adds Bill prints, stage sittings, amendments
and their decisions (`BillHindsightTests`)."""

import asyncio
import dataclasses
import json
import random
import unittest
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from despatch.factcheck import statute, worker
from despatch.factcheck.packs import ES, UK
from despatch.factcheck.statute import boe
from despatch.factcheck.statute import uk_legislation as U
from despatch.factcheck.statute.cite import CitationRef
from despatch.factcheck.statute_fixtures import BOE_API, HTML, XML, Router, boe_routes, fixture, reset_state
from despatch.factcheck.worker import Source, Verdict, guard_verdict

TODAY = date(2026, 12, 9)
OSA = ("ukpga", 2023, 50)
LEY12 = "BOE-A-2023-12203"
RETRO_SENTENCE = "Texto modificado con efectos retroactivos"


def uk_ref(*path, instrument="act"):
    return CitationRef("uk", instrument, "Title", None, None, tuple(path), "x", "quote")


def ley12_routes(block="boe_bloque_ley_12_2023_a1-10.xml", meta="boe_meta_ley_12_2023.json"):
    return boe_routes(LEY12, search="boe_search_ley_12_2023.json", meta=meta, indice="boe_indice_ley_12_2023.json",
                      blocks={"a1-10": block})


async def editor_evidence(router, claim, as_of, pack):
    """Run the real investigate path with every other retriever empty and capture the editor payload."""
    captured = {}

    async def editor(mistral, payload, *args, **kwargs):
        captured["payload"] = json.loads(payload)
        return Verdict(status="unverified", summary="-")

    async with router.client() as client:
        if pack is UK:
            with patch.object(worker, "gov_search", AsyncMock(return_value=[])), \
                 patch.object(worker.library, "library_evidence", AsyncMock(return_value=[])), \
                 patch.object(worker.library, "divisions", AsyncMock(return_value=[])), \
                 patch.object(worker, "parliament_votes", AsyncMock(return_value=None)), \
                 patch.object(worker, "reference_evidence", AsyncMock(return_value=[])), \
                 patch.object(worker, "run_primary_editor", side_effect=editor):
                await worker.investigate(client, None, claim, None, retriever="official", as_of=worker.AsOf(as_of, False, "as_of"))
        else:
            mistral = MagicMock()  # web search finds nothing: only the statute connector can supply evidence
            mistral.beta.conversations.start_async = AsyncMock(side_effect=RuntimeError("offline"))
            with patch.object(worker, "reference_evidence", AsyncMock(return_value=[])), \
                 patch.object(worker.exa, "enabled", return_value=False), \
                 patch.object(worker, "run_fast_editor", side_effect=editor):
                await worker.check_pack_claim(client, mistral, claim, None, AsyncMock(),
                                              pack=dataclasses.replace(ES, documents_fn=None),
                                              session=type("S", (), {"as_of": as_of, "country": "es"})())
    return captured.get("payload", {}).get("sources", [])


class EditorEvidenceTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        seed = patch.object(statute, "_seed", {"online safety act 2023": OSA})
        seed.start()
        self.addCleanup(seed.stop)

    def test_uk_section_commenced_after_as_of_never_reaches_the_editor(self):
        # The server answers the D request with a version whose own window starts on D+1.
        router = Router({"/ukpga/2023/50/section/86/2024-01-09/data.xml": (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))})
        claim = {"id": "c_h1", "session": "s", "quote": "Section 86 of the Online Safety Act 2023 sets the threshold figure."}
        sources = asyncio.run(editor_evidence(router, claim, "2024-01-09", UK))
        self.assertEqual(sources, [])
        self.assertEqual(len(router.requests), 1)

    def test_uk_section_reaches_the_editor_on_its_commencement_date(self):
        router = Router({"/ukpga/2023/50/section/86/2024-01-10/data.xml": (200, XML, fixture("uk_osa_s86_2024-06-01.xml"))})
        claim = {"id": "c_h2", "session": "s", "quote": "Section 86 of the Online Safety Act 2023 sets the threshold figure."}
        sources = asyncio.run(editor_evidence(router, claim, "2024-01-10", UK))
        self.assertEqual([source["legal"]["valid_from"] for source in sources], ["2024-01-10"])
        self.assertNotIn("valid_to", sources[0]["legal"])  # an end date is hindsight; never shown

    def test_boe_retroactive_version_never_reaches_the_editor(self):
        router = Router(ley12_routes("boe_bloque_retroactive_version.xml"))
        claim = {"id": "c_h3", "session": "s", "source_lang": "es", "quote": "El artículo 18 de la Ley 12/2023 lo permite."}
        sources = asyncio.run(editor_evidence(router, claim, "2024-03-01", ES))
        self.assertEqual(len(sources), 1)
        self.assertNotIn(RETRO_SENTENCE, sources[0]["text"])
        self.assertEqual(sources[0]["date"], "2023-05-25")

    def test_boe_norm_published_after_as_of_never_reaches_the_editor(self):
        router = Router(ley12_routes())
        claim = {"id": "c_h4", "session": "s", "source_lang": "es", "quote": "El artículo 18 de la Ley 12/2023 lo permite."}
        sources = asyncio.run(editor_evidence(router, claim, "2023-05-24", ES))
        self.assertEqual(sources, [])
        self.assertFalse(any("/texto/" in path for path in router.paths))


class RetrospectiveTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_post_as_of_citation_is_flagged_and_never_decisive(self):
        path = "/ukpga/2023/50/section/86/2024-06-01/data.xml"
        router = Router({path: (200, XML, fixture("uk_osa_s86_retrospective.xml"))})

        async def scenario():
            async with router.client() as client:
                return await U.fetch_provision(client, uk_ref("section", "86"), OSA, "Online Safety Act 2023", "2024-06-01", today=TODAY)

        item = asyncio.run(scenario()).item
        self.assertTrue(item["legal"]["retrospective_effect"])
        quote = item["text"].split("\n")[1][:200]
        proposed = Verdict(status="contradicted", summary="No.", conclusion="No.",
                           sources=[Source(label="model label", url=item["url"], quote=quote)])
        guarded = guard_verdict(proposed, [item])
        self.assertEqual(guarded.status, "context")
        self.assertEqual(len(guarded.sources), 1)


def random_dates(rng, start, end, count):
    span = (end - start).days
    return [start + timedelta(days=rng.randrange(span + 1)) for _ in range(count)]


UK_CASES = [
    (OSA, ("section", "86"), "act", name) for name in (
        "uk_osa_s86_2024-06-01.xml", "uk_osa_s86_prospective.xml", "uk_osa_s86_unapplied.xml",
        "uk_osa_s86_retrospective.xml", "uk_osa_s86_same_year.xml")
] + [
    (OSA, ("schedule", "1", "paragraph", "1"), "act", "uk_osa_sch1_p1_2024-06-01.xml"),
    (OSA, ("schedule", "1", "paragraph", "1"), "act", "uk_osa_sch1_p1_no_p1group.xml"),
    (("uksi", 1998, 1833), ("regulation", "13"), "si", "uk_wtr_reg13_2024-06-01.xml"),
    (("uksi", 1998, 1833), ("regulation", "13"), "si", "uk_wtr_reg13_2020-01-01.xml"),
    (("uksi", 1998, 1833), ("regulation", "13"), "si", "uk_wtr_reg13_1998-08-15.xml"),
    (("uksi", 2020, 350), ("regulation", "6"), "si", "uk_cov_reg6_2020-04-01.xml"),
    (("uksi", 2020, 350), ("regulation", "6"), "si", "uk_cov_reg6_2020-06-15.xml"),
    (("uksi", 2020, 350), ("regulation", "6"), "si", "uk_cov_reg6_2020-08-01.xml"),
]
BOE_BLOCKS = ["boe_bloque_ley_12_2023_a1-10.xml", "boe_bloque_retroactive_version.xml", "boe_bloque_suprimido.xml",
              "boe_bloque_img_blockquote.xml"]


class PropertyTests(unittest.TestCase):
    """Whatever the server returns for any `as_of`, every admitted item's dates are on or before `as_of`."""

    def test_uk_admitted_items_never_postdate_as_of(self):
        rng = random.Random(20261209)
        admitted = 0
        for key, path, instrument, name in UK_CASES:
            for when in random_dates(rng, date(1998, 1, 1), date(2026, 12, 1), 12):
                reset_state()
                as_of = when.isoformat()
                segment = "/".join(path)
                made = f"/{key[0]}/{key[1]}/{key[2]}/{segment}/made/data.xml"
                router = Router({f"/{key[0]}/{key[1]}/{key[2]}/{segment}/{as_of}/data.xml": (200, XML, fixture(name)),
                                 made: (404, HTML, fixture("uk_not_found_404.html"))})

                async def scenario():
                    async with router.client() as client:
                        return await U.fetch_provision(client, uk_ref(*path, instrument=instrument), key, "T", as_of, today=TODAY)

                outcome = asyncio.run(scenario())
                with self.subTest(fixture=name, as_of=as_of):
                    if outcome.kind != "ok":
                        continue
                    admitted += 1
                    legal = outcome.item["legal"]
                    self.assertLessEqual(legal["valid_from"], as_of)
                    self.assertLessEqual(outcome.item["date"], as_of)
                    self.assertIsNone(legal["valid_to"])
                    self.assertEqual(legal["as_of"], as_of)
        self.assertGreater(admitted, 10)

    def test_boe_admitted_items_never_postdate_as_of(self):
        rng = random.Random(1995)
        admitted = 0
        for name in BOE_BLOCKS:
            for when in random_dates(rng, date(2023, 1, 1), date(2026, 12, 1), 25):
                reset_state()
                as_of = when.isoformat()
                router = Router(ley12_routes(name))

                async def scenario():
                    async with router.client() as client:
                        return await boe.fetch_block(client, CitationRef("es", "ley", "Ley 12/2023", 2023, "12/2023",
                                                                         ("article", "18"), "x", "quote"), as_of)

                outcome = asyncio.run(scenario())
                with self.subTest(fixture=name, as_of=as_of):
                    if outcome.kind != "ok":
                        continue
                    admitted += 1
                    legal = outcome.item["legal"]
                    self.assertLessEqual(legal["published"], as_of)
                    self.assertLessEqual(outcome.item["date"], as_of)
                    if legal["legal_status"] != "vacatio":
                        self.assertLessEqual(legal["valid_from"], as_of)
                    if as_of < "2024-06-15":
                        self.assertNotIn(RETRO_SENTENCE, outcome.item["text"])
        self.assertGreater(admitted, 50)

    def test_boe_version_choice_over_every_fixture_block(self):
        rng = random.Random(7)
        for name in ("boe_bloque_cp_a181.xml", "boe_bloque_cp_a183.xml", "boe_bloque_cp_a274.xml",
                     "boe_bloque_cp_a183ter.xml", *BOE_BLOCKS):
            root = boe.xmlsafe.parse(fixture(name))
            block = next(element for element in root.iter() if element.tag == "bloque")
            for when in random_dates(rng, date(1995, 1, 1), date(2026, 12, 1), 40):
                status, version = boe.choose_version(block, when)
                with self.subTest(fixture=name, as_of=when):
                    if status == "ok":
                        self.assertLessEqual(boe.boe_date(version.get("fecha_vigencia")), when)
                        self.assertLessEqual(boe.boe_date(version.get("fecha_publicacion")), when)
                    if status == "vacatio":
                        self.assertLessEqual(boe.boe_date(version.get("fecha_publicacion")), when)


class CacheTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_a_later_sittings_lookup_never_serves_an_earlier_one(self):
        seed = patch.object(statute, "_seed", {"online safety act 2023": OSA})
        seed.start()
        self.addCleanup(seed.stop)
        later = "/ukpga/2023/50/section/86/2024-06-01/data.xml"
        earlier = "/ukpga/2023/50/section/86/2023-12-01/data.xml"
        router = Router({later: (200, XML, fixture("uk_osa_s86_2024-06-01.xml")),
                         earlier: (404, HTML, fixture("uk_not_found_404.html"))})
        claim = {"quote": "Section 86 of the Online Safety Act 2023 sets the threshold figure."}

        async def scenario():
            async with router.client() as client:
                first = await statute.legal_evidence(client, claim, None, "2024-06-01")
                second = await statute.legal_evidence(client, claim, None, "2023-12-01")
                return first, second

        first, second = asyncio.run(scenario())
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        self.assertEqual(router.paths, [later, earlier])

    def test_boe_id_lookups_are_date_independent(self):
        # Search, metadatos and indice are cached by id; the version choice is redone per as_of.
        router = Router(ley12_routes("boe_bloque_retroactive_version.xml"))
        ref = CitationRef("es", "ley", "Ley 12/2023", 2023, "12/2023", ("article", "18"), "x", "quote")

        async def scenario():
            async with router.client() as client:
                late = await boe.fetch_block(client, ref, "2024-07-01")
                early = await boe.fetch_block(client, ref, "2024-03-01")
                return late, early

        late, early = asyncio.run(scenario())
        self.assertIn(RETRO_SENTENCE, late.item["text"])
        self.assertNotIn(RETRO_SENTENCE, early.item["text"])
        self.assertEqual(router.paths.count(BOE_API), 1)
        self.assertEqual(router.paths.count(f"{BOE_API}/id/{LEY12}/texto/bloque/a1-10"), 2)



# ---------------------------------------------------------------------------------------------------------------
# PR 3: Bill prints, amendments and decisions


def bill_sitting(sid: str, day: str):
    from despatch.factcheck.statute_fixtures import BILL_TITLE
    from despatch.live.sessions import SessionConfig

    return SessionConfig(id=sid, title="Bill debate", house="House of Lords", date=day, clip_start_utc=f"{day}T10:00:00Z",
                         video="x.mp4", parliamentlive_event=None, chair="", government_parties=(),
                         briefing=f"Debate on the {BILL_TITLE}.")


THIRD_READING = 21054
COMMITTEE = 20758


def third_reading_amendments():
    """Derived from the probed Report amendment: tabled for Third Reading (sat 2026-07-20) against clause 7."""
    from despatch.factcheck.statute_fixtures import amendment_detail, fixture_json

    item = dict(fixture_json("bills_amendments_4125_20891.json")["items"][17])  # amendmentId 10036750, EditBillBody
    item.update({"amendmentId": 20000001, "billStageId": THIRD_READING, "clause": 7, "marshalledListText": "3",
                 "decision": "Agreed"})
    detail = amendment_detail(20000001, THIRD_READING, clause=7, number="3", decision="Agreed",
                              text="Clause 7, page 5, line 2, leave out \u201csix months\u201d and insert \u201cthree months\u201d")
    return {THIRD_READING: [item]}, {20000001: detail}


class BillHindsightTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()

    async def preload(self, cfg, **routes):
        from despatch.factcheck.statute import preload
        from despatch.factcheck.statute_fixtures import bill_routes

        router = Router(bill_routes(**routes))
        async with router.client() as client:
            return await preload.preload_session(cfg, None, client)

    def amendment_items(self, cfg, day, quote="Clause 7 of this Bill sets a six month review."):
        from despatch.factcheck.asof import AsOf
        from despatch.factcheck.statute import bill_evidence

        items = bill_evidence.bill_items({"id": "c", "session": cfg.id, "quote": quote}, cfg,
                                         AsOf(day, False, "date"), jurisdiction="uk")
        return [item for item in items if item["legal"]["legal_kind"] == "amendment"]

    async def test_a_d2_preload_never_leaks_its_amendments_or_decisions_into_a_d1_replay(self):
        from despatch.factcheck.statute import index

        from despatch.factcheck.statute_fixtures import fixture_json

        amendments, details = third_reading_amendments()
        lords_only = [pub for pub in fixture_json("bills_publications_4125.json")["publications"]
                      if pub["house"] == "Lords"]   # so that D3 (the next day) still reads HL Bill 40
        d2 = bill_sitting("d2", "2026-07-20")
        await self.preload(d2, amendments=amendments, details=details, publications=lords_only)
        d1 = bill_sitting("d1", "2026-07-17")
        index.upsert_session_bill(d1.id, "bill:uk:4125", title="Civil Aviation Bill", source="auto",
                                  status="resolved", jurisdiction="uk", detail={"bill_id": "4125"})
        self.assertEqual(self.amendment_items(d1, "2026-07-17"), [], "tabled for a stage that had not sat by D1")
        [on_d2] = self.amendment_items(d2, "2026-07-20")
        self.assertIn("tabled; not decided by 2026-07-20", on_d2["label"])   # decided that day: not before it
        self.assertIsNone(on_d2["legal"]["decision"])
        index.upsert_session_bill("d3", "bill:uk:4125", title="Civil Aviation Bill", source="auto", status="resolved",
                                  jurisdiction="uk", detail={"bill_id": "4125"})
        [after] = self.amendment_items(bill_sitting("d3", "2026-07-21"), "2026-07-21")
        self.assertIn("agreed to on 2026-07-20", after["label"])
        self.assertEqual((after["legal"]["decision"], after["legal"]["decision_raw"]), ("agreed to", "Agreed"))
        # Only an explicit, unique amendment-paper membership admits it earlier; its decision stays hidden. The proof
        # is recorded on the observation it was verified against (D2's) and only when dated on or before its sitting.
        [observed] = index.read(lambda conn: [dict(row) for row in conn.execute(
            "SELECT * FROM amendment WHERE amendment_id='20000001'")], [])
        self.assertEqual(index.record_paper_membership([{**observed, "paper_date": "2026-07-15"}]), 1)
        [early] = self.amendment_items(d1, "2026-07-17")
        self.assertIsNone(early["legal"]["decision"])
        self.assertEqual(early["date"], "2026-07-15")

    async def test_mid_stage_replay_hides_amendments_and_never_guesses_a_decision_sitting(self):
        from despatch.factcheck.statute import index

        mid = bill_sitting("committee-mid", "2026-06-17")
        status = await self.preload(mid)
        self.assertEqual(status["resolved"][0]["stage"], "Committee stage")
        self.assertEqual(index.session_bills(mid.id)[0]["print_id"], "api:4125:66343:8253")   # HL Bill 1
        quote = "Clause 1 of this Bill lets the Secretary of State make regulations."
        self.assertEqual(self.amendment_items(mid, "2026-06-17", quote), [], "the stage was still sitting")
        after = bill_sitting("committee-after", "2026-06-19")
        index.upsert_session_bill(after.id, "bill:uk:4125", title="Civil Aviation Bill", source="auto",
                                  status="resolved", jurisdiction="uk", detail={"bill_id": "4125"})
        found = self.amendment_items(after, "2026-06-19", quote)
        self.assertTrue(found)
        for item in found:  # two Committee sittings: which one decided each amendment is unknown, so never shown
            self.assertIsNone(item["legal"]["decision"])
            self.assertIn("tabled; not decided by 2026-06-19", item["label"])

    async def test_report_amendments_never_attach_to_the_print_they_were_not_tabled_against(self):
        cfg = bill_sitting("third", "2026-07-20")
        await self.preload(cfg)
        quote = "Clause 1 of this Bill lets the Secretary of State make regulations."
        # Report (2026-07-13) amendments were tabled against HL Bill 1; the print on 2026-07-20 is HL Bill 40.
        self.assertEqual(self.amendment_items(cfg, "2026-07-20", quote), [])

    async def test_a_print_dated_after_the_sitting_is_never_evidence(self):
        from despatch.factcheck.statute import bill_evidence
        from despatch.factcheck.asof import AsOf

        cfg = bill_sitting("before-print", "2026-07-12")
        await self.preload(cfg)
        claim = {"id": "c", "session": cfg.id, "quote": "Clause 7 of this Bill sets a review."}
        items = bill_evidence.bill_items(claim, cfg, AsOf("2026-07-12", False, "date"), jurisdiction="uk")
        # HL Bill 40 (displayDate 2026-07-13) did not exist yet: the clause comes from HL Bill 1.
        self.assertEqual({item["legal"]["print_id"] for item in items}, {"api:4125:66343:8253"})
        self.assertEqual(items[0]["legal"]["print_date"], "2026-05-14")
        self.assertNotIn("67252", " ".join(item["url"] for item in items))


if __name__ == "__main__":
    unittest.main()
