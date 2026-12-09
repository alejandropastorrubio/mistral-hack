"""Stage 5/6 live source over the shared HttpFetcher, and the per-run G7 request log. Offline (httpx.MockTransport)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from despatch.audit.es import config
from despatch.audit.es.boe_client import BoeClient, HttpFetcher
from despatch.audit.es.config import HostNotAllowedError
from despatch.audit.es.live_source import (ACT_MAX_BYTES, ENDPOINTS, G7Violation, HttpLiveSource, LiveDoc,
                                           LiveSourceError, ProgrammingError, check_request_log, run_log_path)

LIRPF = "BOE-A-2006-20764"
CONS = config.BOE_CONSOLIDADA
MIME_400 = json.dumps({"status": {"code": "400", "text": "No soportado ningún mime type de la cabecera Accept."}})


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _source(handler, **kw) -> tuple[HttpLiveSource, FakeClock, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request):
        seen.append(request)
        return handler(request)

    fake = FakeClock()
    kw.setdefault("min_interval", 0.0)
    kw.setdefault("max_retries", 2)
    return (HttpLiveSource(transport=httpx.MockTransport(record), sleep=fake.sleep, clock=fake.clock, **kw),
            fake, seen)


class ContractTest(unittest.TestCase):
    def test_200_with_the_endpoint_accept_header_and_never_cached(self):
        def handler(request):
            return httpx.Response(200, json={"data": [{"identificador": LIRPF}]})

        live, _, seen = _source(handler)
        doc = live.metadatos(LIRPF)
        self.assertIsInstance(doc, LiveDoc)
        self.assertEqual((doc.status, doc.json()["data"][0]["identificador"]), (200, LIRPF))
        self.assertEqual(doc.url, f"{CONS}/id/{LIRPF}/metadatos")
        self.assertIsNone(doc.final_url)
        self.assertEqual(seen[0].headers["accept"], "application/json")
        self.assertEqual(seen[0].headers["user-agent"], config.USER_AGENT)
        live.block_xml(LIRPF, "a1")
        live.act_page(LIRPF, "20261201")
        self.assertEqual([r.headers["accept"] for r in seen[1:]], ["application/xml", "text/html"])
        self.assertEqual(str(seen[2].url), ENDPOINTS["act"][0].format(identificador=LIRPF, p="20261201"))
        self.assertTrue(all(not e["cached"] for e in live.http_log))

    def test_every_live_source_method_is_served(self):
        live, _, seen = _source(lambda r: httpx.Response(200, json={"data": []}))
        for call in (lambda: live.block_xml(LIRPF, "a1"), lambda: live.indice(LIRPF), lambda: live.analisis(LIRPF),
                     lambda: live.metadatos(LIRPF), lambda: live.sumario("20261208"),
                     lambda: live.act_page(LIRPF, "20261201"),
                     lambda: live.external_page(config.AEAT_RENTA_2025_URL + "#anchor")):
            self.assertEqual(call().status, 200)
        self.assertNotIn("#", str(seen[-1].url))      # fragments never go on the wire

    def test_404_is_an_answer_not_an_error(self):
        live, _, seen = _source(lambda r: httpx.Response(404, text="no existe"))
        doc = live.sumario("20261206")
        self.assertEqual((doc.status, doc.body), (404, b""))
        self.assertEqual(len(seen), 1)
        self.assertEqual(live.http_log[-1]["outcome"], "not_found")

    def test_mime_400_is_a_programming_error_and_never_retried(self):
        live, fake, seen = _source(lambda r: httpx.Response(400, content=MIME_400.encode()))
        with self.assertRaises(ProgrammingError):
            live.block_xml(LIRPF, "a1")
        self.assertEqual((len(seen), fake.sleeps), (1, []))
        self.assertEqual(live.http_log[-1]["outcome"], "mime_400")

    def test_other_4xx_is_returned_for_the_caller_to_judge(self):
        live, _, seen = _source(lambda r: httpx.Response(403, text="Access Denied"))
        doc = live.act_page(LIRPF, "20261201")
        self.assertEqual((doc.status, doc.text()), (403, "Access Denied"))
        self.assertEqual(len(seen), 1)

    def test_5xx_retries_with_backoff_then_a_retryable_error(self):
        live, fake, seen = _source(lambda r: httpx.Response(503, text="busy"))
        with self.assertRaises(LiveSourceError) as ctx:
            live.indice(LIRPF)
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("retryable", str(ctx.exception))
        self.assertEqual(len(seen), 3)
        self.assertEqual(fake.sleeps, [1.0, 2.0])
        self.assertEqual([e["outcome"] for e in live.http_log], ["retry", "retry", "http_error"])

    def test_transport_errors_are_retried_then_retryable(self):
        def handler(request):
            raise httpx.ConnectError("reset", request=request)

        live, _, seen = _source(handler)
        with self.assertRaises(LiveSourceError) as ctx:
            live.analisis(LIRPF)
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(len(seen), 3)
        self.assertEqual({e["outcome"] for e in live.http_log}, {"transport_error"})
        self.assertTrue(all("ConnectError" in e["error"] for e in live.http_log))


class StreamingTest(unittest.TestCase):
    def test_pages_over_the_cap_are_truncated_not_failed(self):
        live, _, _ = _source(lambda r: httpx.Response(200, content=b"x" * 5000), act_max_bytes=1000)
        doc = live.act_page(LIRPF, "20261201")
        self.assertTrue(doc.truncated)
        self.assertEqual(len(doc.body), 1000)
        self.assertTrue(live.http_log[-1]["truncated"])
        declared = httpx.Response(200, headers={"content-length": "5000"}, content=b"y" * 5000)
        live, _, _ = _source(lambda r: declared, act_max_bytes=1000)
        self.assertTrue(live.external_page(config.AEAT_RENTA_2025_URL).truncated)

    def test_default_page_cap_is_the_act_php_cap(self):
        self.assertEqual(ACT_MAX_BYTES, 8 * 1024 * 1024)

    def test_api_bodies_over_their_cap_fail_without_retry(self):
        big = b"x" * (config.max_bytes_for("analisis") + 1)
        live, _, seen = _source(lambda r: httpx.Response(200, content=big))
        with self.assertRaises(LiveSourceError) as ctx:
            live.analisis(LIRPF)
        self.assertFalse(ctx.exception.retryable)
        self.assertEqual(len(seen), 1)
        self.assertEqual(live.http_log[-1]["outcome"], "too_large")

    def test_slow_page_download_times_out_per_attempt(self):
        fake = FakeClock()

        class Slow(httpx.SyncByteStream):
            def __iter__(self):
                for _ in range(5):
                    fake.now += 10.0
                    yield b"<p>"

        def handler(request):
            return httpx.Response(200, stream=Slow())

        live = HttpLiveSource(transport=httpx.MockTransport(handler), min_interval=0.0, max_retries=1,
                              sleep=fake.sleep, clock=fake.clock, act_timeout_s=20.0)
        with self.assertRaises(LiveSourceError) as ctx:
            live.act_page(LIRPF, "20261201")
        self.assertTrue(ctx.exception.retryable)
        self.assertIn("timed out", str(ctx.exception))
        self.assertEqual([e["outcome"] for e in live.http_log], ["timeout", "timeout"])


class RedirectTest(unittest.TestCase):
    def test_allowlisted_redirect_is_followed_and_recorded(self):
        moved = f"{config.BOE_BASE}/buscar/act.php?id={LIRPF}&p=20261202&tn=1"

        def handler(request):
            if "20261201" in str(request.url):
                return httpx.Response(302, headers={"location": moved})
            return httpx.Response(200, text="<p id='a1'>texto</p>")

        live, _, seen = _source(handler)
        doc = live.act_page(LIRPF, "20261201")
        self.assertEqual(doc.status, 200)
        self.assertIn("20261201", doc.url)
        self.assertEqual(doc.final_url, moved)
        self.assertEqual(len(seen), 2)
        self.assertEqual([e["outcome"] for e in live.http_log], ["redirect", "ok"])
        self.assertEqual(live.http_log[0]["location"], moved)
        self.assertEqual(live.http_log[1]["hop"], 1)

    def test_redirect_off_the_allowlist_is_refused_before_it_is_sent(self):
        for target in ("https://www.congreso.es/x", "https://example.com/x", "http://www.boe.es/x"):
            live, _, seen = _source(lambda r, t=target: httpx.Response(301, headers={"location": t}))
            with self.subTest(target=target), self.assertRaises(HostNotAllowedError):
                live.metadatos(LIRPF)
            self.assertEqual([str(r.url.host) for r in seen], ["www.boe.es"])
            self.assertEqual(len(live.http_log), 1)

    def test_injected_client_never_follows_redirects_itself(self):
        seen: list[str] = []

        def handler(request):
            seen.append(str(request.url))
            if request.url.host == "www.boe.es":
                return httpx.Response(302, headers={"location": "https://www.senado.es/y"})
            return httpx.Response(200, text="should never be fetched")

        client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
        live = HttpLiveSource(client=client, min_interval=0.0)
        with self.assertRaises(HostNotAllowedError):
            live.act_page(LIRPF, "20261201")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].split("/")[2], "www.boe.es")
        live.close()
        self.assertFalse(client.is_closed)      # an injected client belongs to its owner
        client.close()

    def test_redirect_loop_is_a_retryable_failure(self):
        loop = f"{CONS}/id/{LIRPF}/metadatos"
        live, _, seen = _source(lambda r: httpx.Response(302, headers={"location": loop}))
        with self.assertRaises(LiveSourceError):
            live.metadatos(LIRPF)
        self.assertEqual(len(seen), config.MAX_REDIRECTS + 1)

    def test_blocked_hosts_can_never_be_allowlisted(self):
        with self.assertRaises(ProgrammingError):
            HttpLiveSource(allowed_hosts={"www.boe.es", "www.congreso.es"})


class RequestLogTest(unittest.TestCase):
    """Gate G7 over one run's on-disk log, written by Stage 1 and by Stages 5–6 through the same fetcher."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-es-g7-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.log = run_log_path(self.tmp / "audit.sqlite3", "mvp-20261208")

    def test_run_log_path_is_per_run_beside_the_database(self):
        self.assertEqual(self.log, self.tmp / "http_log" / "mvp-20261208.jsonl")
        self.assertNotEqual(run_log_path(self.tmp / "a.db", "mvp-a"), run_log_path(self.tmp / "a.db", "mvp-b"))
        self.assertEqual(run_log_path(self.tmp / "a.db", "../x").name, ".._x.jsonl")
        with self.assertRaises(ValueError):
            run_log_path(self.tmp / "a.db", "..")

    def _corpus_and_verifier(self):
        fake = FakeClock()
        attempts: dict[str, int] = {}

        def handler(request):
            url = str(request.url)
            attempts[url] = attempts.get(url, 0) + 1
            if url.endswith("/metadatos") and attempts[url] == 1:
                return httpx.Response(503, text="busy")                      # retried, then succeeds
            if url.endswith("/analisis"):
                return httpx.Response(301, headers={"location": url + "/"})
            if url.endswith("/analisis/"):
                return httpx.Response(200, json={"data": [{}]})
            if "sumario" in url:
                return httpx.Response(404, text="no existe")
            if "act.php" in url:
                raise httpx.ReadTimeout("slow", request=request)
            return httpx.Response(200, json={"data": [{"identificador": LIRPF}]})

        kw = {"transport": httpx.MockTransport(handler), "min_interval": 0.0, "max_retries": 1,
              "sleep": fake.sleep, "clock": fake.clock, "log_path": self.log}
        corpus = BoeClient(HttpFetcher(log_context={"run_id": "mvp-20261208", "stage": "ingest"}, **kw))
        verifier = HttpLiveSource(log_context={"run_id": "mvp-20261208", "stage": "verify"}, **kw)
        return corpus, verifier

    def test_both_paths_log_successes_redirects_and_failures_to_the_run_file(self):
        corpus, verifier = self._corpus_and_verifier()
        corpus.metadatos(LIRPF)
        corpus.analisis(LIRPF)
        self.assertEqual(verifier.sumario("20261206").status, 404)
        verifier.analisis(LIRPF)
        with self.assertRaises(LiveSourceError):
            verifier.act_page(LIRPF, "20261201")
        on_disk = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(on_disk), len(corpus.fetcher.http_log) + len(verifier.http_log))
        by_stage = {}
        for e in on_disk:
            self.assertEqual(e["run_id"], "mvp-20261208")
            by_stage.setdefault(e["stage"], set()).add(e["outcome"])
        self.assertEqual(by_stage["ingest"], {"retry", "ok", "redirect"})
        self.assertEqual(by_stage["verify"], {"not_found", "redirect", "ok", "timeout"})
        summary = check_request_log(self.log, run_id="mvp-20261208")
        self.assertEqual(summary["requests"], len(on_disk))
        self.assertEqual(summary["by_host"], {"www.boe.es": len(on_disk)})
        self.assertEqual(set(summary["by_stage"]), {"ingest", "verify"})

    def test_g7_fails_on_blocked_or_unlisted_hosts_other_runs_and_unreadable_lines(self):
        corpus, _ = self._corpus_and_verifier()
        corpus.metadatos(LIRPF)
        clean = self.log.read_text(encoding="utf-8")
        forged = {
            "blocked host": {"run_id": "mvp-20261208", "url": "https://www.congreso.es/x", "host": "www.congreso.es"},
            "allowlist": {"run_id": "mvp-20261208", "url": "https://example.com/x", "host": "example.com"},
            "only https": {"run_id": "mvp-20261208", "url": "http://www.boe.es/x", "host": "www.boe.es"},
            "non-default port": {"run_id": "mvp-20261208", "url": "https://www.boe.es:8080", "host": "www.boe.es"},
            "differs": {"run_id": "mvp-20261208", "url": "https://www.boe.es/x",
                        "host": "sede.agenciatributaria.gob.es"},
            "is not": {"run_id": "mvp-other", "url": "https://www.boe.es/x", "host": "www.boe.es"},
        }
        for needle, entry in forged.items():
            self.log.write_text(clean + json.dumps(entry) + "\n", encoding="utf-8")
            with self.subTest(needle=needle), self.assertRaisesRegex(G7Violation, needle):
                check_request_log(self.log, run_id="mvp-20261208")
        self.log.write_text(clean + "{not json\n", encoding="utf-8")
        with self.assertRaisesRegex(G7Violation, "not a log entry"):
            check_request_log(self.log, run_id="mvp-20261208")

    def test_no_log_means_no_request(self):
        self.assertEqual(check_request_log(self.tmp / "absent.jsonl", run_id="x")["requests"], 0)

    def test_a_refused_url_is_never_sent_so_never_logged(self):
        _, verifier = self._corpus_and_verifier()
        with self.assertRaises(HostNotAllowedError):
            verifier.external_page("https://www.seg-social.es/x")
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
