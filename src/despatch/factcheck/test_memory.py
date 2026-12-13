"""Bounded memory for Bill prints, and what Bill evidence looks like end to end: in the editor payload (full clause
text with legal metadata) and on the hub (labels and legal fields only, never bulk text)."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from despatch.factcheck import grounding, worker
from despatch.factcheck.statute import akn, index, intake, preload
from despatch.factcheck.statute.http import CAPS
from despatch.factcheck.statute_fixtures import BILL_TITLE, Router, bill_routes, fixture, reset_state
from despatch.factcheck.worker import EditorSource, Verdict
from despatch.live import sessions
from despatch.live.sessions import SessionConfig

MAX_EVENT_FIELD = 2000


def inflated_akn(target_bytes: int = 3_800_000) -> bytes:
    """The real AKN envelope with a body of ~1,900 long clauses (just under the 4 MB download cap)."""
    raw = fixture("akn_bill_4125_hl40_trimmed.xml").decode("utf-8")
    head, rest = raw.split("<body>", 1)
    tail = rest.split("</body>", 1)[1]
    words = " ".join(["the Secretary of State may by regulations make provision about airport charges"] * 22)
    sections, size, n = [], len(head) + len(tail), 0
    while size < target_bytes and n < akn.MAX_PROVISIONS - 50:
        n += 1
        block = (f'<section class="prov1" eId="sec_{n}"><num>{n}</num><heading>Heading {n}</heading>'
                 f'<subsection class="prov2" eId="sec_{n}__subsec_1"><num>(1)</num><content><p>{words}.</p>'
                 f'</content></subsection></section>')
        sections.append(block)
        size += len(block.encode())
    return (head + "<body>" + "".join(sections) + "</body>" + tail).encode("utf-8")


def walk_strings(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from walk_strings(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index_, item in enumerate(value):
            yield from walk_strings(item, f"{path}[{index_}]")
    elif isinstance(value, str):
        yield path, value


class MemoryTests(unittest.TestCase):
    def test_extracting_a_large_print_stays_well_under_80_mb(self):
        raw = inflated_akn()
        self.assertLessEqual(len(raw), CAPS["akn"])
        tracemalloc.start()
        try:
            found = akn.extract(raw, max_bytes=CAPS["akn"])
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertGreater(len(found.provisions), 1000)
        self.assertLess(peak, 80 * 1024 * 1024, f"peak {peak / 1e6:.1f} MB")

    def test_too_many_provisions_is_refused(self):
        raw = fixture("akn_bill_4125_hl40_trimmed.xml").decode("utf-8")
        head, rest = raw.split("<body>", 1)
        tail = rest.split("</body>", 1)[1]
        body = "".join(f'<section class="prov1" eId="sec_{n}"><num>{n}</num><content><p>x</p></content></section>'
                       for n in range(1, akn.MAX_PROVISIONS + 2))
        with self.assertRaises(akn.AknError):
            akn.extract((head + "<body>" + body + "</body>" + tail).encode())


def capture_events(publish_mock) -> list[dict]:
    return [json.loads(json.dumps(call.args[1])) for call in publish_mock.await_args_list]


class EndToEndTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        self.patches = [patch.object(grounding, "DOCS_DIR", root / "docs"),
                        patch.object(intake, "UPLOAD_DIR", root / "uploads"),
                        patch.object(sessions, "IMPORTED", root / "sessions"),
                        patch.object(worker, "DEEP_FALLBACK", False)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.folder.cleanup()

    def assert_no_bulk_text(self, events: list[dict]):
        for event in events:
            for path, value in walk_strings(event):
                self.assertLessEqual(len(value), MAX_EVENT_FIELD, f"{path} carries {len(value)} characters")
            for source in event.get("sources") or []:
                self.assertNotIn("text", source)
                self.assertNotIn("legal", source)

    async def test_uk_api_print_reaches_the_editor_whole_and_the_hub_without_text(self):
        cfg = SessionConfig(id="2026-07-20-lords-3r", title="Third reading", house="House of Lords", date="2026-07-20",
                            clip_start_utc="2026-07-20T10:00:00Z", video="x.mp4", parliamentlive_event=None, chair="",
                            government_parties=(), briefing=f"Third reading of the {BILL_TITLE}.")
        router = Router(bill_routes())
        async with router.client() as bills_client:
            await preload.preload_session(cfg, None, bills_client)
        quote = "The Secretary of State must lay a copy of the review before both Houses of Parliament."
        payloads: list[str] = []

        async def editor(_mistral, payload, *args, **kwargs):
            payloads.append(payload)
            source = next(item for item in json.loads(payload)["sources"] if "#clause-7" in item["url"])
            return Verdict(status="supported", summary="The printed clause says so.",
                           sources=[EditorSource(label=source["label"], url=source["url"], quote=quote)])

        claim = {"type": "claim", "id": "c_bill", "session": cfg.id, "checkable": True, "t_audio": 5,
                 "quote": "Clause 7 of this Bill makes the Secretary of State lay the review before both Houses.",
                 "argument": "The Bill requires a review of airport drop-off charges to be laid before Parliament."}
        client = AsyncMock()
        client.get.return_value = httpx.Response(200, json={"turns": []}, request=httpx.Request("GET", "http://hub/state"))
        with patch.object(worker, "all_sessions", return_value={cfg.id: cfg}), \
                patch.object(worker, "publish", new_callable=AsyncMock) as publish, \
                patch.object(worker, "gov_search", AsyncMock(return_value=[])), \
                patch.object(worker.library, "library_evidence", AsyncMock(return_value=[])), \
                patch.object(worker.library, "divisions", AsyncMock(return_value=[])), \
                patch.object(worker, "parliament_votes", AsyncMock(return_value=None)), \
                patch.object(worker, "run_fast_editor", side_effect=editor), \
                patch.object(worker, "run_primary_editor", side_effect=editor):
            await worker.process(client, None, claim, asyncio.Semaphore(1))
        self.assertTrue(payloads)
        sources = json.loads(payloads[-1])["sources"]
        bill = next(item for item in sources if "#clause-7" in item["url"])
        self.assertIn(quote, bill["text"])                       # whole clause, no "[...]" window
        self.assertEqual(bill["legal"]["legal_kind"], "bill")
        self.assertEqual(bill["legal"]["provision"], "Clause 7")
        self.assertEqual(bill["label"], f"{BILL_TITLE}, Clause 7 (as printed 2026-07-13)")
        events = capture_events(publish)
        final = events[-1]
        self.assertTrue(final["final"])
        self.assertEqual(final["status"], "supported")
        [source] = final["sources"]
        self.assertEqual((source["legal_kind"], source["legal_status"], source["provision"], source["as_of"]),
                         ("bill", "printed", "Clause 7", "2026-07-20"))
        self.assertEqual(source["publisher"], "UK Parliament Bills")
        self.assert_no_bulk_text(events)
        self.assertEqual({r.url.host for r in router.requests}, {"bills-api.parliament.uk"})

    async def test_es_operator_upload_wins_the_corpus_first_path_with_legal_provenance(self):
        cfg = SessionConfig(id="2026-07-20-congreso", title="Pleno", house="Congreso", date="2026-07-20",
                            clip_start_utc="2026-07-20T10:00:00Z", video="x.mp4", parliamentlive_event=None,
                            chair="Presidenta", government_parties=("PSOE",), briefing="Debate de totalidad.",
                            source_language="es", country="es", timezone="Europe/Madrid", uk_commons=False,
                            imported=True)
        cfg.save()
        text = ("PROYECTO DE LEY\n"
                "Artículo 1. Objeto.\nEsta ley regula el acceso a la vivienda asequible.\n"
                "Artículo 2. Reserva de suelo.\nLos planes urbanísticos reservarán el 40 por ciento del suelo "
                "residencial para vivienda protegida.\n"
                "Artículo 3. Entrada en vigor.\nLa presente ley entrará en vigor al día siguiente.\n")
        generic = grounding.add_document(cfg.id, label="Notas", text="La reserva de suelo es del 30 por ciento según "
                                                                       "las notas del grupo.")

        class Upload:
            filename = "bocg.txt"

            def __init__(self, data):
                self.data = data

            async def read(self, size=-1):
                chunk, self.data = (self.data, b"") if size < 0 else (self.data[:size], self.data[size:])
                return chunk

            async def close(self):
                pass

        fields = {"kind": "bill", "title": "Proyecto de Ley por el derecho a la vivienda asequible",
                  "published_on": "2026-07-01", "print_label": "BOCG Serie A 1-1",
                  "canonical_url": "https://www.congreso.es/public_oficiales/L15/CONG/BOCG/A/BOCG-15-A-1-1.PDF"}
        record, new_cfg = await intake.accept(cfg, fields, Upload(text.encode()))
        self.assertEqual(record["bill"]["clauses"], 3)
        self.assertEqual(new_cfg.bills[0]["via"], "upload")
        self.assertEqual(sessions.load_imported()[cfg.id].bills[0]["title"], fields["title"])
        # The print is listed once; its unstructured text never enters general retrieval.
        self.assertEqual({doc["id"] for doc in grounding.list_documents(cfg.id)}, {record["id"], generic["id"]})
        self.assertNotIn(record["url"], [item["url"] for item in grounding.session_evidence(cfg.id, {"quote": "suelo"})])
        quote = "Los planes urbanísticos reservarán el 40 por ciento del suelo residencial para vivienda protegida."
        payloads: list[str] = []

        async def editor(_mistral, payload, *args, **kwargs):
            payloads.append(payload)
            source = next(item for item in json.loads(payload)["sources"] if "#articulo-2" in item["url"])
            return Verdict(status="supported", summary="El texto del proyecto lo establece.",
                           sources=[EditorSource(label=source["label"], url=source["url"], quote=quote)])

        claim = {"type": "claim", "id": "c_es", "session": cfg.id, "checkable": True, "t_audio": 5,
                 "quote": "El artículo 2 del proyecto obliga a reservar el 40 por ciento del suelo para vivienda "
                          "protegida.", "argument": "Reserva de suelo del 40 por ciento."}
        client = AsyncMock()
        client.get.return_value = httpx.Response(200, json={"turns": []}, request=httpx.Request("GET", "http://hub/state"))
        with patch.object(worker, "all_sessions", return_value={cfg.id: new_cfg}), \
                patch.object(worker, "publish", new_callable=AsyncMock) as publish, \
                patch.object(worker, "run_fast_editor", side_effect=editor), \
                patch.object(worker.statute, "legal_evidence", AsyncMock(return_value=[])) as connector:
            await worker.process(client, None, claim, asyncio.Semaphore(1))
        connector.assert_not_awaited()     # resolved corpus-first, before any web or BOE lookup
        sources = json.loads(payloads[0])["sources"]
        self.assertEqual(sources[0]["legal"]["legal_kind"], "bill")
        self.assertEqual(sources[0]["source_type"], "reference")
        self.assertTrue(sources[0]["label"].endswith("; uploaded by operator"))
        events = capture_events(publish)
        [source] = events[-1]["sources"]
        self.assertEqual((source["source_type"], source["legal_kind"], source["provision"], source["as_of"]),
                         ("reference", "bill", "Artículo 2", "2026-07-20"))
        self.assertTrue(source["url"].startswith(fields["canonical_url"] + "#articulo-2"))
        self.assertEqual(source["doc_id"], record["id"])
        self.assert_no_bulk_text(events)

        # Deleting the upload from the Desk stops the evidence in both stores, process caches included.
        handled, after = await intake.delete(new_cfg, record["id"])
        self.assertTrue(handled)
        self.assertEqual(after.bills, ())
        self.assertEqual(index.session_prints(cfg.id), [])
        self.assertEqual([doc["id"] for doc in grounding.list_documents(cfg.id)], [generic["id"]])
        evidence = await worker.reference_evidence(claim, worker.effective_as_of(claim, after), session=after)
        self.assertFalse(any(item.get("legal") for item in evidence))
        self.assertFalse(any(re.search("articulo", item["url"]) for item in evidence))


if __name__ == "__main__":
    unittest.main()
