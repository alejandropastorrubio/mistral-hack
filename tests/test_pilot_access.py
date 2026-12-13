"""Pilot authentication and authorization through the same ASGI gate as the deployed app."""
import asyncio
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from despatch.live import access, server


class SharedAccessTests(unittest.TestCase):
    def test_old_links_do_not_authenticate_and_login_uses_post(self):
        gate = access.AccessGate(server.api, key="demo-key")
        client = TestClient(gate, base_url="https://testserver")
        page = client.get("/?session=chair&key=demo-key")
        self.assertEqual(page.status_code, 401)
        self.assertEqual(str(page.url), "https://testserver/?session=chair")
        self.assertNotIn("demo-key", page.text)
        self.assertIn('method="post"', page.text)
        self.assertFalse(client.cookies)
        self.assertEqual(client.get("/live/sessions").status_code, 401)
        response = client.post("/auth/login?session=chair&key=other", data={"key": "demo-key"},
                               follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/?session=chair")
        self.assertNotIn("demo-key", response.headers["set-cookie"])
        for flag in ("HttpOnly", "Secure", "SameSite=lax"):
            self.assertIn(flag, response.headers["set-cookie"])
        cookie = client.cookies[access.COOKIE]
        self.assertEqual(client.get("/live/jobs").status_code, 200)
        client.post("/auth/logout", follow_redirects=False)
        self.assertEqual(client.get("/live/jobs", headers={"cookie": f"{access.COOKIE}={cookie}"}).status_code, 401)

    def test_loopback_only_exempts_internal_hub_traffic(self):
        client = TestClient(access.AccessGate(server.api, key="secret"), client=("127.0.0.1", 8123))
        self.assertEqual(client.get("/hub/state").status_code, 200)
        self.assertEqual(client.get("/hub/state", headers={"x-forwarded-for": "127.0.0.1"}).status_code, 401)
        self.assertEqual(client.get("/hub/state", headers={"origin": "http://testserver"}).status_code, 401)
        self.assertEqual(client.get("/live/jobs").status_code, 401)
        self.assertEqual(client.post("/auth/login", data={"key": "secret"},
                                     headers={"origin": "https://other.invalid"}).status_code, 403)


class IndividualAccessTests(unittest.TestCase):
    def setUp(self):
        from despatch.hub.store import Hub
        from despatch.live import sessions
        from despatch.live.storage import ArchiveIndex, MediaStore

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        (self.data / ".arco-pilot-data").write_text("client=demo\n")
        self.accounts = access.Accounts(self.data, "demo")
        self.gate = access.AccessGate(server.api, accounts=self.accounts)
        archive = ArchiveIndex(":memory:")
        self.addCleanup(archive.close)
        media = MediaStore(thumbs_dir=self.data / "thumbs", faces_dir=self.data / "faces")
        for p in (patch.object(sessions, "IMPORTED", self.data / "sessions"),
                  patch.object(server, "media_store", media), patch.object(server.bill_intake, "forget_session"),
                  patch.object(server.grounding, "DOCS_DIR", self.data / "docs"),
                  patch.object(server, "archive", archive), patch.object(server, "hub", Hub()),
                  patch.object(server, "runtimes", {}), patch.object(server, "bill_preload", ENABLED=False)):
            p.start()
            self.addCleanup(p.stop)
        cfg = sessions.SessionConfig("sample", "Title", "House", "2026-01-01", "2026-01-01T00:00:00Z",
                                     "", None, "", (), "", imported=True)
        cfg.save()
        self.viewer = self.sign_in("ada", "viewer")
        self.editor = self.sign_in("ben", "editor")

    def sign_in(self, name, role):
        client = TestClient(self.gate)
        key = self.accounts.issue(name, role)
        self.assertNotIn(key, (self.accounts.users / name).read_text())
        response = client.post("/auth/login", data={"user": name, "key": key}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertNotIn(key, self.accounts.log.read_text())
        return client

    def test_independent_revocation_and_no_cookie_revival_after_reissue(self):
        self.assertEqual(self.viewer.get("/live/sessions").json()["access"], {"name": "ada", "role": "viewer"})
        self.accounts.revoke("ada")
        new = self.sign_in("ada", "editor")
        self.assertEqual(self.viewer.get("/live/jobs").status_code, 401)
        self.assertEqual(new.get("/live/jobs").status_code, 200)
        self.assertEqual(self.editor.get("/live/jobs").status_code, 200)
        self.accounts.revoke("ben")
        self.assertEqual(self.editor.get("/live/jobs").status_code, 401)
        self.assertEqual(new.get("/live/jobs").status_code, 200)

    def test_isolation_and_fail_closed(self):
        with self.assertRaises(ValueError):
            access.Accounts(self.data, "different")
        with self.assertRaises(FileExistsError):
            self.accounts.issue("ada", "editor")
        with self.assertRaises(ValueError):
            self.accounts.issue("../user", "viewer")
        client = TestClient(access.AccessGate(server.api, key="legacy", accounts=self.accounts))
        self.assertEqual(client.post("/auth/login", data={"key": "legacy"}).status_code, 401)
        (self.accounts.users / "ada").write_text("invalid")
        self.assertEqual(self.viewer.get("/live/jobs").status_code, 401)
        self.assertEqual(self.editor.get("/live/jobs").status_code, 200)
        with patch.object(access, "SESSION_SECONDS", 0):
            expired = self.sign_in("cory", "viewer")
            self.assertEqual(expired.get("/live/jobs").status_code, 401)

    def test_writes_and_audio_require_editor_even_with_a_valid_viewer_cookie(self):
        for method, path in [("PATCH", "/live/sessions/sample"), ("DELETE", "/live/sessions/sample"),
                             ("POST", "/live/reset"), ("POST", "/live/upload"), ("POST", "/hub/events"),
                             ("POST", "/live/claims/c1/verify"), ("POST", "/live/sessions/sample/analyse"),
                             ("POST", "/live/sessions/sample/turns/t1/identity"), ("POST", "/live/briefing")]:
            with self.subTest(path=path):
                self.assertEqual(self.viewer.request(method, path).status_code, 403)
        with self.assertRaises(WebSocketDisconnect) as caught:
            with self.viewer.websocket_connect("/live/audio"):
                self.fail("viewer admitted")
        self.assertEqual(caught.exception.code, 1008)
        self.assertEqual(self.editor.post("/hub/events", json=[]).status_code, 403)
        self.assertEqual(self.editor.patch("/live/sessions/sample", json={"title": "private title"}).status_code, 200)
        export = self.viewer.get("/live/sessions/sample/export?prepared_for=private-recipient")
        self.assertEqual(export.status_code, 200)
        self.assertEqual(export.json()["session"]["title"], "private title")
        self.assertIn("no-store", export.headers["cache-control"])
        self.assertEqual(self.editor.delete("/live/sessions/sample").status_code, 200)
        audit = self.accounts.log.read_text()
        for secret in ("private title", "private-recipient", self.viewer.cookies[access.COOKIE]):
            self.assertNotIn(secret, audit)
        events = [json.loads(line) for line in audit.splitlines()]
        actions = [(e["actor"], e["method"], e["action"], e["status"]) for e in events
                   if e.get("session_id") == "sample"]
        self.assertEqual(actions, [("ben", "PATCH", "/live/sessions/{session_id}", 200),
                                   ("ada", "GET", "/live/sessions/{session_id}/export", 200),
                                   ("ben", "DELETE", "/live/sessions/{session_id}", 200)])

    def test_reader_gets_never_schedule_new_model_work(self):
        server.hub.publish([{"type": "turn", "id": "t1", "session": "sample", "speaker": "A",
                             "side": "government", "text": "One.", "t_start": 0, "t_end": 2}])
        with (patch.object(server, "runtime", AsyncMock()) as runtime,
              patch.object(server, "_schedule_missing_translations") as schedule,
              patch.object(server, "_translate_transcript", AsyncMock()) as translate):
            self.assertEqual(self.viewer.get("/live/state?session=sample&lang=es").status_code, 200)
            self.assertEqual(self.viewer.get("/live/chapters?session=sample").status_code, 200)
            path = "/live/transcript/export?session=sample"
            self.assertEqual(self.viewer.get(path).status_code, 200)
            self.assertEqual(self.viewer.get(path + "&mode=bilingual&lang=es").status_code, 403)
            schedule.assert_not_called()
            runtime.assert_not_awaited()
            translate.assert_not_awaited()
            self.assertEqual(self.editor.get("/live/state?session=sample&lang=es").status_code, 200)
            schedule.assert_called_once()

    def test_live_reader_disconnects_on_revoke_without_subscribing_to_translation(self):
        async def exercise():
            sent = []
            cookie = f"{access.COOKIE}={self.viewer.cookies[access.COOKIE]}"
            scope = {"type": "http", "method": "GET", "path": "/live/stream", "scheme": "http",
                     "headers": [(b"cookie", cookie.encode())], "query_string": b"session=sample&lang=es&turn_lang=es",
                     "asgi": {"version": "3.0", "spec_version": "2.4"}}

            async def send(message):
                sent.append(message)
                if message.get("body") == b": connected\n\n":
                    self.accounts.revoke("ada")

            before = len(server.bus.subs)
            with (patch.object(access, "RECHECK_SECONDS", 0.02),
                  patch.object(server.translator, "viewer_joined") as live,
                  patch.object(server.translator, "turn_viewer_joined") as turns):
                await asyncio.wait_for(self.gate(scope, asyncio.Event().wait, send), 2)
                live.assert_not_called()
                turns.assert_not_called()
            self.assertEqual(len(server.bus.subs), before)
            self.assertEqual(sent[0]["status"], 200)
            self.assertFalse(sent[-1].get("more_body"))
        asyncio.run(exercise())

    def test_operator_cli_and_content_restore_preserve_revocations(self):
        env = dict(os.environ, ARCO_CLIENT="demo", ARCO_DATA_DIR=str(self.data), ARCO_REQUIRE_PERSISTENT_DISK="0")
        tool = Path(__file__).resolve().parents[1] / "deploy/pilot/arco_data.py"

        def run(*args):
            return subprocess.check_output([sys.executable, *args], env=env, text=True,
                                           stderr=subprocess.PIPE, timeout=10).strip()

        cli = ("-m", "despatch.live.accounts")
        key = run(*cli, "issue", "sam", "viewer")
        self.assertIn("sam viewer", run(*cli, "list"))
        sam = TestClient(self.gate)
        self.assertEqual(sam.post("/auth/login", data={"user": "ben", "key": key}).status_code, 401)
        self.assertEqual(sam.post("/auth/login", data={"user": "sam", "key": key},
                                  follow_redirects=False).status_code, 303)
        backup = run("-I", tool, "backup")
        with tarfile.open(backup) as tar:
            self.assertFalse(any(name.startswith(".arco-") for name in tar.getnames()))
        run(*cli, "revoke", "sam")
        run("-I", tool, "restore", backup, "--confirm", "demo", "--purge-epoch", "none")
        self.assertNotIn("sam viewer", run(*cli, "list"))
        self.assertEqual(sam.get("/live/jobs").status_code, 401)
        self.assertEqual(self.viewer.get("/live/jobs").status_code, 200)
        self.assertEqual(sam.post("/auth/login", data={"user": "sam", "key": key}).status_code, 401)
        self.assertIn('"action":"revoke"', self.accounts.log.read_text())

    def test_revocation_closes_already_open_audio(self):
        with patch.object(access, "RECHECK_SECONDS", 0.02):
            with self.editor.websocket_connect("/live/audio") as ws:
                self.accounts.revoke("ben")
                self.assertEqual(ws.receive()["type"], "websocket.close")
        self.assertEqual(self.viewer.get("/live/jobs").status_code, 200)
