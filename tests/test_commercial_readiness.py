"""Tests for commercial pilot readiness: Arco default brand, search guardrails, BYO docs, and briefing exports."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient

from despatch.contracts import CheckEvent
from despatch.factcheck import grounding, worker
from despatch.factcheck.packs import pack_for
from despatch.hub.store import Hub
from despatch.live import server
from despatch.live.sessions import SessionConfig


# Offline suite: the pre-sitting Bills API warm-up (on by default in production) is deliberately off here, so no
# runtime this module starts can reach the network. The Bill tests switch it on explicitly, against fixtures.
_BILL_PRELOAD_OFF = patch("despatch.factcheck.statute.preload.ENABLED", False)


def setUpModule():
    _BILL_PRELOAD_OFF.start()


def tearDownModule():
    _BILL_PRELOAD_OFF.stop()

ROOT = Path(__file__).resolve().parents[1]


def _cfg(sid: str = "2026-12-08-pilot") -> SessionConfig:
    return SessionConfig(
        id=sid,
        title="Energy Committee Oral Evidence",
        house="House of Commons",
        date="2026-12-08",
        clip_start_utc="2026-12-08T10:00:00Z",
        video="",
        parliamentlive_event=None,
        chair="Chair",
        government_parties=("Labour",),
        briefing="Oral evidence on energy grid investment.",
        uk_commons=False,
        imported=True,
    )


class BrandAndBudgetTests(unittest.TestCase):
    def test_arco_is_default_brand_and_switch_is_hidden(self):
        brand_js = (ROOT / "web" / "brand.js").read_text(encoding="utf-8")
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("const BRAND_LEVER = 1;", brand_js)
        self.assertIn("<title>Arco</title>", index_html)
        self.assertIn('id="brand-switch"', index_html)
        self.assertIn('data-i18n-title="brand.group_title" hidden>', index_html)

    def test_session_verify_budget_enforces_modes_and_caps(self):
        budget = worker.SessionVerifyBudget()
        self.assertEqual(budget.allow_auto("s1", "c_1", mode="on_demand", limit=10), (False, "on_demand"))
        self.assertEqual(budget.allow_auto("s1", "c_1", mode="budgeted", limit=2), (True, None))
        self.assertEqual(budget.allow_auto("s1", "c_1", mode="budgeted", limit=2), (True, None))  # idempotent
        self.assertEqual(budget.allow_auto("s1", "c_2", mode="budgeted", limit=2), (True, None))
        self.assertEqual(budget.allow_auto("s1", "c_3", mode="budgeted", limit=2), (False, "budget_capped"))
        self.assertEqual(budget.count("s1"), 2)
        budget.clear_session("s1")
        self.assertEqual(budget.count("s1"), 0)
        self.assertEqual(budget.allow_auto("s1", "c_3", mode="budgeted", limit=2), (True, None))


class GroundingAndCorpusFirstTests(unittest.IsolatedAsyncioTestCase):
    def test_reference_document_crud_and_excerpt_matching(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = Path(tmp)
            rec = grounding.add_document(
                "sess-1",
                label="Finance Bill Clause 14",
                text="Clause 14 caps the windfall levy at 35% of extraordinary profits through March 2029.",
                publisher="HM Treasury",
                date="2026-11-01",
                docs_dir=docs_dir,
            )
            self.assertEqual(rec["source_type"], "reference")
            self.assertTrue(rec["url"].startswith("https://"))
            self.assertEqual(len(grounding.list_documents("sess-1", docs_dir=docs_dir)), 1)

            evidence = grounding.session_evidence(
                "sess-1",
                {"argument": "The bill caps the windfall levy at 35%", "quote": "35%", "numbers": ["35%"]},
                docs_dir=docs_dir,
            )
            self.assertEqual(len(evidence), 1)
            self.assertIn("35%", evidence[0]["text"])
            self.assertEqual(evidence[0]["source_type"], "reference")

            self.assertTrue(grounding.delete_document("sess-1", rec["id"], docs_dir=docs_dir))
            self.assertEqual(grounding.list_documents("sess-1", docs_dir=docs_dir), [])

    def test_reference_documents_honour_the_as_of_cutoff(self):
        from despatch.factcheck.asof import AsOf

        claim = {"argument": "The windfall levy is capped at 35%", "numbers": ["35%"]}
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = Path(tmp)
            dated = (("Earlier briefing", "2026-01-10"), ("Later amendment", "2026-03-01"), ("Undated notes", None))
            for label, date in dated:
                grounding.add_document("sess-asof", label=label, text=f"{label}: the windfall levy is capped at 35%.",
                                       date=date, docs_dir=docs_dir)
            labels = lambda as_of: sorted(e["label"] for e in grounding.session_evidence(  # noqa: E731
                "sess-asof", claim, docs_dir=docs_dir, as_of=as_of))
            everything = ["Earlier briefing", "Later amendment", "Undated notes"]
            self.assertEqual(labels(None), everything)
            self.assertEqual(labels(AsOf(None, False, "none")), everything)
            # A replay of the 2026-02-01 sitting cannot cite an amendment dated after it; undated analyst docs stay.
            self.assertEqual(labels(AsOf("2026-02-01", False, "date")), ["Earlier briefing", "Undated notes"])

    async def test_corpus_first_resolves_claim_without_web_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = Path(tmp)
            doc_text = "Section 8 establishes a £12 billion grid modernisation fund over five years starting in 2027."
            rec = grounding.add_document(
                "sess-corpus",
                label="Energy Bill 2026",
                text=doc_text,
                publisher="Parliament Bill",
                docs_dir=docs_dir,
            )
            claim = {
                "id": "c_0001_1",
                "session": "sess-corpus",
                "speaker": "Minister",
                "argument": "Section 8 sets up a £12 billion grid modernisation fund over five years.",
                "quote": "£12 billion grid modernisation fund",
                "numbers": ["£12 billion"],
                "checkable": True,
                "source_lang": "en",
            }
            fake_verdict = worker.Verdict(
                status="supported",
                summary="Section 8 of the Energy Bill 2026 directly sets out the £12 billion five-year fund.",
                conclusion="Energy Bill 2026 confirms the £12 billion five-year grid fund.",
                sources=[
                    worker.Source(
                        label="Energy Bill 2026",
                        url=rec["url"],
                        quote="establishes a £12 billion grid modernisation fund over five years",
                    )
                ],
            )
            reported = []

            async def report_sources(sources):
                reported.extend(sources)

            class _FailIfSearched:
                class beta:
                    class conversations:
                        @staticmethod
                        async def start_async(*args, **kwargs):
                            raise AssertionError("Web search must not run when reference docs resolve the claim")

            with (
                patch.object(grounding, "DOCS_DIR", docs_dir),
                patch.object(worker, "CORPUS_FIRST", True),
                patch.object(worker, "run_fast_editor", AsyncMock(return_value=fake_verdict)),
            ):
                verdict = await worker.check_pack_claim(
                    None,
                    _FailIfSearched(),
                    claim,
                    None,
                    report_sources,
                    pack=pack_for("intl"),
                )

            self.assertEqual(verdict.status, "supported")
            self.assertEqual(len(verdict.sources), 1)
            self.assertEqual(verdict.sources[0].source_type, "reference")
            self.assertEqual(len(reported), 1)
            # Confirm the verdict conforms to the strict wire contract
            evt = worker.initial_check(claim)
            worker.apply_verdict(evt, verdict, final=True)
            CheckEvent.model_validate(evt)


class CommercialEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.docs_dir = Path(self.tmp.name) / "docs"
        self.hub = Hub()
        self.cfg = _cfg()
        self.hub.publish([
            {
                "type": "turn",
                "session": self.cfg.id,
                "id": "t_0001",
                "t_start": 0.0,
                "t_end": 25.0,
                "speaker": "Alex Rivera",
                "speaker_key": "alex-rivera",
                "side": "government",
                "party": "Labour",
                "text": "The energy bill invests £12 billion in grid upgrades by 2030.",
            },
            {
                "type": "claim",
                "session": self.cfg.id,
                "id": "c_0001_1",
                "turn_id": "t_0001",
                "speaker": "Alex Rivera",
                "speaker_key": "alex-rivera",
                "topic": "Energy",
                "topic_id": "energy",
                "argument": "The energy bill invests £12 billion in grid upgrades by 2030.",
                "quote": "invests £12 billion in grid upgrades by 2030",
                "t_audio": 12.0,
                "checkable": True,
            },
            {
                "type": "check",
                "session": self.cfg.id,
                "id": "k_0001_1",
                "claim_id": "c_0001_1",
                "status": "supported",
                "summary": "Confirmed in HM Treasury budget paper.",
                "conclusion": "HM Treasury confirms £12 billion grid upgrade allocation.",
                "final": True,
                "sources": [
                    {"label": "HM Treasury Budget", "url": "https://www.gov.uk/budget-2026"}
                ],
            },
            {
                "type": "briefing",
                "session": self.cfg.id,
                "id": "briefing",
                "headline": "Committee presses minister on £12bn grid funding timeline",
                "summary": (
                    "Ministers defended the five-year capital allocation while committee members questioned risk."
                ),
                "sides": [
                    {
                        "side": "Government",
                        "case": "£12bn fund unlocks private transmission investment.",
                        "strongest": "Statutory backing in Clause 8.",
                        "weakest": "No regional breakdown yet.",
                    }
                ],
                "quotes": [
                    {"speaker": "Alex Rivera", "quote": "The energy bill invests £12 billion in grid upgrades."}
                ],
                "watch_next": ["Regional grid allocation schedule due Friday"],
            },
        ])
        self.patches = [
            patch.object(server, "hub", self.hub),
            patch.object(server, "all_sessions", return_value={self.cfg.id: self.cfg}),
            patch.object(grounding, "DOCS_DIR", self.docs_dir),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(server.api)

    def test_briefing_exports_docx_html_and_email(self):
        docx_res = self.client.get(
            f"/live/briefing/export?session={self.cfg.id}&format=docx&prepared_for=Acme+Public+Affairs"
        )
        self.assertEqual(docx_res.status_code, 200)
        self.assertIn("wordprocessingml.document", docx_res.headers["content-type"])
        with zipfile.ZipFile(io.BytesIO(docx_res.content)) as zf:
            names = set(zf.namelist())
            expected = {"[Content_Types].xml", "word/document.xml", "word/styles.xml", "word/_rels/document.xml.rels"}
            self.assertTrue(expected <= names)
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
            self.assertIn("ACME PUBLIC AFFAIRS", doc_xml)
            self.assertIn("Committee presses minister on £12bn grid funding timeline", doc_xml)
            self.assertIn("https://www.gov.uk/budget-2026", rels_xml)

        html_res = self.client.get(f"/live/briefing/export?session={self.cfg.id}&format=html&prepared_for=Client+Board")
        self.assertEqual(html_res.status_code, 200)
        self.assertIn("@media print", html_res.text)
        self.assertIn("Prepared for: Client Board", html_res.text)
        self.assertIn("https://www.gov.uk/budget-2026", html_res.text)

        email_res = self.client.get(f"/live/briefing/export?session={self.cfg.id}&format=email")
        self.assertEqual(email_res.status_code, 200)
        self.assertIn("EXECUTIVE BRIEFING: Energy Committee Oral Evidence", email_res.text)
        self.assertIn("HM Treasury Budget (https://www.gov.uk/budget-2026)", email_res.text)

    def test_briefing_export_rejects_non_http_source_links(self):
        from despatch.live.briefing_export import render_briefing_docx, render_briefing_html

        report = {
            "briefing": {"headline": "Test"},
            "claims": [
                {
                    "speaker": "Alex Rivera",
                    "verdict": "context",
                    "argument": "Test claim",
                    "sources": [{"label": "Bad <Source>", "url": "javascript:alert(1)"}],
                }
            ],
        }
        html_out = render_briefing_html(report, self.cfg)
        self.assertNotIn("javascript:", html_out.lower())
        self.assertIn("Bad &lt;Source&gt;", html_out)
        docx_bytes = render_briefing_docx(report, self.cfg)
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
            self.assertNotIn("javascript:", rels_xml.lower())

    def test_on_demand_verify_endpoint_publishes_verify_request(self):
        res = self.client.post(f"/live/claims/c_0001_1/verify?session={self.cfg.id}")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["ok"])
        requests = [e for e in self.hub.events if e.get("type") == "verify.request"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["claim_id"], "c_0001_1")

        missing = self.client.post(f"/live/claims/c_missing/verify?session={self.cfg.id}")
        self.assertEqual(missing.status_code, 404)

    def test_reference_docs_rest_endpoints(self):
        create = self.client.post(
            f"/live/sessions/{self.cfg.id}/docs",
            json={
                "label": "Draft Energy Bill",
                "text": "Clause 8 authorises £12 billion in capital grid spending over 2027-2031.",
                "publisher": "DESNZ",
            },
        )
        self.assertEqual(create.status_code, 201)
        doc_id = create.json()["doc"]["id"]

        listed = self.client.get(f"/live/sessions/{self.cfg.id}/docs")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["docs"]), 1)

        upload = self.client.post(
            f"/live/sessions/{self.cfg.id}/docs",
            files={
                "file": (
                    "amendment.txt",
                    b"Amendment 42 requires quarterly reporting on grid connection queues.",
                    "text/plain",
                )
            },
            data={"label": "Amendment 42"},
        )
        self.assertEqual(upload.status_code, 201)
        self.assertEqual(len(self.client.get(f"/live/sessions/{self.cfg.id}/docs").json()["docs"]), 2)

        deleted = self.client.delete(f"/live/sessions/{self.cfg.id}/docs/{doc_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(len(self.client.get(f"/live/sessions/{self.cfg.id}/docs").json()["docs"]), 1)


if __name__ == "__main__":
    unittest.main()
