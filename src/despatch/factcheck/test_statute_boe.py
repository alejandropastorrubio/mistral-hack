"""BOE consolidated legislation against pinned API captures (plan 1.3 Spain steps 1-6, 4.5)."""

import asyncio
import json
import unittest
from datetime import date
from urllib.parse import parse_qs

from despatch.factcheck import statute
from despatch.factcheck.packs import ES
from despatch.factcheck.statute import boe, xmlsafe
from despatch.factcheck.statute.cite import CitationRef
from despatch.factcheck.statute.http import USER_AGENT
from despatch.factcheck.statute_fixtures import BOE_API, JSON, XML, Router, boe_routes, fixture, reset_state

LEY12 = "BOE-A-2023-12203"
CP = "BOE-A-1995-25444"


def ley12_ref(*path, as_passed=False):
    return CitationRef("es", "ley", "Ley 12/2023", 2023, "12/2023", tuple(path), "artículo", "quote", as_passed)


def cp_ref(*path, as_passed=False):
    return CitationRef("es", "lo", "Ley Orgánica 10/1995", 1995, "10/1995", tuple(path), "artículo", "quote", as_passed)


def ley12_routes(block_id="a1-10", block="boe_bloque_ley_12_2023_a1-10.xml", meta="boe_meta_ley_12_2023.json"):
    return boe_routes(LEY12, search="boe_search_ley_12_2023.json", meta=meta, indice="boe_indice_ley_12_2023.json",
                      blocks={block_id: block})


def cp_routes(block_id, block, **extra):
    cp_search = json.loads(fixture("boe_search_any_3_2018.json"))  # shape only: one Estatal LO hit
    cp_search["data"][0].update({"identificador": CP, "numero_oficial": "10/1995"})
    routes = boe_routes(CP, meta="boe_meta_codigo_penal.json", indice="boe_indice_codigo_penal_trimmed.json",
                        blocks={block_id: block}, **extra)
    routes[BOE_API] = (200, JSON, json.dumps(cp_search).encode())
    return routes


def fetch(routes, reference, as_of):
    router = Router(routes)

    async def scenario():
        async with router.client(headers={"User-Agent": "Arco/0.1"}) as client:
            return await boe.fetch_block(client, reference, as_of)

    return asyncio.run(scenario()), router


def version_of(block_fixture, as_of):
    root = xmlsafe.parse(fixture(block_fixture))
    block = next(element for element in root.iter() if element.tag == "bloque")
    status, chosen = boe.choose_version(block, as_of)
    versions = [element for element in block if element.tag == "version"]
    return status, (versions.index(chosen) if chosen is not None else None), chosen


class QueryTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_ambito_estatal_always_in_query(self):
        for instrument in ("ley", "lo", "rdl", "rd", "rdleg", "orden"):
            with self.subTest(instrument=instrument):
                query = json.loads(boe.search_query(instrument, "1/2024"))["query"]["query_string"]["query"]
                self.assertIn("ambito@codigo:1", query)
                self.assertIn("numero_oficial:1/2024", query)
        self.assertIn("rango@codigo:1290", boe.search_query("lo", "3/2018"))
        self.assertEqual(boe.RANGO, {"ley": "1300", "lo": "1290", "rdl": "1320", "rd": "1340", "rdleg": "1310"})

    def test_requests_use_only_query_param_and_the_right_accept(self):
        outcome, router = fetch(ley12_routes(), ley12_ref("article", "18"), "2024-06-01")
        self.assertEqual(outcome.kind, "ok")
        search, *rest = router.requests
        self.assertEqual(set(parse_qs(search.url.query.decode())), {"query"})
        self.assertTrue(all(not request.url.query for request in rest))
        for request in router.requests:
            self.assertEqual(request.headers["user-agent"], USER_AGENT)
            expected = "application/xml" if "/texto/bloque/" in request.url.path else "application/json"
            self.assertEqual(request.headers["accept"], expected)
        self.assertNotIn(f"{BOE_API}/id/{LEY12}/texto", router.paths)  # never the full text
        self.assertFalse(any("/eli/" in path for path in router.paths))

    def test_pick_norm_needs_one_estatal_hit_of_the_rango(self):
        payload = json.loads(fixture("boe_search_any_1_2024.json"))
        self.assertEqual(boe.pick_norm(payload, "ley", "1/2024")["identificador"], "BOE-A-2024-11613")
        self.assertEqual(boe.pick_norm(payload, "lo", "1/2024")["identificador"], "BOE-A-2024-11776")
        self.assertEqual(boe.pick_norm(payload, "rd", "1/2024")["identificador"], "BOE-A-2024-519")
        self.assertIsNone(boe.pick_norm(payload, "rdl", "1/2024"))
        self.assertIsNone(boe.pick_norm(payload, "ley", "2/2024"))
        self.assertEqual(boe.pick_norm(json.loads(fixture("boe_search_any_5_2023.json")), "rdl", "5/2023")["identificador"],
                         "BOE-A-2023-15135")
        self.assertEqual(boe.pick_norm(json.loads(fixture("boe_search_any_2_2015.json")), "rdleg", "2/2015")["identificador"],
                         "BOE-A-2015-11430")
        self.assertIsNone(boe.pick_norm(json.loads(fixture("boe_search_ambiguous.json")), "ley", "12/2023"))
        autonomic = json.loads(fixture("boe_search_ley_12_2023.json"))
        autonomic["data"][0]["ambito"] = {"codigo": "2", "texto": "Autonómico"}
        self.assertIsNone(boe.pick_norm(autonomic, "ley", "12/2023"))

    def test_ambiguous_search_is_unresolved(self):
        routes = ley12_routes()
        routes[BOE_API] = (200, JSON, fixture("boe_search_ambiguous.json"))
        outcome, router = fetch(routes, ley12_ref("article", "18"), "2024-06-01")
        self.assertEqual((outcome.kind, outcome.reason), ("skip", "norm_unresolved"))
        self.assertEqual(len(router.requests), 1)


class DateTests(unittest.TestCase):
    def test_every_date_is_parsed_with_strptime(self):
        self.assertEqual(boe.boe_date("20230526"), date(2023, 5, 26))
        self.assertEqual(boe.boe_date("20260901T075958Z"), date(2026, 9, 1))
        for bad in ("2023-05-26", "20230230", "2023", "", None, "AAAAMMDD"):
            with self.subTest(value=bad):
                self.assertIsNone(boe.boe_date(bad))

    def test_unparseable_version_date_never_lets_a_version_through(self):
        root = xmlsafe.parse(fixture("boe_bloque_ley_12_2023_a1-10.xml").replace(b'fecha_vigencia="20230526"', b'fecha_vigencia="2023-05-26"'))
        block = next(element for element in root.iter() if element.tag == "bloque")
        self.assertEqual(boe.choose_version(block, date(2024, 6, 1)), ("skip", None))


class VersionTests(unittest.TestCase):
    def test_out_of_order_versions_sorted_by_vigencia_publicacion_order(self):
        # a181: the 1999 version precedes the 1995 original in document order.
        self.assertEqual(version_of("boe_bloque_cp_a181.xml", date(1999, 1, 1))[2].get("id_norma"), "BOE-A-1995-25444")
        self.assertEqual(version_of("boe_bloque_cp_a181.xml", date(2005, 1, 1))[2].get("id_norma"), "BOE-A-1999-9744")
        self.assertEqual(version_of("boe_bloque_cp_a181.xml", date(2022, 10, 1))[2].get("id_norma"), "BOE-A-2010-9953")
        self.assertEqual(version_of("boe_bloque_cp_a181.xml", date(2024, 1, 1))[2].get("id_norma"), "BOE-A-2023-10213")
        self.assertEqual(version_of("boe_bloque_cp_a183.xml", date(2021, 7, 1))[2].get("id_norma"), "BOE-A-2021-9347")

    def test_duplicate_vigencia_takes_the_later_one_in_document_order(self):
        status, index, chosen = version_of("boe_bloque_cp_a274.xml", date(2005, 1, 1))
        self.assertEqual((status, index, chosen.get("fecha_vigencia")), ("ok", 2, "20041001"))

    def test_both_dates_must_be_on_or_before_as_of(self):
        # Published 2022-09-07, in force 2022-10-07: between the two it is the vacatio wording, never "in force".
        self.assertEqual(version_of("boe_bloque_cp_a181.xml", date(2022, 9, 20))[2].get("id_norma"), "BOE-A-2010-9953")
        self.assertEqual(version_of("boe_bloque_cp_a181.xml", date(1995, 1, 1))[:2], ("absent", None))

    def test_retroactive_version_is_never_selected_before_its_publication(self):
        before = version_of("boe_bloque_retroactive_version.xml", date(2024, 3, 1))[2]
        self.assertEqual(before.get("id_norma"), LEY12)
        after = version_of("boe_bloque_retroactive_version.xml", date(2024, 7, 1))[2]
        self.assertEqual(after.get("id_norma"), "BOE-A-2024-99999")

    def test_text_cleaning(self):
        text, repealed = boe.version_text(version_of("boe_bloque_img_blockquote.xml", date(2024, 6, 1))[2])
        self.assertFalse(repealed)
        self.assertNotIn("data:image", text)
        self.assertNotIn("<img", text)
        self.assertTrue(text.startswith("Artículo 18."))
        self.assertTrue(text.endswith("Nota: Nota editorial: véase la disposición transitoria primera."))
        text, repealed = boe.version_text(version_of("boe_bloque_suprimido.xml", date(2025, 6, 1))[2])
        self.assertTrue(repealed)
        self.assertIn("(Suprimido)", text)


class GateTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def meta(self, name, **changes):
        return {**json.loads(fixture(name))["data"][0], **changes}

    def test_norm_gates(self):
        ley12 = self.meta("boe_meta_ley_12_2023.json")
        self.assertEqual(boe.norm_gate(ley12, date(2023, 5, 24)), ("absent", "published_after_as_of"))
        self.assertEqual(boe.norm_gate(ley12, date(2023, 5, 25)), ("vacatio", "not_yet_in_force"))
        self.assertEqual(boe.norm_gate(ley12, date(2023, 5, 26)), ("ok", ""))
        vacatio = self.meta("boe_meta_ley_12_2023_vacatio.json")
        self.assertEqual(boe.norm_gate(vacatio, date(2023, 6, 1)), ("vacatio", "not_yet_in_force"))
        derogated = self.meta("boe_meta_ley_30_1992_derogada.json")
        self.assertEqual(boe.norm_gate(derogated, date(2021, 4, 1)), ("ok", ""))
        self.assertEqual(boe.norm_gate(derogated, date(2021, 4, 2)), ("repealed", "derogated"))
        self.assertEqual(boe.norm_gate({**derogated, "fecha_derogacion": None}, date(2022, 1, 1)), ("skip", "derogation_date_unknown"))
        self.assertEqual(boe.norm_gate({**ley12, "fecha_publicacion": "2023-05-25"}, date(2024, 1, 1)), ("skip", "date_unparseable"))
        self.assertEqual(boe.norm_gate({**ley12, "estatus_anulacion": "S"}, date(2024, 1, 1)), ("skip", "annulled"))

    def test_published_after_as_of_makes_no_block_request(self):
        outcome, router = fetch(ley12_routes(), ley12_ref("article", "18"), "2023-05-01")
        self.assertEqual((outcome.kind, outcome.reason), ("absent", "published_after_as_of"))
        self.assertFalse(any("/texto/" in path for path in router.paths))


class BlockTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_article_18_resolves_through_the_index(self):
        outcome, router = fetch(ley12_routes(), ley12_ref("article", "18", "2"), "2024-06-01")
        self.assertEqual(outcome.kind, "ok")
        self.assertIn(f"{BOE_API}/id/{LEY12}/texto/bloque/a1-10", router.paths)
        self.assertFalse(any(path.endswith("/bloque/a18") for path in router.paths))  # ids are not article numbers
        item = outcome.item
        self.assertEqual(item["url"], "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a1-10")
        self.assertEqual(item["label"], "Ley 12/2023, art. 18.2 (texto vigente a 2024-06-01)")
        self.assertEqual(item["publisher"], "Boletín Oficial del Estado")
        self.assertTrue(item["text"].startswith("Artículo 18. Declaración de zonas de mercado residencial tensionado."))
        legal = item["legal"]
        self.assertEqual((legal["legal_kind"], legal["legal_status"], legal["valid_from"], legal["published"]),
                         ("statute_es", "in_force", "2023-05-26", "2023-05-25"))
        self.assertFalse(legal["context_only"] or legal["vacatio_gap"] or legal["retrospective_effect"])
        self.assertIsNone(legal["valid_to"])

    def test_disposicion_adicional(self):
        outcome, _ = fetch(ley12_routes("da-3", "boe_bloque_ley_12_2023_da-3.xml"), ley12_ref("disposicion", "adicional", "3"), "2024-06-01")
        self.assertEqual((outcome.kind, outcome.item["legal"]["provision"]), ("ok", "DA 3ª"))
        self.assertTrue(outcome.item["url"].endswith("#da-3"))

    def test_block_id_needs_one_exact_title(self):
        blocks = [{"id": "a1-10", "titulo": "Artículo 18"}, {"id": "a1-11", "titulo": "Artículo 18 bis"},
                  {"id": "a2", "titulo": "Artículo 180"}]
        self.assertEqual(boe.block_id_for(blocks, ("article", "18")), "a1-10")
        self.assertEqual(boe.block_id_for(blocks, ("article", "18bis")), "a1-11")
        self.assertIsNone(boe.block_id_for(blocks, ("article", "19")))
        self.assertIsNone(boe.block_id_for(blocks + [{"id": "x", "titulo": "Artículo 18."}], ("article", "18")))

    def test_vacatio_norm_is_context_only(self):
        outcome, _ = fetch(ley12_routes(meta="boe_meta_ley_12_2023_vacatio.json"), ley12_ref("article", "18"), "2023-06-01")
        legal = outcome.item["legal"]
        self.assertEqual((legal["legal_status"], legal["context_only"]), ("vacatio", True))
        self.assertIn("aún no en vigor", outcome.item["label"])

    def test_suprimido_is_repealed(self):
        outcome, _ = fetch(ley12_routes(block="boe_bloque_suprimido.xml"), ley12_ref("article", "18"), "2025-06-01")
        self.assertEqual(outcome.item["legal"]["legal_status"], "repealed")
        self.assertIn("(derogado a 2025-06-01)", outcome.item["label"])

    def test_error_pages_are_rejected(self):
        for reply in ((200, "text/html;charset=utf-8", fixture("boe_eli_error_page.html")),
                      (404, XML, fixture("boe_bloque_404.xml")), (400, XML, fixture("boe_bloque_400_json_accept.xml")),
                      (200, XML, fixture("boe_bloque_404.xml"))):
            reset_state()
            with self.subTest(status=reply[0], kind=reply[1]):
                routes = ley12_routes()
                routes[f"{BOE_API}/id/{LEY12}/texto/bloque/a1-10"] = reply
                outcome, _ = fetch(routes, ley12_ref("article", "18"), "2024-06-01")
                self.assertEqual((outcome.kind, outcome.reason), ("skip", "bloque"))

    def test_lookups_are_cached_but_blocks_are_not(self):
        routes = ley12_routes()
        router = Router(routes)

        async def twice():
            async with router.client() as client:
                for as_of in ("2024-06-01", "2025-01-01"):
                    await boe.fetch_block(client, ley12_ref("article", "18"), as_of)

        asyncio.run(twice())
        self.assertEqual(router.paths.count(BOE_API), 1)
        self.assertEqual(router.paths.count(f"{BOE_API}/id/{LEY12}/texto/bloque/a1-10"), 2)


A183TER = f"{BOE_API}/id/{CP}/texto/bloque/a183ter"


def a183ter_routes(lo14="boe_meta_lo_14_2022.json"):
    routes = cp_routes("a183ter", "boe_bloque_cp_a183ter.xml", analisis="boe_analisis_codigo_penal_trimmed.json")
    routes.update(boe_routes("BOE-A-2022-14630", meta="boe_meta_lo_10_2022.json"))
    if lo14:
        routes.update(boe_routes("BOE-A-2022-21800", meta=lo14))
    return routes


