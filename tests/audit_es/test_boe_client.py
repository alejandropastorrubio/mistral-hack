"""BOE client (R1, R4, R5, R8, R10, R12), relations, the AEAT adapter and the Stage 1 fixture ingest. Offline."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from despatch.audit.es import config, ingest, relations
from despatch.audit.es.boe_client import (
    BoeClient,
    BoeError,
    BoeHTTPError,
    FixtureMissingError,
    FixtureTransport,
    HttpCache,
    HttpFetcher,
    ListIntegrityError,
    MimeNotSupportedError,
    ResponseTooLargeError,
    as_list,
    is_correction_title,
    sumario_items,
    ymd,
)
from despatch.audit.es.sources import aeat
from despatch.audit.es.store import Store

CORPUS = Path(__file__).resolve().parent / "fixtures" / "corpus"
CONS = config.BOE_CONSOLIDADA
LIRPF, CC, LGSS, LAU, RDL = ("BOE-A-2006-20764", "BOE-A-1889-4763", "BOE-A-2015-11724", "BOE-A-1994-26003",
                             "BOE-A-2026-20480")


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _client(handler, **kw) -> tuple[BoeClient, FakeClock]:
    fake = FakeClock()
    kw.setdefault("min_interval", 0.0)
    fetcher = HttpFetcher(transport=httpx.MockTransport(handler), sleep=fake.sleep, clock=fake.clock, **kw)
    return BoeClient(fetcher), fake


def _fixture_client() -> BoeClient:
    return BoeClient.from_fixtures(CORPUS)


class NormalisationTest(unittest.TestCase):
    def test_as_list(self):
        self.assertEqual(as_list(None), [])
        self.assertEqual(as_list(""), [])
        self.assertEqual(as_list({"a": 1}), [{"a": 1}])
        self.assertEqual(as_list([1, 2]), [1, 2])
        self.assertEqual(as_list([]), [])

    def test_dates_from_different_endpoints_compare_only_after_ymd(self):
        list_raw, indice_raw = "20261125T120000Z", "20261125"     # S1/S2 vs S4 (R5)
        self.assertNotEqual(list_raw, indice_raw)
        self.assertEqual(ymd(list_raw), ymd(indice_raw))
        self.assertEqual(ymd("2026-11-25"), "20261125")
        for bad in (None, "", "ayer", "2026"):
            self.assertIsNone(ymd(bad))

    def test_correction_titles(self):
        self.assertTrue(is_correction_title("Corrección de errores de la Ley 1/2026"))
        self.assertTrue(is_correction_title("  CORRECCIÓN DE ERRATAS del Real Decreto"))
        self.assertFalse(is_correction_title("Ley 1/2026, de corrección de errores"))
        self.assertFalse(is_correction_title(None))


class PaginationTest(unittest.TestCase):
    def test_r1_pages_until_empty(self):
        pages = {0: [{"identificador": f"BOE-A-2026-{i}"} for i in range(3)],
                 3: [{"identificador": "BOE-A-2026-9"}], 6: []}
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            q = dict(request.url.params)
            seen.append((q["offset"], q["limit"]))
            return httpx.Response(200, json={"status": {"code": "200"}, "data": pages[int(q["offset"])]})

        client, _ = _client(handler)
        rows, lengths = client.list_all(3)
        self.assertEqual(lengths, [3, 1])
        self.assertEqual(len(rows), 4)
        self.assertEqual(seen, [("0", "3"), ("3", "3"), ("6", "3")])    # always ends on an empty page

    def test_duplicates_fail(self):
        def handler(request):
            offset = int(request.url.params["offset"])
            data = [] if offset >= 4 else [{"identificador": "BOE-A-1"}, {"identificador": f"BOE-A-{offset}"}]
            return httpx.Response(200, json={"data": data})

        client, _ = _client(handler)
        with self.assertRaises(ListIntegrityError):
            client.list_all(2)

    def test_from_to_are_validated_and_sent(self):
        self.assertIn("from=20261207&to=20261207", BoeClient.list_url(0, 10, "20261207", "20261207"))
        with self.assertRaises(ValueError):
            BoeClient.list_url(0, 10, "2026-12-07")
        with self.assertRaises(ValueError):
            next(BoeClient(HttpFetcher(transport=httpx.MockTransport(lambda r: None))).iter_list_pages(0))


class ErrorHandlingTest(unittest.TestCase):
    def test_mime_400_is_fatal_and_not_retried(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(400, content=(CORPUS / "boe" / "error_400_mime.json").read_bytes())

        client, fake = _client(handler)
        with self.assertRaises(MimeNotSupportedError):
            client.texto_xml(LIRPF)
        self.assertEqual(len(calls), 1)
        self.assertEqual(fake.sleeps, [])

    def test_5xx_backoff_then_success(self):
        statuses = [503, 502, 200]

        def handler(request):
            return httpx.Response(statuses.pop(0), json={"data": [{"x": 1}]})

        client, fake = _client(handler)
        self.assertEqual(client.metadatos(LIRPF), {"x": 1})
        self.assertEqual(fake.sleeps, [1.0, 2.0])

    def test_5xx_gives_up(self):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(500, text="boom")

        client, fake = _client(handler, max_retries=2)
        with self.assertRaises(BoeHTTPError) as ctx:
            client.metadatos(LIRPF)
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(len(calls), 3)
        self.assertEqual(fake.sleeps, [1.0, 2.0])

    def test_transport_errors_are_retried(self):
        attempts = []

        def handler(request):
            attempts.append(1)
            if len(attempts) == 1:
                raise httpx.ConnectError("reset", request=request)
            return httpx.Response(200, json={"data": []})

        client, fake = _client(handler)
        self.assertEqual(client.analisis(LIRPF), {})
        self.assertEqual(len(attempts), 2)

    def test_other_4xx_not_retried(self):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(403, text="Access Denied")

        client, _ = _client(handler)
        with self.assertRaises(BoeHTTPError):
            client.metadatos(LIRPF)
        self.assertEqual(len(calls), 1)

    def test_sumario_404_is_no_issue(self):
        client = _fixture_client()
        self.assertIsNone(client.sumario("20261206"))    # Sunday (R10)
        with self.assertRaises(ValueError):
            client.sumario("2026-12-06")

    def test_envelope_error_status(self):
        client, _ = _client(lambda r: httpx.Response(200, json={"status": {"code": "500", "text": "x"}, "data": []}))
        with self.assertRaises(BoeError):
            client.metadatos(LIRPF)


class StreamingCapTest(unittest.TestCase):
    def test_body_over_cap_aborts(self):
        client, _ = _client(lambda r: httpx.Response(200, content=b"x" * 5000))
        with self.assertRaises(ResponseTooLargeError):
            client.fetcher.get("https://www.boe.es/big", "list", max_bytes=1000)

    def test_declared_length_over_cap_aborts(self):
        def handler(request):
            return httpx.Response(200, headers={"content-length": str(10 ** 9)}, content=b"")

        client, _ = _client(handler)
        with self.assertRaises(ResponseTooLargeError):
            client.fetcher.get("https://www.boe.es/big", "texto")

    def test_act_page_cap_is_large_enough_for_codigo_civil(self):
        self.assertGreater(config.max_bytes_for("act_html"), 3_883_532)


class PolitenessTest(unittest.TestCase):
    def test_requests_are_spaced_to_five_per_second(self):
        client, fake = _client(lambda r: httpx.Response(200, json={"data": []}), min_interval=0.2)
        for _ in range(3):
            client.metadatos(LIRPF)
        self.assertEqual(len(fake.sleeps), 2)
        for s in fake.sleeps:
            self.assertAlmostEqual(s, 0.2)
        self.assertEqual(config.MAX_REQUESTS_PER_SECOND, 5.0)


class CacheTest(unittest.TestCase):
    def test_cache_hit_avoids_network_and_is_logged(self):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text="<p>hola</p>")

        with tempfile.TemporaryDirectory() as tmp:
            client, _ = _client(handler, cache=HttpCache(tmp))
            f = client.fetcher
            first = f.get(config.AEAT_RENTA_2025_URL, "aeat_html", use_cache=True)
            second = f.get(config.AEAT_RENTA_2025_URL, "aeat_html", use_cache=True)
            self.assertEqual(len(calls), 1)
            self.assertFalse(first.from_cache)
            self.assertTrue(second.from_cache)
            self.assertEqual(second.text(), "<p>hola</p>")
            self.assertEqual([e["cached"] for e in f.http_log], [False, True])
            f.get(config.AEAT_RENTA_2025_URL, "aeat_html", use_cache=True, refresh=True)
            self.assertEqual(len(calls), 2)
            for body in Path(tmp).glob("*.body"):
                body.write_bytes(b"tampered")
            f.get(config.AEAT_RENTA_2025_URL, "aeat_html", use_cache=True)
            self.assertEqual(len(calls), 3)     # corrupt entry ignored

    def test_truncated_body_is_never_cached(self):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(200, content=b"x" * 5000)

        with tempfile.TemporaryDirectory() as tmp:
            client, _ = _client(handler, cache=HttpCache(tmp))
            first = client.fetcher.get(config.AEAT_RENTA_2025_URL, "aeat_html", use_cache=True, max_bytes=1000,
                                       truncate=True)
            self.assertEqual((first.truncated, len(first.body)), (True, 1000))
            again = client.fetcher.get(config.AEAT_RENTA_2025_URL, "aeat_html", use_cache=True, max_bytes=1000,
                                       truncate=True)
            self.assertFalse(again.from_cache)
            self.assertEqual(len(calls), 2)
            self.assertEqual(list(Path(tmp).glob("*.body")), [])

    def test_http_log_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "http.jsonl"
            client, _ = _client(lambda r: httpx.Response(200, json={"data": []}), log_path=log_path)
            client.metadatos(LIRPF)
            entry = json.loads(log_path.read_text().splitlines()[0])
            self.assertEqual(entry["host"], "www.boe.es")
            self.assertEqual(entry["endpoint"], "metadatos")


class FixtureTransportTest(unittest.TestCase):
    def test_r4_emulation(self):
        client = _fixture_client()
        with self.assertRaises(MimeNotSupportedError):
            client.fetcher.get(f"{CONS}/id/{LIRPF}/texto", "list")      # JSON Accept on an XML-only endpoint
        self.assertTrue(client.texto_xml(LIRPF).startswith(b"<?xml"))

    def test_unknown_url_fails_loudly(self):
        client = _fixture_client()
        with self.assertRaises(FixtureMissingError):
            client.metadatos("BOE-A-1999-1")

    def test_every_manifest_file_exists_and_is_labelled(self):
        manifest = json.loads((CORPUS / "manifest.json").read_text("utf-8"))
        self.assertIn("SYNTHETIC", manifest["_fixture"])
        transport = FixtureTransport(CORPUS)
        for entry in manifest["entries"]:
            path = CORPUS / entry["file"]
            self.assertTrue(path.is_file(), entry["file"])
            self.assertIn(b"SYNTHETIC", path.read_bytes()[:600], entry["file"])
            config.check_url_allowed(entry["url"])
        self.assertEqual(len(transport.entries), len(manifest["entries"]))


class SumarioTest(unittest.TestCase):
    def test_list_and_dict_shapes(self):
        client = _fixture_client()
        listed = sumario_items(client.sumario("20261208"))
        self.assertEqual([i["identificador"] for i in listed], ["BOE-A-2026-21001", "BOE-A-2026-21002",
                                                                 "BOE-A-2026-21003"])
        self.assertEqual([i["is_correction"] for i in listed], [False, True, False])
        self.assertEqual(listed[0]["epigrafe"], "Arrendamientos urbanos")
        self.assertIsNone(listed[2]["epigrafe"])                       # item directly under departamento
        single = sumario_items(client.sumario("20261209"))
        self.assertEqual(len(single), 1)
        self.assertTrue(single[0]["is_correction"])
        self.assertEqual(sumario_items(None), [])


class RelationsTest(unittest.TestCase):
    def test_references_across_dict_and_list_shapes(self):
        client = _fixture_client()
        counts = {}
        for ident in (LIRPF, CC, LGSS, LAU, RDL):
            refs = list(relations.iter_references(client.analisis(ident)))
            counts[ident] = len(refs)
            for r in refs:
                self.assertIn(r["direction"], ("anterior", "posterior"))
                self.assertTrue(r["relacion_codigo"].isdigit())
        self.assertEqual(counts, {LIRPF: 8, CC: 5, LGSS: 3, LAU: 4, RDL: 2})

    def test_boe_t_targets_kept(self):
        refs = list(relations.iter_references(_fixture_client().analisis(CC)))
        self.assertIn("BOE-T-2099-999", [r["id_norma"] for r in refs])

    def test_materias_and_notas(self):
        client = _fixture_client()
        self.assertEqual(len(list(relations.iter_materias(client.analisis(LGSS)))), 2)    # wrapped {"materia": [...]}
        self.assertEqual(len(list(relations.iter_materias(client.analisis(CC)))), 1)      # single dict
        self.assertEqual(len(list(relations.iter_notas(client.analisis(LAU)))), 1)        # single dict
        self.assertEqual(len(list(relations.iter_notas(client.analisis(LIRPF)))), 2)

    def test_por_resolucion(self):
        self.assertTrue(relations.por_resolucion(", por Resolución de 26 de noviembre de 2026, del Congreso"))
        self.assertTrue(relations.por_resolucion("por resolucion de 1 de enero"))
        self.assertFalse(relations.por_resolucion("el art. 10, por Real Decreto-ley 30/2026"))
        self.assertFalse(relations.por_resolucion("la Resolución de 3 de mayo"))
        self.assertFalse(relations.por_resolucion(None))

    def test_builtin_scope(self):
        scope = lambda t: relations.extract_scope(t, use_xrefs=False)     # noqa: E731
        self.assertEqual(scope("los arts. 127 a 130 y la disposición transitoria primera, por Ley 11/1981"),
                         ["art. 127 a 130", "disposición transitoria primera"])
        self.assertEqual(scope("los arts. 99.2 y 101.3, la disposición adicional primera y el anexo II"),
                         ["art. 99.2 y 101.3", "disposición adicional primera", "anexo II"])
        self.assertEqual(scope("el art. 19.2 f)"), ["art. 19.2 f)"])
        self.assertEqual(scope("el art. 12 bis"), ["art. 12 bis"])
        self.assertEqual(scope(", por Resolución de 26 de noviembre de 2026 (Ref. BOE-A-2026-20526)."), [])
        self.assertEqual(scope("el Real Decreto Legislativo 3/2004, de 5 de marzo (Ref. BOE-A-2004-4456)."), [])
        self.assertEqual(scope(""), [])
        self.assertEqual(scope(None), [])

    def test_dictionary_requires_detector_codes(self):
        client = _fixture_client()
        store = Store(":memory:")
        d = relations.load_relation_dictionary(client, store)
        self.assertEqual(d.label("posterior", "210"), "SE DEROGA")
        self.assertEqual(d.label("anterior", "270"), "MODIFICA")
        self.assertEqual(len(store.relation_codes("anterior")), len(relations.DETECTOR_RELATION_CODES))
        with self.assertRaises(relations.MissingRelationCodesError):
            d.require({"210", "999"})
        self.assertEqual(relations.RelationDictionary.from_store(store), d)


class AeatTest(unittest.TestCase):
    URL = config.AEAT_RENTA_2025_URL

    def test_sections_follow_cms_anchors(self):
        html = (CORPUS / "aeat" / "renta2025_100.html").read_text("utf-8")
        sections = aeat.parse_sections(html, self.URL)
        self.assertEqual([s.heading for s in sections], ["Gastos deducibles", "Retenciones",
                                                         "Reducción por arrendamiento de vivienda"])
        self.assertTrue(all("VgnVCM" in s.anchor_id for s in sections))
        self.assertEqual(sections[0].deep_link, f"{self.URL}#{sections[0].anchor_id}")
        joined = "\n".join(s.text for s in sections)
        for absent in ("tracking", "color: red", "Zona privada", "Aviso legal"):
            self.assertNotIn(absent, joined)
        self.assertIn("Ejemplo: ingresos de 9.000 euros", sections[0].text)      # layout div is not a section
        self.assertIn("artículo 19.2 f) de la Ley del IRPF. Importe en euros: 1.500€.", sections[2].text)

    def test_preamble_optional(self):
        html = (CORPUS / "aeat" / "renta2025_100.html").read_text("utf-8")
        with_pre = aeat.parse_sections(html, self.URL, keep_preamble=True)
        self.assertEqual(with_pre[0].anchor_id, "_preambulo")
        self.assertIn("Capítulo 4", with_pre[0].text)

    def test_chapter_links(self):
        html = (CORPUS / "aeat" / "iva2026_index.html").read_text("utf-8")
        links = aeat.chapter_links(html, config.AEAT_IVA_2026_URL)
        base = "https://sede.agenciatributaria.gob.es/Sede/ayuda/26manual/IVA/"
        self.assertEqual(links, [base + "capitulo-01.html", base + "capitulo-02.html"])

    def test_chapter_label_handles_alternate_manual_layout(self):
        html = '<a href="/manuales/iva-2026/ch1.html"><b>Capítulo</b> 1. Introducción</a>'
        self.assertEqual(aeat.chapter_links(html, config.AEAT_IVA_2026_URL),
                         ["https://sede.agenciatributaria.gob.es/manuales/iva-2026/ch1.html"])

    def test_ingest_manual_fetches_each_page_once(self):
        client = _fixture_client()
        store = Store(":memory:")
        sections = aeat.ingest_manual(client.fetcher, store, "iva2026")
        self.assertEqual(len(sections), 4)
        rows = store.external_docs("aeat_iva_2026")
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["lane"] for r in rows}, {"B"})
        self.assertTrue(all("AEAT" in r["attribution"] for r in rows))
        urls = [e["url"] for e in client.fetcher.http_log]
        self.assertEqual(len(urls), len(set(urls)))


class FixtureIngestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = ingest.load_fixture_corpus()

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def test_counts(self):
        s = self.store
        self.assertEqual(s.count("norma"), 5)
        self.assertEqual(s.count("bloque"), 26)
        self.assertEqual(s.count("version"), 36)
        self.assertEqual(s.count("version_fts"), 36)
        self.assertEqual(s.count("relacion"), 22)
        self.assertEqual(s.count("norma_diario"), 4)
        self.assertEqual(s.count("external_doc"), 7)
        self.assertEqual(s.count("ingest_error"), 0)

    def test_norma_columns(self):
        cc = self.store.norma(CC)
        self.assertIsNone(cc["numero_oficial"])                        # R6: Código Civil has none
        self.assertEqual(cc["ambito_texto"], "Estatal")
        self.assertEqual(cc["rango_texto"], "Real Decreto")
        self.assertEqual(cc["fecha_actualizacion"], "20260907T101500Z")
        self.assertEqual(cc["fecha_actualizacion_ymd"], "20260907")
        self.assertEqual(cc["estatus_derogacion"], "N")
        self.assertEqual(json.loads(cc["list_json"])["identificador"], CC)
        lau = self.store.norma(LAU)                                     # metadatos served as a dict
        self.assertEqual(lau["estatus_anulacion"], "N")
        self.assertEqual(self.store.norma(RDL)["vigencia_agotada"], "S")
        self.assertEqual(self.store.norma(LGSS)["estado_consolidacion_texto"], "Desactualizado")

    def test_snapshot(self):
        snap = self.store.latest_snapshot()
        self.assertEqual(snap["run_id"], "fixture-run-1")
        self.assertEqual(snap["corpus_count"], 5)
        self.assertEqual(snap["flagship_blocks"], 26)
        self.assertEqual(snap["flagship_expired_blocks"], 2)
        self.assertEqual(len(snap["list_sha256"]), 64)

    def test_blocks_keep_indice_metadata_and_xml_expiry(self):
        rows = {r["id_bloque"]: r for r in self.store.bloques(CC)}
        self.assertEqual(rows["sprimera"]["fecha_caducidad"], "19810708")
        self.assertEqual(rows["sprimera"]["fecha_actualizacion"], "19810708")
        self.assertEqual(rows["primera-2"]["parent_heading"], "Disposiciones adicionales")
        self.assertEqual([r["ordinal"] for r in self.store.bloques(CC)], list(range(11)))
        self.assertTrue(rows["a1"]["url"].endswith("/texto/bloque/a1"))

    def test_relations_scope_and_por_resolucion(self):
        rdl = self.store.relaciones(RDL, "210")
        self.assertEqual(len(rdl), 1)
        self.assertEqual(rdl[0]["por_resolucion"], 1)
        self.assertEqual(json.loads(rdl[0]["scope_json"]), [])          # whole-norm repeal
        partial = self.store.relaciones(LGSS, "210")
        posterior = [r for r in partial if r["direction"] == "posterior"]
        self.assertTrue(json.loads(posterior[0]["scope_json"]))          # partial repeal names articles

    def test_in_force_queries(self):
        a24 = self.store.version_in_force(LIRPF, "a24", "20261208")
        self.assertEqual((a24["seq"], a24["fecha_vigencia"], a24["tipo"]), (1, "20261002", "precepto"))
        self.assertIsNone(self.store.version_in_force(CC, "sprimera", "20261208"))

    def test_every_request_is_served_offline_from_allowlisted_hosts(self):
        client = _fixture_client()
        ingest.load_fixture_corpus(Store(":memory:"), client=client).close()
        transport = client.fetcher.transport
        self.assertIsInstance(transport, FixtureTransport)
        log = client.fetcher.http_log
        self.assertEqual(len(log), len(transport.requests))
        self.assertTrue({e["host"] for e in log} <= config.MVP_ALLOWED_HOSTS)
        self.assertFalse(any(config.is_blocked_host(e["host"]) for e in log))
        client.close()

    def test_sync_repulls_changed_norms(self):
        store = ingest.load_fixture_corpus(Store(":memory:"))
        client = _fixture_client()
        report = ingest.ingest_sync(client, store, "20261208", "20261208", page_size=3, run_id="sync-1",
                                    on="20261208")
        self.assertEqual(report.changed, [LIRPF])
        self.assertEqual(report.sweep.done, [LIRPF])
        self.assertEqual(report.texts.norms, [LIRPF])
        self.assertEqual(store.norma(LIRPF)["fecha_actualizacion_ymd"], "20261208")
        self.assertEqual(store.count("norma"), 5)
        hosts = {e["host"] for e in client.fetcher.http_log}
        self.assertEqual(hosts, {"www.boe.es"})
        store.close()

    def test_sweep_records_failures_and_continues(self):
        def handler(request):
            if LAU in str(request.url):
                return httpx.Response(404, text="no existe")
            return httpx.Response(200, json={"data": [{"estatus_derogacion": "N"}]})

        client, _ = _client(handler)
        store = Store(":memory:")
        report = ingest.ingest_sweep(client, store, [LIRPF, LAU, CC], run_id="r")
        self.assertEqual(report.done, [LIRPF, CC])
        self.assertIn(LAU, report.failed)
        self.assertEqual(store.count("ingest_error"), 1)
        again = ingest.ingest_sweep(client, store, [LIRPF, LAU, CC], only_missing=True)
        self.assertEqual(again.skipped, [LIRPF, CC])

    def test_sweep_stops_on_mime_error(self):
        client, _ = _client(lambda r: httpx.Response(400, json={"status": {"text": "No soportado ningún mime type"}}))
        with self.assertRaises(MimeNotSupportedError):
            ingest.ingest_sweep(client, Store(":memory:"), [LIRPF])

    def test_texts_reports_index_and_xml_mismatches(self):
        xml = (b'<?xml version="1.0" encoding="utf-8"?><response><data><texto>'
               b'<bloque id="a1" tipo="precepto" titulo="Art\xc3\xadculo 1"><version id_norma="X" '
               b'fecha_publicacion="20200101" fecha_vigencia="20200101"><p>Uno.</p></version></bloque>'
               b'<bloque id="a9" tipo="precepto" titulo="Art\xc3\xadculo 9"><version id_norma="X" '
               b'fecha_publicacion="20200101" fecha_vigencia="20200101"><p>Nueve.</p></version></bloque>'
               b'</texto></data></response>')

        def handler(request):
            path = request.url.path
            if path.endswith("/texto/indice"):
                return httpx.Response(200, json={"data": {"bloque": [
                    {"id": "a1", "titulo": "Artículo 1", "fecha_actualizacion": "20200101"},
                    {"id": "a2", "titulo": "Artículo 2", "fecha_actualizacion": "20200101"}]}})
            if path.endswith("/texto"):
                return httpx.Response(200, content=xml)
            return httpx.Response(200, content=b"<documento><metadatos/></documento>")

        client, _ = _client(handler)
        store = Store(":memory:")
        report = ingest.ingest_texts(client, store, [LIRPF], run_id="r", on="20261208")
        self.assertEqual(report.indice_only, {LIRPF: ["a2"]})
        self.assertEqual(report.xml_only, {LIRPF: ["a9"]})
        self.assertEqual([b["id_bloque"] for b in store.bloques(LIRPF)], ["a1", "a2", "a9"])

    def test_cli_fixtures_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "audit.sqlite3"
            import contextlib
            import io
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(ingest.main(["--db", str(db), "fixtures", "--fixtures-dir", str(CORPUS)]), 0)
            self.assertEqual(json.loads(out.getvalue())["version"], 36)
            with Store(db) as store:
                self.assertEqual(store.count("bloque"), 26)
                mode = store.conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(mode.lower(), "wal")


if __name__ == "__main__":
    unittest.main()
