"""PR 3 review regressions, on the real entrypoints: print selection and explicit publication bindings, atomic and
recoverable uploads, binding origins, config persistence, preload scheduling, write-back and pinpoints."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from despatch.factcheck import grounding, statute, worker
from despatch.factcheck.asof import AsOf
from despatch.factcheck.statute import bill_evidence, index, intake, preload
from despatch.factcheck.statute_fixtures import BILL_TITLE, Router, bill_routes, fixture, reset_state
from despatch.live import sessions
from despatch.live.sessions import SessionConfig

AKN = fixture("akn_bill_4125_hl40_trimmed.xml")
UK_URL = "https://bills.parliament.uk/publications/67252/documents/8626"
META = {"kind": "bill", "jurisdiction": "uk", "bill_id": "4125", "title": BILL_TITLE, "print_label": "HL Bill 40",
        "published_on": "2026-07-14", "canonical_url": UK_URL}
CLAUSE_7 = f"Clause 7 of the {BILL_TITLE} only asks for a review."


class Upload:
    def __init__(self, data: bytes, filename: str = "print.xml"):
        self.data, self.filename = data, filename

    async def read(self, size=-1):
        chunk, self.data = (self.data, b"") if size < 0 else (self.data[:size], self.data[size:])
        return chunk

    async def close(self):
        pass


def sitting(sid: str, date: str = "2026-07-20", house: str = "House of Lords", **extra) -> SessionConfig:
    fields = dict(id=sid, title="Bill debate", house=house, date=date, clip_start_utc=f"{date}T10:00:00Z",
                  video="x.mp4", parliamentlive_event=None, chair="", government_parties=(),
                  briefing=f"Debate on the {BILL_TITLE}.", imported=True)
    fields.update(extra)
    return SessionConfig(**fields)


class _Isolated(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()
        root = Path(tempfile.mkdtemp())
        self.root = root
        for p in (patch.object(grounding, "DOCS_DIR", root / "docs"),
                  patch.object(intake, "UPLOAD_DIR", root / "uploads"),
                  patch.object(sessions, "IMPORTED", root / "sessions")):
            p.start()
            self.addCleanup(p.stop)

    async def upload(self, cfg, **fields):
        body = fields.pop("body", AKN)
        return await intake.accept(cfg, {**META, **fields}, Upload(body))

    def evidence(self, cfg, quote=CLAUSE_7, **claim):
        cfg = sessions.all_sessions()[cfg.id]
        return bill_evidence.bill_items({"id": "c", "session": cfg.id, "quote": quote, **claim}, cfg,
                                        AsOf(cfg.date, False, "date"), jurisdiction="uk")

    def stored(self) -> list[Path]:
        return list((self.root / "uploads").rglob("*.xml"))


# ------------------------------------------------------------------ selection


def manual(print_id: str, day: str, group: str | None = None, *, binding: str | None = None, house="Commons",
           label="Bill 160") -> dict:
    return {"print_id": print_id, "source": "manual", "format": "akn", "group_key": group, "binding": binding,
            "published_on": day, "frbr_date": None, "display_date": None, "house": house, "label": label,
            "scope_session": "s", "first_seen_utc": f"{day}T09:00:00Z", "bill_key": "bill:uk:4125"}


def pub(pid: str, day: str, title: str, house="Commons") -> dict:
    return {"publication_id": pid, "display_date": f"{day}T00:00:00", "title": title, "house": house,
            "links": [f"https://publications.parliament.uk/{pid}.pdf"], "first_seen_utc": f"{day}T08:00:00Z"}


class SelectionTests(unittest.TestCase):
    AS_OF = AsOf("2026-07-20", False, "date")
    GROUP = "Commons|2026-07-21|bill 160|as brought from the lords"

    def test_an_explicitly_bound_operator_print_is_the_commons_replacement_despite_a_d_plus_1_display_date(self):
        snapshot = {"prints": [manual("m1", "2026-07-20", self.GROUP, binding="explicit")],
                    "publications": [pub("67415", "2026-07-21", "Bill 160 as brought from the Lords")]}
        chosen = index.select_print(snapshot, self.AS_OF, session="s")
        self.assertEqual((chosen["reason"], chosen["print"]["print_id"]), ("ok", "m1"))

    def test_a_genuinely_newer_edition_supersedes_the_bound_print(self):
        snapshot = {"prints": [manual("m1", "2026-07-20", self.GROUP, binding="explicit")],
                    "publications": [pub("67415", "2026-07-21", "Bill 160 as brought from the Lords"),
                                     pub("67500", "2026-07-24", "Bill 171 as amended in Public Bill Committee")]}
        chosen = index.select_print(snapshot, AsOf("2026-07-25", False, "date"), session="s")
        self.assertIsNone(chosen["print"])
        self.assertEqual(chosen["reason"], "latest_print_not_indexed")
        self.assertEqual(chosen["needs"][0]["publication_id"], "67500")

    def test_same_day_distinct_prints_fail_closed_unless_one_is_explicitly_bound(self):
        prints = [manual("a", "2026-07-20", label="Bill 160"), manual("b", "2026-07-20", label="Bill 161")]
        chosen = index.select_print({"prints": prints, "publications": []}, self.AS_OF, session="s")
        self.assertEqual((chosen["print"], chosen["reason"]), (None, "ambiguous_print"))
        prints[1] = manual("b", "2026-07-20", "Commons|2026-07-20|bill 161|as introduced", binding="explicit")
        chosen = index.select_print({"prints": prints, "publications": []}, self.AS_OF, session="s")
        self.assertEqual(chosen["print"]["print_id"], "b")

    def test_other_house_same_day_is_never_guessed_without_the_sittings_house(self):
        prints = [manual("c", "2026-07-20", house="Commons"), manual("l", "2026-07-20", house="Lords",
                                                                     label="HL Bill 40")]
        snapshot = {"prints": prints, "publications": []}
        self.assertEqual(index.select_print(snapshot, self.AS_OF, session="s")["reason"], "ambiguous_print")
        self.assertEqual(index.select_print(snapshot, self.AS_OF, session="s", house="Lords")["print"]["print_id"],
                         "l")

    def test_a_print_whose_own_akn_date_is_later_is_skipped_for_the_latest_admissible_one(self):
        later = {**manual("api-new", "", "Lords|2026-07-14|hl bill 40|as amended"), "source": "api",
                 "display_date": "2026-07-14", "frbr_date": "2026-07-25", "published_on": None,
                 "first_seen_utc": "2026-07-14T09:00:00Z", "scope_session": ""}
        older = {**later, "print_id": "api-old", "group_key": "Lords|2026-05-14|hl bill 1|as introduced",
                 "display_date": "2026-05-14", "frbr_date": "2026-05-14", "first_seen_utc": "2026-05-14T09:00:00Z"}
        chosen = index.select_print({"prints": [later, older], "publications": []}, self.AS_OF, session="s")
        self.assertEqual(chosen["print"]["print_id"], "api-old")


# ------------------------------------------------------------------ intake: atomic, recoverable, origin-aware


class IntakeTests(_Isolated):
    async def test_explicit_publication_binding_resolves_the_commons_print_on_the_real_path(self):
        cfg = sitting("commons-2r", "2026-09-09", "House of Commons")
        cfg.save()
        async with Router(bill_routes()).client() as client:
            before = await preload.preload_session(cfg, None, client)
        [needed] = before["needs_upload"]
        self.assertEqual(needed["publication_id"], "67415")
        self.assertEqual(needed["choices"][0]["publication_id"], "67415")
        with self.assertRaises(intake.IntakeError) as refused:
            await self.upload(cfg, publication_id="99999", print_label="Bill 160", published_on="2026-07-20")
        self.assertEqual(refused.exception.status, 400)
        record, new_cfg = await self.upload(cfg, publication_id="67415", print_label="Bill 160",
                                            published_on="2026-07-20", house="Commons")
        self.assertEqual(record["bill"]["binding"], "explicit")
        after = preload.status(new_cfg)
        self.assertEqual(after["needs_upload"], [])
        self.assertEqual([(item["source"], item["print_label"]) for item in after["resolved"]], [("manual", "Bill 160")])
        [item] = [item for item in self.evidence(new_cfg) if item["legal"]["legal_kind"] == "bill"]
        self.assertEqual(item["legal"]["print_label"], "Bill 160")

    async def test_upload_then_delete_keeps_an_explicit_binding_and_preload_keeps_the_upload_origin(self):
        cfg = sitting("lords-x", bills=({"jurisdiction": "uk", "bill_id": "4125", "title": BILL_TITLE,
                                         "via": "desk"},))
        cfg.save()
        record, new_cfg = await self.upload(cfg)
        self.assertEqual([entry["via"] for entry in new_cfg.bills], ["desk,upload"])
        async with Router(bill_routes()).client() as client:
            await preload.preload_session(new_cfg, None, client, recent_s=0)
        [row] = index.session_bills(cfg.id)
        self.assertEqual((row["source"], row["via_upload"]), ("manual", 1), "a preload never erases the upload origin")
        handled, after = await intake.delete(new_cfg, record["id"])
        self.assertTrue(handled)
        self.assertEqual([entry["via"] for entry in after.bills], ["desk"])
        self.assertEqual([entry["via"] for entry in sessions.all_sessions()[cfg.id].bills], ["desk"])
        [row] = index.session_bills(cfg.id)
        self.assertEqual(row["via_upload"], 0)
        self.assertNotIn("via", row.get("detail") or {})
        self.assertEqual(self.stored(), [])

    async def test_a_failed_replacement_keeps_the_old_print_its_record_its_file_and_its_binding(self):
        cfg = sitting("lords-r")
        cfg.save()
        old, _ = await self.upload(cfg)
        changed = AKN.replace(b"within six months", b"within three months")
        with patch.object(grounding, "add_document", side_effect=ValueError("disk full")):
            with self.assertRaises(intake.IntakeError) as failed:
                await self.upload(cfg, body=changed)
        self.assertEqual(failed.exception.status, 400)
        self.assertEqual([row["print_id"] for row in index.session_prints(cfg.id)], [old["bill"]["print_id"]])
        self.assertEqual([doc["id"] for doc in grounding.list_documents(cfg.id)], [old["id"]])
        self.assertEqual(len(self.stored()), 1)
        self.assertEqual([entry["via"] for entry in sessions.all_sessions()[cfg.id].bills], ["upload"])
        self.assertIn("six months", self.evidence(cfg)[0]["text"])
        # a cancelled replacement is recoverable in the same way
        with patch.object(grounding, "add_document", side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await self.upload(cfg, body=changed)
        self.assertEqual([row["print_id"] for row in index.session_prints(cfg.id)], [old["bill"]["print_id"]])
        self.assertIn("six months", self.evidence(cfg)[0]["text"])
        # and the successful replacement swaps record, print and file together
        new, _ = await self.upload(cfg, body=changed)
        self.assertEqual([doc["id"] for doc in grounding.list_documents(cfg.id)], [new["id"]])
        self.assertEqual(len(index.session_prints(cfg.id)), 1)
        self.assertEqual(len(self.stored()), 1)
        self.assertIn("three months", self.evidence(cfg)[0]["text"])

    async def test_a_failed_first_upload_leaves_no_binding_behind(self):
        cfg = sitting("lords-f")
        cfg.save()
        with patch.object(grounding, "add_document", side_effect=ValueError("disk full")), \
                self.assertRaises(intake.IntakeError):
            await self.upload(cfg)
        self.assertEqual(index.session_prints(cfg.id), [])
        self.assertEqual(index.session_bills(cfg.id), [])
        self.assertEqual(sessions.all_sessions()[cfg.id].bills, ())
        self.assertEqual(self.stored(), [])

    async def test_the_cap_refuses_a_bill_print_with_the_generic_message_and_writes_nothing(self):
        cfg = sitting("lords-cap")
        cfg.save()
        with patch.object(grounding, "MAX_DOCS_PER_SESSION", 1):
            grounding.add_document(cfg.id, label="Notes", text="Some notes on airport charges.")
            with self.assertRaises(ValueError) as generic:
                grounding.add_document(cfg.id, label="More", text="More notes on airport charges.")
            with self.assertRaises(intake.IntakeError) as bill:
                await self.upload(cfg)
        self.assertEqual((bill.exception.status, bill.exception.message), (400, str(generic.exception)))
        self.assertEqual(index.session_prints(cfg.id), [])
        self.assertEqual(sessions.all_sessions()[cfg.id].bills, ())

    async def test_concurrent_generic_and_bill_uploads_keep_every_record(self):
        cfg = sitting("lords-c")
        cfg.save()

        def generic(n):
            return grounding.add_document(cfg.id, label=f"Notes {n}", text=f"Notes number {n} on airport charges.")

        results = await asyncio.gather(self.upload(cfg), self.upload(cfg, print_label="HL Bill 41",
                                                                     published_on="2026-07-15"),
                                       *(asyncio.to_thread(generic, n) for n in range(6)))
        ids = {record["id"] for record in results[2:]} | {results[0][0]["id"], results[1][0]["id"]}
        self.assertEqual({doc["id"] for doc in grounding.list_documents(cfg.id)}, ids)
        self.assertEqual(len(index.session_prints(cfg.id)), 2)

    async def test_status_reports_the_print_the_claim_path_selects(self):
        cfg = sitting("lords-s")
        cfg.save()
        await self.upload(cfg)
        _, new_cfg = await self.upload(cfg, print_label="HL Bill 41", published_on="2026-07-15")
        [item] = preload.status(new_cfg)["resolved"]
        self.assertEqual((item["print_label"], item["print_date"]), ("HL Bill 41", "2026-07-15"))
        self.assertEqual(self.evidence(new_cfg)[0]["legal"]["print_label"], "HL Bill 41")
        # a same-day second label is a choice the operator must make: nothing is guessed
        await self.upload(cfg, print_label="HL Bill 42", published_on="2026-07-15")
        status = preload.status(new_cfg)
        self.assertEqual(status["resolved"], [])
        self.assertEqual(status["needs_upload"][0]["reason"], "ambiguous_print")
        self.assertEqual(self.evidence(new_cfg), [])


    async def test_an_es_manual_bill_is_never_resolved_by_another_bills_print(self):
        es = sitting("es-m", country="es", house="Congreso", source_language="es", timezone="Europe/Madrid",
                     uk_commons=False, briefing="Pleno.",
                     bills=({"jurisdiction": "es", "title": "Proyecto de Ley de Costas", "via": "desk"},))
        es.save()
        text = "Artículo 1. Objeto.\nEsta ley regula la vivienda.\n".encode()
        await intake.accept(es, {"kind": "bill", "jurisdiction": "es", "title": "Proyecto de Ley de Vivienda",
                                 "published_on": "2026-07-01", "print_label": "BOCG A-1-1",
                                 "canonical_url": "https://www.congreso.es/bocg/a-1-1.pdf"},
                            Upload(text, "bocg.txt"))
        cfg = sessions.all_sessions()[es.id]
        with patch.object(preload, "operator_file_entries", return_value=[]):
            status = await preload.preload_session(cfg, None, object(), recent_s=0)   # ES never calls out
        resolved = {item["title"] for item in status["resolved"]}
        self.assertIn("Proyecto de Ley de Vivienda", resolved)
        self.assertNotIn("Proyecto de Ley de Costas", resolved)
        [costas] = [row for row in index.session_bills(es.id) if "costas" in row["bill_key"]]
        self.assertEqual(costas["status"], "needs_upload")


class ConfigTests(_Isolated):
    def test_built_in_bindings_persist_as_an_override_across_restarts(self):
        sid = next(iter(sessions.BUILT_IN))
        entry = {"jurisdiction": "uk", "bill_id": "4125", "title": BILL_TITLE, "via": "desk"}
        saved = sessions.update_config(sid, lambda cfg: dataclasses.replace(cfg, bills=(entry,)))
        self.assertEqual(saved.bills[0]["bill_id"], "4125")
        self.assertTrue((self.root / "sessions/overrides" / f"{sid}.json").is_file())
        self.assertEqual(sessions.all_sessions()[sid].bills[0]["bill_id"], "4125")
        self.assertNotIn(sid, sessions.load_imported(), "the built-in definition stays in code")
        self.assertEqual(sessions.BUILT_IN[sid].bills, ())

    def test_concurrent_config_updates_never_lose_a_binding(self):
        cfg = sitting("lords-race")
        cfg.save()

        def add(n):
            entry = {"jurisdiction": "uk", "bill_id": str(4000 + n), "title": f"Bill {n}", "via": "desk"}
            sessions.update_config(cfg.id, lambda current: dataclasses.replace(current, bills=(*current.bills, entry)))

        threads = [threading.Thread(target=add, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(sessions.all_sessions()[cfg.id].bills), 8)


# ------------------------------------------------------------------ preload scheduling and the operator file


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()

    async def test_ensure_schedules_a_title_only_warm_up_once_and_never_awaits_it(self):
        cfg = sitting("lords-ensure", bills=({"jurisdiction": "uk", "title": BILL_TITLE, "via": "desk"},))
        gate = asyncio.Event()

        async def slow(*args, **kwargs):
            await gate.wait()
            return preload.idle_status()

        with patch.object(preload, "ENABLED", True), patch.object(preload, "preload_session", side_effect=slow) as run:
            task = preload.ensure(cfg, object())
            self.assertIsNotNone(task)
            self.assertIsNone(preload.ensure(cfg, object()), "one warm-up per sitting at a time")
            await asyncio.sleep(0)
            self.assertTrue(run.call_args.kwargs["allow_search"])
            self.assertFalse(run.call_args.kwargs["allow_feed"])
            gate.set()
            await task
            self.assertIsNone(preload.ensure(cfg, object()), "throttled after a run")

    async def test_follow_business_only_reads_todays_agenda_for_a_live_sitting(self):
        line = f"{BILL_TITLE}: Third Reading"
        with patch.object(preload, "ENABLED", True), \
                patch.object(preload, "preload_session", AsyncMock(return_value={})) as run:
            self.assertIsNone(await preload.follow_business(sitting("replay"), None, object(), line))
            past = sitting("old-live", "2026-07-20", live=True)
            self.assertIsNone(await preload.follow_business(past, None, object(), line))
            run.assert_not_awaited()
            today = time.strftime("%Y-%m-%d")
            live = sitting("today", today, live=True, timezone="UTC")
            with patch.object(preload, "live_today", return_value=True):
                await preload.follow_business(live, None, object(), line)
            run.assert_awaited_once()
            self.assertEqual(run.call_args.kwargs["business"], line)

    def test_operator_file_is_reread_only_when_it_changes(self):
        folder = Path(tempfile.mkdtemp())
        path = folder / "es_bills.json"
        path.write_text('{"bills": []}')
        with patch.object(intake, "load_operator_file", wraps=intake.load_operator_file) as load:
            preload.operator_file_entries(path)
            preload.operator_file_entries(path)
            self.assertEqual(load.call_count, 1)
            stamp = path.stat().st_mtime_ns + 5_000_000_000
            os.utime(path, ns=(stamp, stamp))
            preload.operator_file_entries(path)
            self.assertEqual(load.call_count, 2)

    def test_operator_entries_listing_sessions_apply_to_those_sittings_only(self):
        entry = {"title": "Proyecto de Ley de Vivienda", "sessions": ["es-a"], "articles": [], "published_on": "2026-07-01",
                 "canonical_url": "https://www.congreso.es/bocg/a-1-1.pdf", "print_label": "BOCG A-1-1"}
        es_a = sitting("es-a", country="es", house="Congreso", briefing="Proyecto de Ley de Vivienda")
        es_b = sitting("es-b", country="es", house="Congreso", briefing="Proyecto de Ley de Vivienda")
        self.assertEqual(preload.operator_entries(es_a, [entry]), [entry])
        self.assertEqual(preload.operator_entries(es_b, [entry]), [])
        key = index.bill_key("es", None, entry["title"])
        stored = {**entry, "print": SimpleNamespace(provisions=[])}
        self.assertNotEqual(intake.operator_print_id(key, stored, session="es-a"),
                            intake.operator_print_id(key, stored, session="es-b"))


class WriteBackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()

    async def test_cold_write_back_is_fire_and_forget_bounded_and_keeps_bill_caches(self):
        release = threading.Event()
        calls: list[str] = []

        def slow_put(key, *args, **kwargs):
            calls.append(key)
            release.wait(5)

        before = index.generation()
        with patch.object(index, "put_statute", side_effect=slow_put):
            started = time.monotonic()
            for n in range(statute.MAX_PENDING_WRITES + 4):
                statute._cold_put(f"k{n}", "ukpga/2020/1", "2026-07-20", {"text": "x"}, "uk")
            self.assertLess(time.monotonic() - started, 0.5, "never awaited by the claim")
            self.assertEqual(len(statute._writes), statute.MAX_PENDING_WRITES)
            release.set()
            await asyncio.gather(*list(statute._writes))
        self.assertEqual(len(calls), statute.MAX_PENDING_WRITES)
        index.put_statute("real", "ukpga/2020/1", "2026-07-20", {"text": "x"}, jurisdiction="uk")
        self.assertEqual(index.generation(), before, "statute rows never invalidate the Bill LRU")

    async def test_a_failing_write_back_never_raises_into_the_claim(self):
        with patch.object(index, "put_statute", side_effect=RuntimeError("locked")):
            statute._cold_put("k", "ukpga/2020/1", "2026-07-20", {"text": "x"}, "uk")
            await asyncio.gather(*list(statute._writes))


# ------------------------------------------------------------------ pinpoints, headings and editor order


class EvidenceTests(_Isolated):
    async def asyncSetUp(self):
        self.cfg = sitting("lords-e")
        self.cfg.save()
        await self.upload(self.cfg)

    def test_an_unverified_nested_pinpoint_is_reduced_to_its_true_parent(self):
        [item] = self.evidence(self.cfg, f"Clause 7(2)(b) of the {BILL_TITLE} says so.")
        self.assertIn("Clause 7(2)", item["label"])
        self.assertNotIn("(b)", item["label"])
        self.assertEqual((item["legal"]["provision"], item["legal"]["pinpoint"]), ("Clause 7(2)", "2"))
        self.assertEqual(item["legal"]["pinpoint_unverified"], "Clause 7(2)(b)")
        [item] = self.evidence(self.cfg, f"Clause 7(9) of the {BILL_TITLE} says so.")
        self.assertEqual((item["legal"]["provision"], item["legal"]["pinpoint"]), ("Clause 7", None))
        [item] = self.evidence(self.cfg, f"Clause 7(1) of the {BILL_TITLE} says so.")
        self.assertEqual(item["legal"]["provision"], "Clause 7(1)")
        self.assertNotIn("pinpoint_unverified", item["legal"])

    def test_a_named_but_missing_clause_never_falls_back_to_a_heading_match(self):
        quote = f"Clause 99 of the {BILL_TITLE} reviews airport drop-off charges within six months."
        self.assertEqual(self.evidence(self.cfg, quote), [])
        quote = f"The {BILL_TITLE} reviews airport drop-off charges within six months."
        self.assertEqual([item["legal"]["provision"] for item in self.evidence(self.cfg, quote)][:1], ["Clause 7"])

    def test_heading_matches_use_the_speakers_words_never_the_argument_or_topic(self):
        quote = f"The {BILL_TITLE} is a good Bill."
        self.assertEqual(self.evidence(self.cfg, quote, argument="Review of airport drop-off charges within six months",
                                       topic="airport drop-off charges review"), [])

    def test_uploaded_clauses_lead_the_editor_with_their_own_slots(self):
        docs = [{"url": "r", "source_type": "reference"}] + [{"url": f"w{n}", "source_type": "web"} for n in range(8)]
        legal = [{"url": "act", "legal": {}}, {"url": "bill", "legal": {}, "priority": -1}]
        order = [item["url"] for item in worker.editor_order(docs, legal, limit=6)]
        self.assertEqual(order, ["r", "bill", "w0", "w1", "w2", "w3", "w4", "act"])
        self.assertEqual(len([url for url in order if url.startswith(("r", "w"))]), 6, "documents keep their slots")


if __name__ == "__main__":
    unittest.main()