class CaducidadTests(unittest.TestCase):
    """a183ter: `fecha_caducidad` is the PUBLICATION of LO 10/2022 (2022-09-07); its wording stays in force until
    that law's entrada en vigor (2022-10-07)."""

    def setUp(self):
        reset_state()

    def test_before_caducidad_needs_no_analysis(self):
        outcome, router = fetch(a183ter_routes(), cp_ref("article", "183ter"), "2022-06-01")
        self.assertEqual(outcome.kind, "ok")
        self.assertFalse(outcome.item["legal"]["vacatio_gap"])
        self.assertFalse(any(path.endswith("/analisis") for path in router.paths))
        self.assertEqual(outcome.item["url"], "https://www.boe.es/buscar/act.php?id=BOE-A-1995-25444#a183ter")

    def test_vacatio_gap_keeps_the_old_wording_via_analisis(self):
        outcome, router = fetch(a183ter_routes(), cp_ref("article", "183ter"), "2022-09-20")
        self.assertEqual(outcome.kind, "ok")
        legal = outcome.item["legal"]
        self.assertTrue(legal["vacatio_gap"])
        self.assertEqual((legal["legal_status"], legal["amending_norm"]), ("in_force", "BOE-A-2015-3439"))
        self.assertIn("modificación publicada pendiente de entrada en vigor", outcome.item["label"])
        self.assertIn(f"{BOE_API}/id/{CP}/analisis", router.paths)
        # Only the 2022 posteriores that can concern art. 183 ter are checked (LO 14/2022 and LO 10/2022).
        checked = sorted(path.split("/id/")[1].split("/")[0] for path in router.paths
                         if path.endswith("/metadatos") and CP not in path)
        self.assertEqual(checked, ["BOE-A-2022-14630", "BOE-A-2022-21800"])

    def test_after_the_amending_law_is_in_force_the_block_is_absent(self):
        outcome, _ = fetch(a183ter_routes(), cp_ref("article", "183ter"), "2022-10-07")
        self.assertEqual((outcome.kind, outcome.reason), ("absent", "block_expired"))

    def test_unresolved_or_ambiguous_amending_norm_is_absent(self):
        missing, _ = fetch(a183ter_routes(lo14=None), cp_ref("article", "183ter"), "2022-09-20")
        self.assertEqual((missing.kind, missing.reason), ("absent", "block_expired"))
        twin = json.loads(fixture("boe_meta_lo_14_2022.json"))
        twin["data"][0]["fecha_publicacion"] = "20220907"
        routes = a183ter_routes()
        routes[f"{BOE_API}/id/BOE-A-2022-21800/metadatos"] = (200, JSON, json.dumps(twin).encode())
        ambiguous, _ = fetch(routes, cp_ref("article", "183ter"), "2022-09-20")
        self.assertEqual((ambiguous.kind, ambiguous.reason), ("absent", "block_expired"))
        no_analysis = a183ter_routes()
        del no_analysis[f"{BOE_API}/id/{CP}/analisis"]
        unresolved, _ = fetch(no_analysis, cp_ref("article", "183ter"), "2022-09-20")
        self.assertEqual((unresolved.kind, unresolved.reason), ("absent", "block_expired"))

    def test_may_amend(self):
        self.assertTrue(boe.may_amend("SE MODIFICA , SE SUPRIME y SE AÑADE determinados preceptos", ("article", "183ter")))
        self.assertTrue(boe.may_amend("SE MODIFICA los arts. 132, 173, 178 a 181 y 189 bis", ("article", "180")))
        self.assertTrue(boe.may_amend("SE MODIFICA los arts. 132, 173, 178 a 181 y 189 bis", ("article", "189bis")))
        self.assertFalse(boe.may_amend("SE MODIFICA los arts. 132, 173, 178 a 181 y 189 bis", ("article", "189")))
        self.assertFalse(boe.may_amend("SE MODIFICA el art. 177 bis.4", ("article", "183ter")))


class LegalEvidenceTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_spanish_claim_through_the_facade(self):
        router = Router(ley12_routes())

        async def scenario():
            async with router.client() as client:
                return await statute.legal_evidence(client, {"quote": "El artículo 18 de la Ley 12/2023 permite declarar zonas tensionadas."},
                                                    None, "2024-06-01", pack=ES)

        items = asyncio.run(scenario())
        self.assertEqual([item["url"] for item in items], ["https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a1-10"])
        self.assertTrue(all(request.url.host == "www.boe.es" for request in router.requests))


