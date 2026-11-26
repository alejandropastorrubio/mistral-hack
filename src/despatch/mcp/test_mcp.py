"""The Marx MCP server through real MCP clients: in-process, over the HTTP API, and over HTTP at /mcp.

    uv run --no-sync python -m unittest src/despatch/mcp/test_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
import httpx2
import uvicorn
from fastapi import FastAPI
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from despatch.api.service import MarxData
from despatch.hub.store import Hub
from despatch.live.briefing_export import BriefingStore
from despatch.live.sessions import all_sessions
from despatch.mcp.backend import HttpBackend, LocalBackend
from despatch.mcp.server import build_server

FIXTURE = Path(__file__).resolve().parents[3] / "fixtures/api/pmqs_2026-11-18.jsonl"
S = "2026-11-18-pmqs"
CLIP = "https://videoplayback.parliamentlive.tv/Player/Index/d0897357-58b5-4775-9162-6513214dc0ef?in="
TOOLS = {"sittings", "transcript", "dodges", "verdicts", "positions", "commitments", "scoreboard", "briefing",
         "speaker_profile", "search", "alerts_create"}


def fixture_hub() -> Hub:
    hub = Hub()
    hub.publish([json.loads(x) for x in FIXTURE.read_text().splitlines() if x.strip()])
    return hub


def data(hub: Hub | None = None) -> MarxData:
    return MarxData(hub or fixture_hub(), lambda: {S: all_sessions()[S]}, BriefingStore(Path(tempfile.mkdtemp())))


def cites(result: dict) -> list[dict]:
    out = []
    for it in result.get("items", []):
        out.append(it["answer"]["cite"] if "answer" in it else it["cite"])
    return out


class InProcessTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = build_server(LocalBackend(data(), live_base="http://127.0.0.1:9"))

    async def call(self, c, name, args):
        r = await c.call_tool(name, args)
        self.assertFalse(r.is_error, r.content[0].text if r.content else r)
        return r.structured_content

    async def test_tools_listed_with_descriptions(self):
        async with Client(self.server) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
        self.assertEqual(set(tools), TOOLS)
        self.assertTrue(all(t.description for t in tools.values()))
        self.assertTrue(tools["dodges"].annotations.read_only_hint)
        self.assertIn("sitting", tools["dodges"].input_schema["required"])

    async def test_every_tool_cites_sitting_speaker_and_clip(self):
        async with Client(self.server) as c:
            for name, args in [("transcript", {"sitting": S, "limit": 5}), ("dodges", {"sitting": S}),
                               ("verdicts", {"sitting": S}), ("positions", {"sitting": S}),
                               ("commitments", {"sitting": S}), ("scoreboard", {"sitting": S})]:
                out = await self.call(c, name, args)
                self.assertEqual(out["sitting"]["id"], S, name)
                self.assertTrue(out["items"], name)
                for cite in cites(out):
                    self.assertEqual(cite["sitting"]["id"], S)
                    self.assertTrue(cite["speaker"]["name"])
                    self.assertTrue(cite["clip_url"].startswith(CLIP), name)

    async def test_dodges_have_clarity_types(self):
        async with Client(self.server) as c:
            out = await self.call(c, "dodges", {"sitting": S, "speaker": "Burnham"})
        self.assertTrue(out["items"])
        for x in out["items"]:
            self.assertIn(x["quality"], ("ambivalent", "clear_non_reply"))
            self.assertEqual(x["answer"]["cite"]["speaker"]["name"], "Andy Burnham")
        self.assertTrue(any(x["clarity_type"] == "General" for x in out["items"]))

    async def test_verdicts_filter_and_profile_and_briefing(self):
        async with Client(self.server) as c:
            bad = await self.call(c, "verdicts", {"sitting": S, "verdict": "contradicted"})
            self.assertTrue(all(x["verdict"] == "contradicted" for x in bad["items"]))
            prof = await self.call(c, "speaker_profile", {"sitting": S, "speaker": "Badenoch"})
            self.assertEqual(prof["speaker"]["name"], "Kemi Badenoch")
            b = await self.call(c, "briefing", {"sitting": S})
            self.assertIn("headline", b)
            sittings = await self.call(c, "sittings", {})
            self.assertEqual(sittings["items"][0]["id"], S)

    async def test_errors_are_plain_words(self):
        async with Client(self.server) as c:
            r = await c.call_tool("dodges", {"sitting": "nope"})
            self.assertTrue(r.is_error)
            self.assertIn("unknown sitting: nope", r.content[0].text)
            r = await c.call_tool("search", {"query": "welfare"})
            self.assertTrue(r.is_error)
            self.assertIn("Search across sittings is unavailable", r.content[0].text)

    async def test_search_and_alerts_proxy_when_the_server_has_them(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path, request.url.params.get("q"), request.content))
            if request.url.path == "/live/search":
                return httpx.Response(200, json={"items": [{"text": "welfare", "session": S}]})
            if request.url.path == "/alerts/propose":
                return httpx.Response(200, json={"rule": {"keywords": ["welfare"], "triggers": ["dodge"]},
                                                 "explanation": "dodges on welfare", "source": "mistral"})
            return httpx.Response(200, json={"id": "al_1", **json.loads(request.content)})

        real = httpx.AsyncClient
        with mock.patch("despatch.mcp.backend.httpx.AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            async with Client(self.server) as c:
                found = await self.call(c, "search", {"query": "welfare"})
                made = await self.call(c, "alerts_create", {"description": "PM dodges on welfare", "sitting": S})
        self.assertEqual(found["items"][0]["text"], "welfare")
        self.assertEqual(made["rule"]["id"], "al_1")
        self.assertEqual(made["explanation"], "dodges on welfare")
        self.assertEqual(seen[0][:3], ("GET", "/live/search", "welfare"))
        self.assertEqual([x[:2] for x in seen[1:]], [("POST", "/alerts/propose"), ("POST", "/alerts/rules")])
        self.assertEqual(json.loads(seen[1][3]), {"sentence": "PM dodges on welfare"})
        self.assertEqual(json.loads(seen[2][3]), {"keywords": ["welfare"], "triggers": ["dodge"], "sessions": [S],
                                                  "sentence": "PM dodges on welfare"})

    async def test_resources(self):
        async with Client(self.server) as c:
            self.assertEqual([str(r.uri) for r in (await c.list_resources()).resources], ["marx://sittings"])
            templates = {t.uri_template for t in (await c.list_resource_templates()).resource_templates}
            self.assertEqual(templates, {"marx://sittings/{sitting_id}", "marx://sittings/{sitting_id}/transcript"})
            md = (await c.read_resource(f"marx://sittings/{S}/transcript")).contents[0].text
            self.assertIn("**12:03 Terry Jermy**", md)
            self.assertIn(CLIP, md)
            one = json.loads((await c.read_resource(f"marx://sittings/{S}")).contents[0].text)
            self.assertEqual(one["counts"]["turns"], 24)


class HttpBackendTest(unittest.IsolatedAsyncioTestCase):
    """The stdio server's default backend (/api/v1 with a key) answers exactly like the in-process one."""

    async def test_same_answers_through_the_api(self):
        from despatch.api.auth import Auth
        from despatch.api.keys import KeyStore, open_db
        from despatch.api.router import build_router
        from despatch.api.webhooks import WebhookStore
        d = data()
        db = open_db(":memory:")
        keys = KeyStore(db)
        key, _ = keys.create("mcp", ["read"], rate_per_min=10_000)
        app = FastAPI()
        app.include_router(build_router(d, Auth(keys), WebhookStore(db)))
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {key}"})
        remote, local = HttpBackend("http://marx.test", key, client=client), LocalBackend(d)
        for name, args in [("sittings", ()), ("dodges", (S,)), ("claims", (S,)), ("scoreboard", (S,)),
                           ("positions", (S,)), ("commitments", (S,)), ("turns", (S,)), ("sitting_detail", (S,)),
                           ("speaker_profile", (S, "Badenoch")), ("briefing", (S,))]:
            self.assertEqual(await remote.call(name, *args), json.loads(json.dumps(await local.call(name, *args))), name)
        no_key = HttpBackend("http://marx.test", None, client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app)))
        with self.assertRaisesRegex(Exception, "MARX_API_KEY"):
            await no_key.call("sittings")
        await client.aclose()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StreamableHttpTest(unittest.IsolatedAsyncioTestCase):
    """/mcp mounted by `install`, behind API keys, called by the SDK's streamable HTTP client."""

    @classmethod
    def setUpClass(cls):
        from despatch.api import install
        cls.port = free_port()
        app = FastAPI()
        cls.db = Path(tempfile.mkdtemp()) / "api.sqlite3"
        cls.data = install(app, fixture_hub(), lambda: {S: all_sessions()[S]}, port=cls.port, db_path=cls.db,
                           webhooks=False)
        cls.data.briefings = BriefingStore(Path(tempfile.mkdtemp()))
        from despatch.api.keys import KeyStore, open_db
        cls.key, _ = KeyStore(open_db(cls.db)).create("mcp-http", ["read"], rate_per_min=10_000)
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=cls.port, log_level="warning"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)

    def client(self, key: str | None):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        return Client(streamable_http_client(f"http://127.0.0.1:{self.port}/mcp",
                                             http_client=httpx2.AsyncClient(headers=headers, timeout=30)))

    async def test_tools_over_http_with_a_key(self):
        async with self.client(self.key) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            self.assertEqual(names, TOOLS)
            r = await c.call_tool("scoreboard", {"sitting": S})
            self.assertFalse(r.is_error)
            self.assertEqual(r.structured_content["items"][0]["speaker"]["name"], "Andy Burnham")

    async def test_http_needs_a_key(self):
        r = httpx.post(f"http://127.0.0.1:{self.port}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(r.status_code, 401)
        r = httpx.post(f"http://127.0.0.1:{self.port}/mcp", json={}, headers={"Authorization": "Bearer marx_x_y"})
        self.assertEqual(r.status_code, 401)
        with mock.patch.dict(os.environ, {"DESPATCH_API_OPEN": "1"}):       # dev: localhost without a key
            async with self.client(None) as c:
                self.assertEqual(len((await c.list_tools()).tools), len(TOOLS))

    async def test_api_is_mounted_too(self):
        r = await asyncio.to_thread(httpx.get, f"http://127.0.0.1:{self.port}/api/v1/sittings",
                                    headers={"Authorization": f"Bearer {self.key}"})
        self.assertEqual(r.json()["items"][0]["id"], S)


if __name__ == "__main__":
    unittest.main()
