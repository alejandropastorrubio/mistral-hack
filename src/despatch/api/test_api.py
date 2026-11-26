"""Public API v1 on a real sitting's events: endpoints, keys, scopes, rate limit, exports, webhooks CRUD.

    uv run --no-sync python -m unittest src/despatch/api/test_api.py
"""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from fastapi import FastAPI
from fastapi.testclient import TestClient

from despatch.api.auth import Auth
from despatch.api.keys import KeyStore, RateLimiter, open_db
from despatch.api.router import build_router
from despatch.api.service import MarxData
from despatch.api.webhooks import WebhookStore
from despatch.hub.store import Hub
from despatch.live.briefing_export import BriefingStore
from despatch.live.sessions import all_sessions

FIXTURE = Path(__file__).resolve().parents[3] / "fixtures/api/pmqs_2026-11-18.jsonl"
S = "2026-11-18-pmqs"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def public_resolver(host, port):
    return ["93.184.215.14"]


def private_resolver(host, port):
    return ["10.0.0.7"]


def make_app(clock=None):
    hub = Hub()
    hub.publish([json.loads(x) for x in FIXTURE.read_text().splitlines() if x.strip()])
    tmp = tempfile.mkdtemp()
    db = open_db(":memory:")
    keys = KeyStore(db)
    limiter = RateLimiter(clock) if clock else RateLimiter()
    data = MarxData(hub, lambda: {S: all_sessions()[S]}, BriefingStore(Path(tmp)))
    app = FastAPI()
    app.include_router(build_router(data, Auth(keys, limiter), WebhookStore(db), resolver=public_resolver))
    return app, keys, hub, db


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, cls.keys, cls.hub, cls.db = make_app()
        cls.key, _ = cls.keys.create("tests", ["read", "webhooks"], rate_per_min=10_000)
        cls.read_only, _ = cls.keys.create("reader", ["read"], rate_per_min=10_000)
        cls.c = TestClient(cls.app)

    def get(self, path, key=None, **kw):
        return self.c.get(path, headers={"Authorization": f"Bearer {key or self.key}"}, **kw)

    # -- endpoints ----------------------------------------------------------------------------
    def test_sittings_and_detail(self):
        r = self.get("/api/v1/sittings").json()
        self.assertEqual(r["total"], 1)
        s = r["items"][0]
        self.assertEqual((s["id"], s["turns"], s["answers"]), (S, 24, 10))
        d = self.get(f"/api/v1/sittings/{S}").json()
        self.assertEqual(d["counts"]["commitments"], 7)
        self.assertTrue(d["url"].startswith("https://parliamentlive.tv/Event/Index/d0897357"))
        self.assertEqual(self.get("/api/v1/sittings/nope").status_code, 404)

    def test_every_item_cites_sitting_speaker_and_clip(self):
        for path in ("turns", "claims", "answers", "commitments", "positions", "scoreboard"):
            items = self.get(f"/api/v1/sittings/{S}/{path}").json()["items"]
            self.assertTrue(items, path)
            for it in items:
                cite = it.get("cite") or it["answer"]["cite"]
                self.assertEqual(cite["sitting"]["id"], S)
                self.assertTrue(cite["speaker"]["name"], path)
                self.assertTrue(cite["clip_url"].startswith(
                    "https://videoplayback.parliamentlive.tv/Player/Index/d0897357-58b5-4775-9162-6513214dc0ef?in="), path)
                self.assertRegex(cite["time_uk"], r"^\d\d:\d\d$")

    def test_answers_and_dodges(self):
        items = self.get(f"/api/v1/sittings/{S}/answers", params={"quality": "ambivalent,clear_non_reply"}).json()["items"]
        self.assertTrue(items)
        self.assertTrue(all(x["quality"] in ("ambivalent", "clear_non_reply") for x in items))
        clarity = [x for x in items if x["source"] == "clarity"]
        self.assertTrue(clarity and all(x["clarity_type"] for x in clarity))
        welfare = next(x for x in clarity if "welfare" in (x["question"]["quote"] or ""))
        self.assertEqual(welfare["question"]["cite"]["speaker"]["name"], "Kemi Badenoch")
        self.assertEqual(welfare["answer"]["cite"]["speaker"]["name"], "Andy Burnham")
        self.assertEqual(welfare["clarity_label"], "Too general to answer it")

    def test_claims_filter_by_verdict_and_speaker(self):
        bad = self.get(f"/api/v1/sittings/{S}/claims", params={"verdict": "contradicted"}).json()["items"]
        self.assertTrue(bad and all(x["verdict"] == "contradicted" and x["verdict_label"] == "False" for x in bad))
        self.assertTrue(all(x["conclusion"] for x in bad))
        mine = self.get(f"/api/v1/sittings/{S}/claims", params={"speaker": "Badenoch"}).json()["items"]
        self.assertTrue(mine and all(x["cite"]["speaker"]["name"] == "Kemi Badenoch" for x in mine))

    def test_scoreboard_matches_dashboard_rules(self):
        rows = self.get(f"/api/v1/sittings/{S}/scoreboard").json()["items"]
        golden = json.loads((FIXTURE.parent / "derive_expected.json").read_text())["pmqs"]["scoreboard"]
        self.assertEqual([r["speaker"]["key"] for r in rows], [g["key"] for g in golden])
        self.assertEqual([r["speeches"] for r in rows], [g["speeches"] for g in golden])
        self.assertEqual([r["answers_given"] for r in rows], [g["gave"] for g in golden])

    def test_speaker_profile(self):
        p = self.get(f"/api/v1/sittings/{S}/speakers/Badenoch").json()
        self.assertEqual(p["speaker"]["name"], "Kemi Badenoch")
        self.assertGreater(p["stats"]["speeches"], 0)
        self.assertEqual(self.get(f"/api/v1/sittings/{S}/speakers/Nobody").status_code, 404)

    def test_briefing_from_the_event_log(self):
        b = self.get(f"/api/v1/sittings/{S}/briefing").json()
        self.assertIn("Burnham", b["headline"])
        self.assertEqual(b["sitting"]["id"], S)

    def test_events_cursor_pages_through_everything_once(self):
        seen, cursor = [], 0
        while True:
            page = self.get("/api/v1/events", params={"since": cursor, "limit": 100}).json()
            seen += [e["seq"] for e in page["events"]]
            cursor = page["next_cursor"]
            if not page["has_more"]:
                break
        self.assertEqual(seen, list(range(1, self.hub.seq + 1)))
        qa = self.get("/api/v1/events", params={"types": "qa,commitment", "limit": 1000}).json()["events"]
        self.assertEqual({e["type"] for e in qa}, {"qa", "commitment"})

    def test_openapi_documents_v1(self):
        spec = self.c.get("/openapi.json").json()
        for p in ("/api/v1/sittings", "/api/v1/sittings/{session}/answers", "/api/v1/events", "/api/v1/webhooks",
                  "/api/v1/sittings/{session}/export/{name}"):
            self.assertIn(p, spec["paths"])

    # -- exports ------------------------------------------------------------------------------
    def test_csv_exports_parse(self):
        for kind in ("claims", "answers", "commitments", "scoreboard"):
            r = self.get(f"/api/v1/sittings/{S}/export/{kind}.csv")
            self.assertEqual(r.status_code, 200, kind)
            self.assertIn(f'marx-{S}-{kind}.csv', r.headers["content-disposition"])
            self.assertEqual(r.headers["x-ratelimit-limit"], "10000")
            rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
            self.assertGreater(len(rows), 1, kind)
            self.assertTrue(all(len(x) == len(rows[0]) for x in rows), kind)
        claims = list(csv.DictReader(io.StringIO(self.get(f"/api/v1/sittings/{S}/export/claims.csv").content.decode("utf-8-sig"))))
        self.assertEqual(len(claims), self.get(f"/api/v1/sittings/{S}/claims", params={"limit": 500}).json()["total"])

    def test_xlsx_opens(self):
        r = self.get(f"/api/v1/sittings/{S}/export/all.xlsx")
        self.assertEqual(r.headers["content-type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        z = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertIsNone(z.testzip())
        wb = ElementTree.fromstring(z.read("xl/workbook.xml"))
        names = [s.get("name") for s in wb.iterfind(".//m:sheet", NS)]
        self.assertEqual(names, ["claims", "answers", "commitments", "scoreboard"])
        sheet = ElementTree.fromstring(z.read("xl/worksheets/sheet4.xml"))
        rows = sheet.findall(".//m:row", NS)
        self.assertEqual(len(rows) - 1, len(self.get(f"/api/v1/sittings/{S}/scoreboard").json()["items"]))
        try:
            import openpyxl
        except ImportError:
            return
        book = openpyxl.load_workbook(io.BytesIO(r.content))
        self.assertEqual(book.sheetnames, names)
        self.assertEqual(book["scoreboard"]["A1"].value, "speaker")

    def test_bad_export_name(self):
        self.assertEqual(self.get(f"/api/v1/sittings/{S}/export/all.csv").status_code, 404)
        self.assertEqual(self.get(f"/api/v1/sittings/{S}/export/../../etc.csv").status_code, 404)

    def test_csv_neutralises_formulas(self):
        from despatch.api.export import to_csv
        out = to_csv(["a", "b"], [["=HYPERLINK(\"x\")", -3]]).decode("utf-8-sig")
        self.assertIn("'=HYPERLINK", out)
        self.assertIn(",-3", out)


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.now = [0.0]
        self.app, self.keys, _, self.db = make_app(clock=lambda: self.now[0])
        self.c = TestClient(self.app)

    def test_no_key_is_401(self):
        r = self.c.get("/api/v1/sittings")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.headers["www-authenticate"], 'Bearer realm="marx"')

    def test_wrong_or_revoked_key_is_401(self):
        key, who = self.keys.create("x", ["read"])
        self.assertEqual(self.c.get("/api/v1/sittings", headers={"Authorization": "Bearer " + key[:-1] + "A"}).status_code, 401)
        self.assertEqual(self.c.get("/api/v1/sittings", headers={"Authorization": "Bearer nonsense"}).status_code, 401)
        self.assertEqual(self.c.get("/api/v1/sittings", headers={"Authorization": "Basic abc"}).status_code, 401)
        self.assertEqual(self.c.get("/api/v1/sittings", headers={"Authorization": f"Bearer {key}"}).status_code, 200)
        self.keys.revoke(who.kid)
        self.assertEqual(self.c.get("/api/v1/sittings", headers={"Authorization": f"Bearer {key}"}).status_code, 401)

    def test_keys_are_stored_hashed(self):
        key, who = self.keys.create("x", ["read"])
        dump = "\n".join(self.db.iterdump())
        self.assertNotIn(key, dump)
        self.assertNotIn(key.split("_", 2)[2], dump)
        self.assertIn(who.kid, dump)

    def test_scopes(self):
        key, _ = self.keys.create("reader", ["read"])
        h = {"Authorization": f"Bearer {key}"}
        self.assertEqual(self.c.get("/api/v1/webhooks", headers=h).status_code, 403)
        hooks_only, _ = self.keys.create("hooks", ["webhooks"])
        self.assertEqual(self.c.get("/api/v1/sittings", headers={"Authorization": f"Bearer {hooks_only}"}).status_code, 403)
        with self.assertRaises(ValueError):
            self.keys.create("bad", ["admin"])

    def test_rate_limit_per_key(self):
        key, _ = self.keys.create("slow", ["read"], rate_per_min=3)
        other, _ = self.keys.create("other", ["read"], rate_per_min=3)
        h = {"Authorization": f"Bearer {key}"}
        codes = [self.c.get("/api/v1/sittings", headers=h).status_code for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])
        r = self.c.get("/api/v1/sittings", headers=h)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.headers["retry-after"], "20")
        self.assertEqual(self.c.get("/api/v1/sittings", headers={"Authorization": f"Bearer {other}"}).status_code, 200)
        self.now[0] += 20                                     # one token back (3 a minute)
        ok = self.c.get("/api/v1/sittings", headers=h)
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.headers["x-ratelimit-limit"], "3")

    def test_open_dev_mode_is_localhost_only(self):
        local = TestClient(self.app, client=("127.0.0.1", 50000))
        remote = TestClient(self.app, client=("203.0.113.9", 50000))
        self.assertEqual(local.get("/api/v1/sittings").status_code, 401)
        with mock.patch.dict(os.environ, {"DESPATCH_API_OPEN": "1"}):
            self.assertEqual(local.get("/api/v1/sittings").status_code, 200)
            self.assertEqual(remote.get("/api/v1/sittings").status_code, 401)
            self.assertEqual(local.get("/api/v1/sittings", headers={"Authorization": "Bearer bad"}).status_code, 401)