class OriginalWordingTests(unittest.TestCase):
    """An explicit request for the original wording gets the norm's own first version, never a later revision."""

    def setUp(self):
        reset_state()

    def test_original_request_reads_the_norms_own_version(self):
        outcome, _ = fetch(cp_routes("a181", "boe_bloque_cp_a181.xml"), cp_ref("article", "181", as_passed=True), "2024-06-01")
        self.assertEqual(outcome.kind, "ok")
        self.assertIn("castigado como culpable de abuso sexual con la pena de multa", outcome.item["text"])
        self.assertEqual(outcome.item["legal"]["version"], "original")
        self.assertEqual(outcome.item["legal"]["amending_norm"], CP)
        self.assertEqual(outcome.item["legal"]["valid_from"], "1996-05-24")
        self.assertTrue(outcome.item["label"].endswith("(redacción original)"))
        current, _ = fetch(cp_routes("a181", "boe_bloque_cp_a181.xml"), cp_ref("article", "181"), "2024-06-01")
        self.assertNotEqual(current.item["text"], outcome.item["text"])  # the point-in-time text is a later revision

    def test_block_added_by_a_later_law_has_no_original_wording(self):
        outcome, _ = fetch(cp_routes("a183ter", "boe_bloque_cp_a183ter.xml"), cp_ref("article", "183ter", as_passed=True),
                           "2024-06-01")
        self.assertEqual((outcome.kind, outcome.item), ("absent", None))

    def test_original_published_after_as_of_is_absent(self):
        root = xmlsafe.parse(fixture("boe_bloque_cp_a181.xml"))
        block = next(element for element in root.iter() if element.tag == "bloque")
        self.assertEqual(boe.original_version(block, CP, date(1995, 11, 1)), ("absent", None))
        status, version = boe.original_version(block, CP, date(1996, 1, 1))
        self.assertEqual((status, version.get("id_norma")), ("vacatio", CP))


class SpanishPinpointTests(unittest.TestCase):
    """apartado/letra pinpoints are verified against the block text before they are shown."""

    def setUp(self):
        reset_state()

    def test_existing_apartado_and_letra(self):
        outcome, _ = fetch(ley12_routes(), ley12_ref("article", "18", "3", "b"), "2024-06-01")
        legal = outcome.item["legal"]
        self.assertEqual((legal["provision"], legal["pinpoint"]), ("art. 18.3.b)", "3/b"))
        start, end = legal["pinpoint_span"]
        self.assertTrue(outcome.item["text"][start:end].startswith("b) Que el pr"))
        self.assertIn("art. 18.3.b)", outcome.item["label"])

    def test_nonexistent_pinpoints_are_never_asserted(self):
        for path, shown, unverified in ((("18", "9"), "art. 18", "9"), (("18", "2", "z"), "art. 18.2", "z"),
                                        (("18", "6", "a"), "art. 18.6", "a")):
            with self.subTest(path=path):
                reset_state()
                outcome, _ = fetch(ley12_routes(), ley12_ref("article", *path), "2024-06-01")
                self.assertEqual(outcome.item["legal"]["provision"], shown)
                self.assertEqual(outcome.item["legal"]["pinpoint_unverified"], unverified)
                self.assertIn(f"{shown} (texto vigente", outcome.item["label"])

    def test_pinpoint_spans_skip_editorial_notes(self):
        spans = boe.pinpoint_spans("Artículo 1.\n1. Uno.\na) Letra a.\nNota: a) no es una letra.\n2. Dos.")
        self.assertEqual(set(spans), {"1", "1/a", "2"})

    def test_hot_cache_keeps_each_letra_label(self):
        router = Router(ley12_routes())

        async def scenario(cited):
            async with router.client() as client:
                return await statute.legal_evidence(client, {"quote": f"El artículo {cited} de la Ley 12/2023 lo permite."},
                                                    None, "2024-06-01", pack=ES)

        labels = [asyncio.run(scenario(cited))[0]["legal"]["provision"] for cited in ("18.2.a)", "18.2.b)", "18.2.a)")]
        self.assertEqual(labels, ["art. 18.2.a)", "art. 18.2.b)", "art. 18.2.a)"])


if __name__ == "__main__":
    unittest.main()
