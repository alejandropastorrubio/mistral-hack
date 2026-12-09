"""Host allowlist (§2.4, gate G7) and the R4 Accept table. Standard library + httpx only: never skipped."""

from __future__ import annotations

import unittest

import httpx

from despatch.audit.es import config
from despatch.audit.es.boe_client import BoeClient, HttpFetcher, resolve_boe_path
from despatch.audit.es.config import HostNotAllowedError, check_url_allowed

BLOCKED = ("congreso.es", "www.congreso.es", "senado.es", "www.senado.es", "seg-social.es", "www.seg-social.es",
           "dogc.gencat.cat")


class _Recorder:
    def __init__(self, routes: dict[str, httpx.Response] | None = None):
        self.routes = routes or {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.routes.get(str(request.url), httpx.Response(200, json={"data": []}))


def _fetcher(recorder: _Recorder, hosts: frozenset[str] = config.MVP_ALLOWED_HOSTS) -> HttpFetcher:
    return HttpFetcher(hosts=hosts, transport=httpx.MockTransport(recorder), min_interval=0, sleep=lambda _s: None)


class AllowlistContentsTest(unittest.TestCase):
    def test_blocked_portals_are_in_no_phase(self):
        for phase in config.PHASE_HOSTS:
            hosts = config.allowed_hosts(phase)
            for host in BLOCKED:
                self.assertNotIn(host, hosts, f"{host} must never be on the {phase} allowlist")
                self.assertFalse(any(h == host or h.endswith("." + host) for h in hosts))

    def test_mvp_is_exactly_boe_and_aeat(self):
        self.assertEqual(config.allowed_hosts("mvp"), {"www.boe.es", "sede.agenciatributaria.gob.es"})

    def test_week2_adds_regional_hosts_but_not_the_js_viewer(self):
        week2 = config.allowed_hosts("week2")
        self.assertTrue(config.MVP_ALLOWED_HOSTS <= week2)
        self.assertIn("portaljuridic.gencat.cat", week2)
        self.assertNotIn("dogc.gencat.cat", week2)

    def test_unknown_phase(self):
        with self.assertRaises(ValueError):
            config.allowed_hosts("phase2")


class CheckUrlTest(unittest.TestCase):
    def test_allowed(self):
        self.assertEqual(check_url_allowed("https://www.boe.es/datosabiertos/api/legislacion-consolidada"),
                         "www.boe.es")
        self.assertEqual(check_url_allowed("https://WWW.BOE.ES./x"), "www.boe.es")
        self.assertEqual(check_url_allowed("https://www.boe.es:443/x"), "www.boe.es")
        check_url_allowed(config.AEAT_RENTA_2025_URL)

    def test_blocked_hosts_raise_in_every_phase(self):
        for phase in config.PHASE_HOSTS:
            for host in BLOCKED:
                with self.assertRaises(HostNotAllowedError, msg=host):
                    check_url_allowed(f"https://{host}/es/opendata/iniciativas", config.allowed_hosts(phase))

    def test_lookalikes_and_tricks_raise(self):
        bad = [
            "http://www.boe.es/datosabiertos/api",              # plain http
            "https://www.boe.es.example.com/",                  # suffix trick
            "https://boe.es/",                                  # not the exact host
            "https://user@www.boe.es/",                         # userinfo
            "https://www.boe.es@evil.example/",                 # userinfo pointing elsewhere
            "https://www.boe.es:8443/",                         # non-default port
            "https://evil.example/?next=https://www.boe.es/",   # host only in the query
            "https://sub.congreso.es/",                         # subdomain of a blocked host
            "ftp://www.boe.es/",
            "https:///nohost",
        ]
        for url in bad:
            with self.assertRaises(HostNotAllowedError, msg=url):
                check_url_allowed(url)

    def test_week2_host_rejected_in_mvp(self):
        with self.assertRaises(HostNotAllowedError):
            check_url_allowed("https://www.xunta.gal/dog/Publicados/2026/20261208/Secciones1_gl.html")
        check_url_allowed("https://www.xunta.gal/dog/x.html", config.allowed_hosts("week2"))

    def test_robots_disallowed_aeat_path(self):
        with self.assertRaises(HostNotAllowedError):
            check_url_allowed("https://sede.agenciatributaria.gob.es/NoIx/privado.html")

    def test_relative_boe_paths_resolve_only_to_boe(self):
        self.assertEqual(resolve_boe_path("/boe_catalan/dias/2015/10/02/pdfs/BOE-A-2015-10565-C.pdf"),
                         "https://www.boe.es/boe_catalan/dias/2015/10/02/pdfs/BOE-A-2015-10565-C.pdf")
        with self.assertRaises(HostNotAllowedError):
            resolve_boe_path("https://www.congreso.es/doc.pdf")
        with self.assertRaises(HostNotAllowedError):
            resolve_boe_path("//www.senado.es/doc.pdf")


class FetcherEnforcementTest(unittest.TestCase):
    def test_blocked_host_is_refused_before_any_request(self):
        rec = _Recorder()
        with _fetcher(rec, config.allowed_hosts("week2")) as f:
            for host in BLOCKED:
                with self.assertRaises(HostNotAllowedError):
                    f.get(f"https://{host}/", "aeat_html")
            self.assertEqual(rec.requests, [])
            self.assertEqual(f.http_log, [])

    def test_redirect_to_blocked_host_is_refused(self):
        start = "https://www.boe.es/redirige"
        rec = _Recorder({start: httpx.Response(302, headers={"location": "https://www.congreso.es/opendata"})})
        with _fetcher(rec) as f:
            with self.assertRaises(HostNotAllowedError):
                f.get(start, "list")
            self.assertEqual([str(r.url) for r in rec.requests], [start])
            self.assertFalse(any(config.is_blocked_host(e["host"]) for e in f.http_log))

    def test_redirect_within_allowlist_is_followed(self):
        start = "https://www.boe.es/a"
        rec = _Recorder({start: httpx.Response(301, headers={"location": "/b"}),
                         "https://www.boe.es/b": httpx.Response(200, json={"data": [1]})})
        with _fetcher(rec) as f:
            result = f.get(start, "list")
        self.assertEqual(result.final_url, "https://www.boe.es/b")
        self.assertEqual(result.json(), {"data": [1]})

    def test_generic_user_agent(self):
        rec = _Recorder()
        with _fetcher(rec) as f:
            f.get("https://www.boe.es/x", "list")
        ua = rec.requests[0].headers["user-agent"]
        self.assertEqual(ua, config.USER_AGENT)
        self.assertNotIn("@", ua)


class AcceptTableTest(unittest.TestCase):
    def test_xml_only_endpoints_ask_for_xml(self):
        for endpoint in config.XML_ONLY_ENDPOINTS:
            self.assertEqual(config.accept_for(endpoint), config.XML, endpoint)
        for endpoint in ("list", "metadatos", "analisis", "indice", "relaciones", "sumario"):
            self.assertEqual(config.accept_for(endpoint), config.JSON, endpoint)

    def test_unknown_endpoint_has_no_default(self):
        with self.assertRaises(KeyError):
            config.accept_for("everything")

    def test_client_methods_send_the_table_accept(self):
        rec = _Recorder()
        client = BoeClient(_fetcher(rec))
        bid = "BOE-A-2006-20764"
        client.list_page(0, 10)
        client.metadatos(bid)
        client.analisis(bid)
        client.texto_indice(bid)
        client.texto_xml(bid)
        client.bloque_xml(bid, "a24")
        client.diario_xml(bid)
        client.relaciones("anteriores")
        client.sumario("20261208")
        client.close()
        got = {str(r.url).split("?")[0].rsplit("/", 1)[-1]: r.headers["accept"] for r in rec.requests}
        self.assertEqual(got["legislacion-consolidada"], config.JSON)
        self.assertEqual(got["metadatos"], config.JSON)
        self.assertEqual(got["analisis"], config.JSON)
        self.assertEqual(got["indice"], config.JSON)
        self.assertEqual(got["texto"], config.XML)
        self.assertEqual(got["a24"], config.XML)
        self.assertEqual(got["xml.php"], config.XML)
        self.assertEqual(got["relaciones-anteriores"], config.JSON)
        self.assertEqual(got["20261208"], config.JSON)

    def test_ids_are_validated_before_building_urls(self):
        with self.assertRaises(ValueError):
            BoeClient.norma_url("../../etc/passwd")
        with self.assertRaises(ValueError):
            BoeClient.bloque_url("BOE-A-2006-20764", "a24/../../x")


class BudgetAndRoutingTest(unittest.TestCase):
    def test_budget_default_and_env(self):
        self.assertEqual(config.audit_budget_usd({}), 200.0)
        self.assertEqual(config.audit_budget_usd({"AUDIT_BUDGET_USD": "50"}), 50.0)
        for invalid in ("nan", "inf", "-inf", "-1", "200.01"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                config.audit_budget_usd({"AUDIT_BUDGET_USD": invalid})

    def test_model_routing_falls_back_to_factcheck_models(self):
        self.assertEqual(config.model_for_stage(3, {}), "mistral-medium-latest")
        self.assertEqual(config.model_for_stage(4, {"DESPATCH_REVIEW_MODEL": "r"}), "r")
        self.assertEqual(config.model_for_stage(6, {"DESPATCH_AUDIT_FINAL_MODEL": "f", "DESPATCH_REVIEW_MODEL": "r"}),
                         "f")
        with self.assertRaises(ValueError):
            config.model_for_stage(2, {})


if __name__ == "__main__":
    unittest.main()
