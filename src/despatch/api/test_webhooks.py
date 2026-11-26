"""Webhook signing, URL safety, delivery, retries with backoff and the delivery log.

    uv run --no-sync python -m unittest src/despatch/api/test_webhooks.py
"""

from __future__ import annotations

import asyncio
import json
import unittest

import httpx

from despatch.api.keys import open_db
from despatch.api.webhooks import Dispatcher, WebhookStore
from despatch.common import signing
from despatch.common.netsafe import check_webhook_url, public_address
from despatch.hub.store import Hub


def public(host, port):
    return ["93.184.215.14"]


class SigningTest(unittest.TestCase):
    def test_round_trip_and_tampering(self):
        body = b'{"seq":1}'
        h = signing.sign("whsec_x", body, timestamp=1_700_000_000)
        self.assertTrue(signing.verify("whsec_x", body, h, now=1_700_000_010))
        self.assertFalse(signing.verify("whsec_y", body, h, now=1_700_000_010))
        self.assertFalse(signing.verify("whsec_x", body + b" ", h, now=1_700_000_010))
        self.assertFalse(signing.verify("whsec_x", body, h, now=1_700_000_000 + 301))      # replayed late
        self.assertFalse(signing.verify("whsec_x", body, None))
        self.assertFalse(signing.verify("whsec_x", body, "t=abc,v1=00"))

    def test_known_vector(self):
        import hashlib
        import hmac
        want = hmac.new(b"k", b"5.hello", hashlib.sha256).hexdigest()
        self.assertEqual(signing.sign("k", b"hello", 5), f"t=5,v1={want}")


class NetsafeTest(unittest.TestCase):
    def test_addresses(self):
        for ip in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "::1",
                   "fd00::1", "fe80::1", "0.0.0.0", "::ffff:127.0.0.1", "224.0.0.1"):
            self.assertFalse(public_address(ip), ip)
        for ip in ("93.184.215.14", "2606:2800:220:1:248:1893:25c8:1946"):
            self.assertTrue(public_address(ip), ip)

    def test_urls(self):
        self.assertEqual(check_webhook_url("https://hooks.example.com/x", public), "https://hooks.example.com/x")
        for bad in ("http://hooks.example.com/", "https://internal.local/", "https://a.internal/", "https:///x",
                    "https://8.8.8.8:99999/", "javascript:alert(1)"):
            with self.assertRaises(ValueError, msg=bad):
                check_webhook_url(bad, public)
        with self.assertRaises(ValueError):
            check_webhook_url("https://rebind.example.com/", lambda h, p: ["93.184.215.14", "127.0.0.1"])


class Receiver:
    """A fake https endpoint: answers with the next status in `codes` and keeps what it got."""

    def __init__(self, codes):
        self.codes, self.got = list(codes), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.got.append(request)
        code = self.codes.pop(0) if self.codes else 200
        if code == "boom":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(code)


class DispatcherTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = open_db(":memory:")
        self.store = WebhookStore(self.db)
        self.hub = Hub()
        self.slept: list[float] = []

    async def fake_sleep(self, s):
        self.slept.append(s)

    def dispatcher(self, receiver, backoff=(0, 5, 30)):
        client = httpx.AsyncClient(transport=httpx.MockTransport(receiver))
        return Dispatcher(self.hub, self.store, client=client, backoff=backoff, resolver=public, sleep=self.fake_sleep)

    async def test_signed_delivery_with_retries_and_log(self):
        hook = self.store.create("k1", "https://hooks.example.com/in", ["check"], "s1", resolve=public)
        rx = Receiver([500, "boom", 200])
        d = self.dispatcher(rx)
        ok = await d.deliver(self.store.matching({"type": "check", "session": "s1"})[0], 7,
                             {"type": "check", "session": "s1", "claim_id": "c1", "status": "supported"})
        self.assertTrue(ok)
        self.assertEqual(len(rx.got), 3)
        self.assertEqual(self.slept, [5, 30])                         # backoff between attempts
        req = rx.got[-1]
        self.assertTrue(signing.verify(hook["secret"], req.content, req.headers[signing.HEADER]))
        body = json.loads(req.content)
        self.assertEqual((body["seq"], body["type"], body["session"], body["event"]["claim_id"]), (7, "check", "s1", "c1"))
        self.assertEqual(req.headers["x-marx-event"], "check")
        self.assertEqual(len({r.headers["x-marx-delivery"] for r in rx.got}), 1)     # one delivery, three attempts
        log = self.store.deliveries("k1", hook["id"])
        self.assertEqual([(x["attempt"], x["status_code"], x["ok"], x["final"]) for x in reversed(log)],
                         [(1, 500, False, False), (2, None, False, False), (3, 200, True, True)])
        self.assertIsNone(self.store.deliveries("someone-else", hook["id"]))

    async def test_client_errors_are_not_retried_and_retries_run_out(self):
        self.store.create("k1", "https://hooks.example.com/in", ["*"], resolve=public)
        hook = self.store.matching({"type": "qa", "session": "s"})[0]
        rx = Receiver([410])
        self.assertFalse(await self.dispatcher(rx).deliver(hook, 1, {"type": "qa", "session": "s"}))
        self.assertEqual(len(rx.got), 1)
        rx = Receiver([503, 503, 503, 503])
        self.assertFalse(await self.dispatcher(rx).deliver(hook, 2, {"type": "qa", "session": "s"}))
        self.assertEqual(len(rx.got), 3)
        rx = Receiver([429, 200])
        self.assertTrue(await self.dispatcher(rx).deliver(hook, 3, {"type": "qa", "session": "s"}))

    async def test_rebinding_to_a_private_address_stops_delivery(self):
        self.store.create("k1", "https://hooks.example.com/in", ["*"], resolve=public)
        hook = self.store.matching({"type": "qa", "session": "s"})[0]
        rx = Receiver([200])
        d = self.dispatcher(rx)
        d.resolver = lambda h, p: ["127.0.0.1"]
        self.assertFalse(await d.deliver(hook, 1, {"type": "qa", "session": "s"}))
        self.assertEqual(rx.got, [])

    async def test_hub_events_fan_out_by_type_and_sitting(self):
        self.store.create("k1", "https://a.example.com/", ["qa"], "s1", resolve=public)
        self.store.create("k2", "https://b.example.com/", ["*"], None, resolve=public)
        rx = Receiver([])
        d = self.dispatcher(rx)
        d.start()
        try:
            self.hub.publish([{"type": "qa", "session": "s1", "id": "q1"}, {"type": "turn", "session": "s1", "id": "t1"},
                              {"type": "qa", "session": "s2", "id": "q2"}])
            for _ in range(50):
                await asyncio.sleep(0.01)
                if len(rx.got) >= 4 and not d.inflight:
                    break
        finally:
            await d.stop()
        got = sorted((r.url.host, json.loads(r.content)["seq"]) for r in rx.got)
        self.assertEqual(got, [("a.example.com", 1), ("b.example.com", 1), ("b.example.com", 2), ("b.example.com", 3)])


if __name__ == "__main__":
    unittest.main()