class WebhookApiTest(unittest.TestCase):
    def setUp(self):
        self.app, self.keys, _, _ = make_app()
        self.c = TestClient(self.app)
        self.a, _ = self.keys.create("a", ["webhooks"])
        self.b, _ = self.keys.create("b", ["webhooks"])

    def post(self, body, key=None):
        return self.c.post("/api/v1/webhooks", json=body, headers={"Authorization": f"Bearer {key or self.a}"})

    def test_create_list_deliveries_delete(self):
        r = self.post({"url": "https://hooks.example.com/marx", "types": ["qa", "check"], "session": S})
        self.assertEqual(r.status_code, 201, r.text)
        hook = r.json()
        self.assertTrue(hook["secret"].startswith("whsec_"))
        h = {"Authorization": f"Bearer {self.a}"}
        listed = self.c.get("/api/v1/webhooks", headers=h).json()["items"]
        self.assertEqual([x["id"] for x in listed], [hook["id"]])
        self.assertNotIn("secret", listed[0])                       # shown once only
        self.assertEqual(self.c.get(f"/api/v1/webhooks/{hook['id']}/deliveries", headers=h).json(), {"items": []})
        # another key cannot see or delete it
        hb = {"Authorization": f"Bearer {self.b}"}
        self.assertEqual(self.c.get("/api/v1/webhooks", headers=hb).json()["items"], [])
        self.assertEqual(self.c.delete(f"/api/v1/webhooks/{hook['id']}", headers=hb).status_code, 404)
        self.assertEqual(self.c.delete(f"/api/v1/webhooks/{hook['id']}", headers=h).status_code, 204)
        self.assertEqual(self.c.get(f"/api/v1/webhooks/{hook['id']}", headers=h).status_code, 404)

    def test_rejects_unsafe_urls(self):
        for url in ("http://hooks.example.com/x", "https://127.0.0.1/x", "https://10.1.2.3/x", "https://[::1]/x",
                    "https://169.254.169.254/latest", "https://localhost/x", "https://user:pw@hooks.example.com/",
                    "ftp://hooks.example.com/"):
            self.assertEqual(self.post({"url": url}).status_code, 422, url)
        self.assertEqual(self.post({"url": "https://hooks.example.com/x", "session": "nope"}).status_code, 404)


class PrivateDnsTest(unittest.TestCase):
    def test_a_public_name_that_resolves_privately_is_refused(self):
        db = open_db(":memory:")
        with self.assertRaises(ValueError):
            WebhookStore(db).create("k", "https://sneaky.example.com/", ["*"], resolve=private_resolver)


if __name__ == "__main__":
    unittest.main()
