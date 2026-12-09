"""Hindsight leak suite (plan 4.5, PR 2 connectors): with `as_of = D`, nothing published, commenced or rewritten
after D reaches the evidence handed to the editor. Bills, stage sittings and decisions join in PR 3."""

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


if __name__ == "__main__":
    unittest.main()
