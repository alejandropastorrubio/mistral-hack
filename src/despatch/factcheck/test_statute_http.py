"""`bounded_get`: honest UA, manual bounded redirects, byte caps and the per-host breaker (plan 1.5)."""

import asyncio
import unittest

import httpx

from despatch.factcheck.statute import http
from despatch.factcheck.statute.http import CAPS, LEGISLATION_HOST, USER_AGENT, CircuitBreaker, bounded_get
from despatch.factcheck.statute_fixtures import FIXTURES, Router, manifest, reset_state

URL = f"https://{LEGISLATION_HOST}/ukpga/2023/50/section/86/2024-06-01/data.xml"
HOSTS = (LEGISLATION_HOST,)


def run(coro):
    return asyncio.run(coro)


async def get(client, url=URL, **kwargs):
    kwargs.setdefault("accept", "application/xml")
    kwargs.setdefault("max_bytes", 1024)
    kwargs.setdefault("hosts", HOSTS)
    async with client:
        return await bounded_get(client, url, **kwargs)


class HeaderAndRedirectTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_ua_and_accept_override_the_client_default(self):
        router = Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": (200, "application/xml", b"<a/>")})
        result = run(get(router.client(headers={"User-Agent": "Arco/0.1", "Accept": "text/html"})))
        self.assertTrue(result.ok)
        self.assertEqual(router.requests[0].headers["user-agent"], USER_AGENT)
        self.assertEqual(USER_AGENT, "DespatchFactCheck/0.1")
        self.assertEqual(router.requests[0].headers["accept"], "application/xml")

    def test_redirects_are_never_followed_automatically(self):
        router = Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": lambda request: httpx.Response(
            302, headers={"location": "https://evil.example/steal"})})
        result = run(get(router.client(follow_redirects=True)))
        self.assertEqual(result.reason, "redirect_untrusted")
        self.assertEqual([request.url.host for request in router.requests], [LEGISLATION_HOST])

    def test_trusted_hop_is_followed_with_the_same_headers(self):
        router = Router({
            "/ukpga/2023/50/section/86/2024-06-01/data.xml": lambda request: httpx.Response(
                301, headers={"location": "/ukpga/2023/50/section/86/2024-06-01/data.xml?view=plain"}),
            "/ukpga/2023/50/section/86/2024-06-01/data.xml?view=plain": (200, "application/xml", b"<ok/>"),
        })
        result = run(get(router.client(headers={"User-Agent": "Arco/0.1"})))
        self.assertTrue(result.ok)
        self.assertEqual(result.body, b"<ok/>")
        self.assertEqual([request.headers["user-agent"] for request in router.requests], [USER_AGENT, USER_AGENT])

    def test_sibling_subdomain_hop_is_refused(self):
        router = Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": lambda request: httpx.Response(
            302, headers={"location": "https://cdn.legislation.gov.uk/x"})})
        self.assertEqual(run(get(router.client())).reason, "redirect_untrusted")
        self.assertEqual(len(router.requests), 1)

    def test_redirect_hops_are_bounded(self):
        router = Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": lambda request: httpx.Response(
            302, headers={"location": URL})})
        self.assertEqual(run(get(router.client())).reason, "too_many_redirects")
        self.assertEqual(len(router.requests), http.MAX_REDIRECTS + 1)

    def test_untrusted_start_url_makes_no_request(self):
        router = Router()
        for url in ("https://evil.example/x", "http://www.legislation.gov.uk.evil.test/x", "https://legislation.gov.uk/x"):
            with self.subTest(url=url):
                self.assertEqual(run(get(router.client(), url)).reason, "untrusted_url")
        self.assertEqual(router.requests, [])

    def test_spent_deadline_makes_no_request(self):
        router = Router()

        async def scenario():
            loop = asyncio.get_running_loop()
            return await get(router.client(), deadline=loop.time() - 1)

        self.assertEqual(run(scenario()).reason, "budget")
        self.assertEqual(router.requests, [])


class ByteCapTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_byte_cap_aborts_the_stream(self):
        pulled = []

        async def body():
            for index in range(100):
                pulled.append(index)
                yield b"x" * 512

        router = Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": lambda request: httpx.Response(
            200, headers={"content-type": "application/xml"}, content=body())})
        result = run(get(router.client(), max_bytes=2048))
        self.assertEqual(result.reason, "too_large")
        self.assertEqual(result.body, b"")
        self.assertLess(len(pulled), 10)

    def test_body_at_the_cap_is_accepted(self):
        router = Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": (200, "application/xml", b"y" * 1024)})
        self.assertTrue(run(get(router.client(), max_bytes=1024)).ok)


class BreakerTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def _hammer(self, handler, times=3):
        router = Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": handler})
        results = [run(get(router.client(), max_bytes=64)) for _ in range(times)]
        after = run(get(router.client(), max_bytes=64))
        return router, results, after

    def test_opens_on_three_timeouts(self):
        def timeout(request):
            raise httpx.ReadTimeout("slow", request=request)
        router, results, after = self._hammer(timeout)
        self.assertEqual([result.reason for result in results], ["timeout"] * 3)
        self.assertEqual(after.reason, "breaker_open")
        self.assertEqual(len(router.requests), 3)

    def test_opens_on_transport_errors(self):
        def refused(request):
            raise httpx.ConnectError("refused", request=request)
        _, results, after = self._hammer(refused)
        self.assertEqual([result.reason for result in results], ["transport"] * 3)
        self.assertEqual(after.reason, "breaker_open")

    def test_opens_on_5xx_and_429(self):
        for status in (500, 503, 429):
            reset_state()
            with self.subTest(status=status):
                _, results, after = self._hammer((status, "text/html", b"busy"))
                self.assertEqual([result.status for result in results], [status] * 3)
                self.assertEqual(after.reason, "breaker_open")

    def test_does_not_open_on_404_or_too_large(self):
        for reply in ((404, "text/html", b"<title>Legislation.gov.uk</title>Page Not Found"),
                      (200, "application/xml", b"z" * 4096), (400, "application/xml", b"<bad/>")):
            reset_state()
            with self.subTest(status=reply[0]):
                router, results, after = self._hammer(reply, times=5)
                self.assertNotEqual(after.reason, "breaker_open")
                self.assertFalse(http.breaker_for(LEGISLATION_HOST).is_open)
                self.assertEqual(len(router.requests), 6)

    def test_breakers_are_per_host(self):
        def timeout(request):
            raise httpx.ReadTimeout("slow", request=request)
        self._hammer(timeout)
        self.assertTrue(http.breaker_for(LEGISLATION_HOST).is_open)
        self.assertFalse(http.breaker_for(http.BOE_HOST).is_open)

    def test_half_open_probe_after_cooldown(self):
        now = [0.0]
        breaker = CircuitBreaker(threshold=3, open_s=120, clock=lambda: now[0])
        for _ in range(3):
            breaker.failure()
        self.assertFalse(breaker.allow())
        now[0] = 121
        self.assertTrue(breaker.allow())   # one probe
        self.assertFalse(breaker.allow())  # nobody else while it is in flight
        breaker.failure()
        self.assertFalse(breaker.allow())
        now[0] = 242
        self.assertTrue(breaker.allow())
        breaker.neutral()
        self.assertTrue(breaker.allow())
        self.assertFalse(breaker.is_open)


class HalfOpenRecoveryTests(unittest.TestCase):
    """A half-open probe that ends without a host-health verdict (budget, cancellation, local error) is released."""

    def setUp(self):
        reset_state()
        self.now = [0.0]
        self.breaker = http.BREAKERS[LEGISLATION_HOST] = CircuitBreaker(clock=lambda: self.now[0])
        for _ in range(http.BREAKER_THRESHOLD):
            self.breaker.failure()
        self.now[0] = http.BREAKER_OPEN_S + 1  # cooled down: the next request is the half-open probe

    def ok_router(self):
        return Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": (200, "application/xml", b"<a/>")})

    def test_spent_budget_never_takes_the_probe(self):
        async def scenario():
            loop = asyncio.get_running_loop()
            return await get(Router().client(), deadline=loop.time() - 1)

        self.assertEqual(run(scenario()).reason, "budget")
        self.assertFalse(self.breaker._probing)
        self.assertTrue(run(get(self.ok_router().client())).ok)
        self.assertFalse(self.breaker.is_open)

    def test_cancelled_probe_is_released_and_the_breaker_recovers(self):
        started = []

        class Hanging(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                started.append(request)
                await asyncio.sleep(30)
                return httpx.Response(200)

        async def scenario():
            async with httpx.AsyncClient(transport=Hanging()) as client:
                task = asyncio.create_task(bounded_get(client, URL, accept="application/xml", max_bytes=64, hosts=HOSTS))
                while not started:
                    await asyncio.sleep(0.01)
                self.assertTrue(self.breaker._probing)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        run(scenario())
        self.assertFalse(self.breaker._probing)  # nobody owns a probe any more
        self.assertTrue(self.breaker.is_open)     # no verdict: still open, but probe-able again
        self.assertTrue(run(get(self.ok_router().client())).ok)
        self.assertFalse(self.breaker.is_open)

    def test_local_error_during_the_probe_releases_it(self):
        def local(request):
            raise httpx.DecodingError("bad gzip", request=request)

        self.assertEqual(run(get(Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": local}).client())).reason,
                         "local_error")
        self.assertFalse(self.breaker._probing)
        self.assertTrue(run(get(self.ok_router().client())).ok)
        self.assertFalse(self.breaker.is_open)

    def test_failed_probe_reopens_for_a_full_cooldown(self):
        def boom(request):
            return httpx.Response(503)

        self.assertEqual(run(get(Router({"/ukpga/2023/50/section/86/2024-06-01/data.xml": boom}).client())).status, 503)
        self.assertEqual(run(get(self.ok_router().client())).reason, "breaker_open")
        self.now[0] += http.BREAKER_OPEN_S + 1
        self.assertTrue(run(get(self.ok_router().client())).ok)


class FixtureCapTests(unittest.TestCase):
    def test_every_fixture_is_listed_small_and_fits_its_cap(self):
        entries = manifest()
        listed = {entry["file"] for entry in entries}
        on_disk = {path.name for path in FIXTURES.iterdir() if path.name != "MANIFEST.json"}
        self.assertEqual(listed, on_disk)
        self.assertEqual(CAPS["boe_bloque"], 512 * 1024)
        for entry in entries:
            with self.subTest(file=entry["file"]):
                size = (FIXTURES / entry["file"]).stat().st_size
                self.assertLessEqual(size, 30 * 1024)
                self.assertIn(entry["cap"], CAPS)
                self.assertLessEqual(entry["original_bytes"], CAPS[entry["cap"]])
                self.assertLessEqual(size, CAPS[entry["cap"]])
                self.assertIn(entry["kind"], {"probe", "derived"})
                self.assertTrue(entry["source"])


if __name__ == "__main__":
    unittest.main()
