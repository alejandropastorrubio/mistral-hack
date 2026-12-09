"""The session-scoped SQLite statute index (PR 3): WAL, raw observations, read-time gates, leases and caches."""

from __future__ import annotations

import asyncio
import dataclasses
import statistics
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from despatch.factcheck.asof import AsOf
from despatch.factcheck.statute import bill_evidence, index, preload
from despatch.factcheck.statute_fixtures import BILL_TITLE, Router, bill_routes, reset_state
from despatch.live import sessions
from despatch.live.sessions import SessionConfig

REPLAY = AsOf("2026-07-20", False, "date")


def provisions(count: int, prefix: str = "") -> list[dict]:
    return [{"ref": f"clause/{n}", "heading": f"Heading {n} about airport charges", "text": f"{prefix}Clause {n} text.",
             "url": f"https://bills-api.parliament.uk/api/v1/Publications/1/Documents/2/Download#clause-{n}",
             "publisher": "UK Parliament Bills", "flags": {}, "sha256": str(n), "ord": n}
            for n in range(1, count + 1)]


def api_print(print_id: str = "api:4125:1:2", display: str = "2026-07-13",
              group: str = "Lords|2026-07-13|hl bill 40|as amended on report",
              frbr: str | None = "2026-07-13", fmt: str = "akn") -> dict:
    return {"print_id": print_id, "bill_key": "bill:uk:4125", "jurisdiction": "uk", "house": "Lords",
            "label": "HL Bill 40", "scope_session": "", "source": "api", "format": fmt, "publication_id": "1",
            "document_id": "2", "group_key": group, "display_date": display, "frbr_date": frbr,
            "url": "https://bills-api.parliament.uk/api/v1/Publications/1/Documents/2/Download", "title": BILL_TITLE}


def bind(session: str) -> None:
    index.upsert_session_bill(session, "bill:uk:4125", title=BILL_TITLE, source="auto", status="resolved",
                              jurisdiction="uk", detail={"bill_id": "4125"})


class IndexTests(unittest.TestCase):
    def setUp(self):
        reset_state()

    def test_round_trip_and_wal(self):
        index.store_print(api_print(), provisions(3))
        bind("s1")
        found = index.lookup("s1", "bill:uk:4125", ["clause/2"], REPLAY)
        self.assertEqual(found["print"]["print_id"], "api:4125:1:2")
        self.assertEqual([row["ref"] for row in found["provisions"]], ["clause/2"])
        conn = index.connect()
        try:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], index.BUSY_TIMEOUT_MS)
        finally:
            conn.close()

    def test_empty_string_keys_deduplicate(self):
        for _ in range(3):
            index.put_statute("uk|section/86|0|0|online safety act 2023", "ukpga/2023/50", "2024-06-01",
                              {"text": "x", "url": "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-06-01"},
                              jurisdiction="uk")
            index.store_amendments([{"bill_id": "4125", "amendment_id": "1", "observed_as_of": "2026-07-20",
                                     "paper_date": None, "decision": None}])
        counts = index.read(lambda conn: (conn.execute("SELECT COUNT(*) FROM provision").fetchone()[0],
                                          conn.execute("SELECT COUNT(*) FROM amendment").fetchone()[0]))
        self.assertEqual(counts, (1, 1))
        hit, item = index.get_statute("uk|section/86|0|0|online safety act 2023", "ukpga/2023/50", "2024-06-01")
        self.assertTrue(hit)
        self.assertEqual(item["text"], "x")
        self.assertEqual(index.get_statute("uk|section/86|0|0|online safety act 2023", "ukpga/2023/50", "2024-06-02"),
                         (False, None), "never another date")

    def test_lookup_timings_on_2000_provisions(self):
        index.store_print(api_print(), provisions(2000))
        bind("s1")
        cold, warm = [], []
        for n in range(1, 41):
            index.lru.clear()
            started = time.perf_counter()
            index.lookup("s1", "bill:uk:4125", [f"clause/{n * 40}"], REPLAY)
            cold.append(time.perf_counter() - started)
            started = time.perf_counter()
            index.lookup("s1", "bill:uk:4125", [f"clause/{n * 40}"], REPLAY)
            warm.append(time.perf_counter() - started)
        p95 = lambda values: statistics.quantiles(values, n=20)[18]  # noqa: E731
        self.assertLess(p95(cold), 0.100, f"SQLite p95 {p95(cold) * 1000:.1f} ms")
        self.assertLess(p95(warm), 0.005, f"LRU p95 {p95(warm) * 1000:.2f} ms")

    def test_rebuilt_after_the_file_is_deleted(self):
        index.store_print(api_print(), provisions(2))
        index.path().unlink()
        for suffix in ("-wal", "-shm"):
            Path(str(index.path()) + suffix).unlink(missing_ok=True)
        self.assertEqual(index.session_bills("s1"), [], "reads never create the file")
        self.assertFalse(index.exists())
        index.store_print(api_print(), provisions(2))
        bind("s1")
        self.assertEqual(len(index.lookup("s1", "bill:uk:4125", ["clause/1"], REPLAY)["provisions"]), 1)

    def test_second_connection_reads_while_warm_up_writes(self):
        index.store_print(api_print(), provisions(5))
        bind("s1")
        errors, reads = [], []

        def worker():
            try:
                for _ in range(30):
                    index.lru.clear()
                    reads.append(len(index.lookup("s1", "bill:uk:4125", ["clause/1"], REPLAY)["provisions"]))
            except Exception as error:  # pragma: no cover - surfaced below
                errors.append(error)

        thread = threading.Thread(target=worker)
        thread.start()
        for n in range(30):
            index.store_print(api_print(print_id=f"api:4125:9:{n}", group="Lords:2026-07-01", display="2026-07-01"),
                              provisions(50))
        thread.join()
        self.assertEqual(errors, [])
        self.assertTrue(reads and all(value == 1 for value in reads))

    def test_cache_invalidated_by_a_write_from_another_connection(self):
        index.store_print(api_print(), provisions(2, "old "))
        bind("s1")
        self.assertIn("old", index.lookup("s1", "bill:uk:4125", ["clause/1"], REPLAY)["provisions"][0]["text"])
        with index.write() as conn:   # another process: no in-process cache clear
            conn.execute("UPDATE provision SET text='new text' WHERE ref='clause/1'")
        self.assertEqual(index.lookup("s1", "bill:uk:4125", ["clause/1"], REPLAY)["provisions"][0]["text"], "new text")

    def test_latest_print_without_the_clause_never_falls_back_to_an_older_one(self):
        index.store_print(api_print("api:old", "2026-05-14", "Lords|2026-05-14|hl bill 1|as introduced", "2026-05-14"),
                          provisions(8))
        index.store_print(api_print("api:new", "2026-07-13", "Lords|2026-07-13|hl bill 40|as amended on report",
                                    "2026-07-13"), provisions(6))
        bind("s1")
        found = index.lookup("s1", "bill:uk:4125", ["clause/7"], REPLAY)
        self.assertEqual(found["print"]["print_id"], "api:new")
        self.assertEqual(found["provisions"], [])
        cfg = SessionConfig(id="s1", title="x", house="House of Lords", date="2026-07-20",
                            clip_start_utc="2026-07-20T10:00:00Z", video="x", parliamentlive_event=None, chair="",
                            government_parties=(), briefing="")
        claim = {"id": "c", "session": "s1", "quote": "Clause 7 of this Bill sets a review."}
        self.assertEqual(bill_evidence.bill_items(claim, cfg, REPLAY, jurisdiction="uk"), [])

    def test_observed_but_unindexed_latest_print_blocks_older_evidence(self):
        index.store_print(api_print("api:old", "2026-05-14", "Lords|2026-05-14|hl bill 1|as introduced", "2026-05-14"),
                          provisions(8))
        index.record_publications("bill:uk:4125", [{"id": 99, "house": "Commons", "type_id": 5, "title": "Bill 132",
                                                    "display_date": "2026-07-14T00:00:00", "links": ["https://x"],
                                                    "files": []}])
        bind("s1")
        found = index.lookup("s1", "bill:uk:4125", ["clause/1"], REPLAY)
        self.assertEqual((found["print"], found["reason"]), (None, "latest_print_not_indexed"))

    def test_manual_prints_are_scoped_to_their_session(self):
        manual = {**api_print("manual:s1:bill:uk:4125:abc", fmt="pdf"), "source": "manual", "scope_session": "s1",
                  "published_on": "2026-07-14", "display_date": None, "group_key": ""}
        index.store_print(manual, provisions(2))
        bind("s1")
        bind("s2")
        self.assertIsNotNone(index.lookup("s1", "bill:uk:4125", ["clause/1"], REPLAY)["print"])
        self.assertIsNone(index.lookup("s2", "bill:uk:4125", ["clause/1"], REPLAY)["print"])
        self.assertFalse(index.delete_print(manual["print_id"], session="s2"), "another session cannot delete it")
        self.assertTrue(index.delete_print(manual["print_id"], session="s1"))
        self.assertIsNone(index.lookup("s1", "bill:uk:4125", ["clause/1"], REPLAY)["print"])

    def test_lru_is_bounded_to_8_mb(self):
        self.assertLessEqual(index.lru.max_bytes, 8 * 1024 * 1024)

    def test_reworded_amendment_has_its_own_first_sighting(self):
        common = {"bill_id": "4125", "amendment_id": "18", "target_ref": "clause/1"}
        for day, text in [("2026-07-10", "Old wording"), ("2026-07-15", "Revised wording")]:
            index.store_amendments([{**common, "observed_as_of": day, "text": text,
                                     "first_seen_utc": day + "T10:00:00+00:00"}])
        rows = index.read(lambda conn: [dict(row) for row in conn.execute("SELECT * FROM amendment")])
        cutoff = AsOf("2026-07-12", True, "date")
        latest = index.merge_observations(rows, cutoff.date)
        self.assertEqual(latest["text"], "Revised wording")
        self.assertFalse(index.amendment_admitted(latest, cutoff, bound="2026-07-12T22:59:59+00:00"))


class LeaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()

    def test_lease_is_taken_once_across_owners(self):
        self.assertTrue(index.acquire_lease("s1", "process-a"))
        self.assertFalse(index.acquire_lease("s1", "process-b"))
        index.release_lease("s1", "process-a", "done")
        self.assertFalse(index.acquire_lease("s1", "process-b", recent_s=900), "a fresh result is not redone")
        self.assertTrue(index.acquire_lease("s1", "process-b"))

    def test_expired_lease_is_taken_over(self):
        self.assertTrue(index.acquire_lease("s1", "crashed", ttl_s=-1))
        self.assertTrue(index.acquire_lease("s1", "restarted"))

    async def test_ensure_takes_the_lease_once(self):
        cfg = SessionConfig(id="ens", title="x", house="House of Lords", date="2026-07-20",
                            clip_start_utc="2026-07-20T10:00:00Z", video="x", parliamentlive_event=None, chair="",
                            government_parties=(), briefing="", bills=({"bill_id": "4125", "title": BILL_TITLE},))
        router = Router(bill_routes())
        with patch.object(preload, "ENABLED", True):
            async with router.client() as client:
                first = preload.ensure(cfg, client)
                second = preload.ensure(cfg, client)
                self.assertIsNotNone(first)
                self.assertIsNone(second)
                await first
                self.assertIsNone(preload.ensure(cfg, client), "bound now: nothing to do")
        self.assertEqual(sum(1 for r in router.requests if r.url.path.endswith("/Publications")), 1)

    async def test_auto_binding_never_touches_the_session_config_on_disk(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sessions, "IMPORTED", Path(folder)):
            cfg = SessionConfig(id="auto", title="x", house="House of Lords", date="2026-07-20",
                                clip_start_utc="2026-07-20T10:00:00Z", video="x", parliamentlive_event=None, chair="",
                                government_parties=(), briefing=f"Third reading of the {BILL_TITLE}.", imported=True)
            cfg.save()
            before = (Path(folder) / "auto.json").read_bytes()
            router = Router(bill_routes())
            async with router.client() as client:
                status = await preload.preload_session(cfg, None, client)
            self.assertEqual(len(status["resolved"]), 1)
            self.assertEqual(index.session_bills("auto")[0]["source"], "auto")
            self.assertEqual((Path(folder) / "auto.json").read_bytes(), before)
            self.assertEqual(sessions.load_imported()["auto"].bills, ())

    async def test_restart_rebuilds_from_scratch(self):
        cfg = SessionConfig(id="restart", title="x", house="House of Lords", date="2026-07-20",
                            clip_start_utc="2026-07-20T10:00:00Z", video="x", parliamentlive_event=None, chair="",
                            government_parties=(), briefing=f"Third reading of the {BILL_TITLE}.")
        router = Router(bill_routes())
        async with router.client() as client:
            await preload.preload_session(cfg, None, client)
            index.path().unlink()            # ephemeral disk: the index is gone after a restart
            index.lru.clear()
            status = await preload.preload_session(cfg, None, client)
        self.assertEqual(len(status["resolved"]), 1)
        self.assertGreater(status["provisions"], 0)


class ConfigCoercionTests(unittest.TestCase):
    def test_bad_bill_values_never_drop_a_session(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sessions, "IMPORTED", Path(folder)):
            cfg = SessionConfig(id="es-x", title="x", house="Congreso", date="2026-07-20",
                                clip_start_utc="2026-07-20T10:00:00Z", video="x", parliamentlive_event=None, chair="",
                                government_parties=(), briefing="", country="es", imported=True)
            cfg.save()
            raw = (Path(folder) / "es-x.json").read_text()
            for bad in ('"not a list"', '[1, "x", {"title": ""}, {"title": {"nested": 1}}]', "null"):
                (Path(folder) / "es-x.json").write_text(raw.replace('"bills": []', f'"bills": {bad}'))
                loaded = sessions.load_imported()["es-x"]
                self.assertEqual(loaded.country, "es")
                self.assertEqual(loaded.bills, ())
            good = dataclasses.replace(cfg, bills=[{"title": "Proyecto de Ley de Vivienda", "jurisdiction": "ES"}])
            self.assertEqual(good.bills[0]["jurisdiction"], "es")
            self.assertEqual(good.public()["bills"], [{"jurisdiction": "es", "bill_id": None,
                                                       "title": "Proyecto de Ley de Vivienda"}])



class ColdWriteBackTests(unittest.TestCase):
    """Acts, SIs and BOE blocks resolved once are written back exactly keyed and shared with other processes."""

    def setUp(self):
        reset_state()

    def evidence(self, router, claim, as_of="2024-06-01"):
        from despatch.factcheck import statute

        async def scenario():
            async with router.client() as client:
                found = await statute.legal_evidence(client, claim, None, as_of)
            # The write-back is fire and forget: let it land before the loop closes, as a long-lived server would.
            await asyncio.gather(*statute._writes, return_exceptions=True)
            return found
        with patch.object(__import__("despatch.factcheck.statute", fromlist=["_seed"]), "_seed",
                          {"online safety act 2023": ("ukpga", 2023, 50)}):
            return asyncio.run(scenario())

    def test_a_second_process_reads_the_provision_and_the_absence_without_fetching(self):
        from despatch.factcheck import statute
        from despatch.factcheck.statute_fixtures import HTML, XML, fixture

        s86 = "/ukpga/2023/50/section/86/2024-06-01/data.xml"
        old = "/ukpga/2023/50/section/86/2023-01-01/data.xml"
        router = Router({s86: (200, XML, fixture("uk_osa_s86_2024-06-01.xml")),
                         old: (404, HTML, fixture("uk_not_found_404.html"))})
        claim = {"quote": "Section 86 of the Online Safety Act 2023 sets the threshold."}
        first = self.evidence(router, claim)
        absent = self.evidence(router, claim, as_of="2023-01-01")
        fetched = len(router.requests)
        self.assertEqual(len(first), 1)
        self.assertEqual(absent, [])
        statute.hot.clear()                      # another process: nothing in memory
        empty = Router()
        self.assertEqual(self.evidence(empty, claim), first)
        self.assertEqual(self.evidence(empty, claim, as_of="2023-01-01"), [])
        self.assertEqual(empty.requests, [])
        self.assertEqual(len(router.requests), fetched)
        statute.hot.clear()
        self.assertEqual(self.evidence(empty, claim, as_of="2024-06-02"), [], "never another date's text")
        self.assertTrue(empty.requests, "a different date is a cold miss")


class ParseSlotTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_parse_at_a_time_and_cancellation_waits_for_the_thread(self):
        from despatch.factcheck.statute.slots import run_parse

        running, peak, lock = [0], [0], threading.Lock()
        finished = threading.Event()

        def work(delay, event):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            try:
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline and not event.is_set():
                    time.sleep(0.005)
                return "cancelled" if event.is_set() else "done"
            finally:
                with lock:
                    running[0] -= 1
                if delay > 1:
                    finished.set()

        self.assertEqual(await asyncio.gather(run_parse(work, 0.05), run_parse(work, 0.05)), ["done", "done"])
        self.assertEqual(peak[0], 1)
        slow = asyncio.create_task(run_parse(work, 30))
        await asyncio.sleep(0.05)
        slow.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await slow
        self.assertTrue(finished.is_set(), "the thread stopped before the slot was released")
        started = time.monotonic()
        self.assertEqual(await run_parse(work, 0.01), "done")
        self.assertLess(time.monotonic() - started, 1)


class OperatorFileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_state()

    async def test_validated_entries_are_indexed_and_gated_by_their_publication_date(self):
        import json as _json

        from despatch.factcheck.statute import intake

        cfg = SessionConfig(id="es-op", title="Pleno", house="Congreso", date="2026-07-20",
                            clip_start_utc="2026-07-20T10:00:00Z", video="x", parliamentlive_event=None, chair="",
                            government_parties=(), briefing="", country="es", source_language="es")
        good = {"title": "Proyecto de Ley de Vivienda", "published_on": "2026-07-01", "sessions": [cfg.id],
                "canonical_url": "https://www.congreso.es/bocg/a-1-1.pdf",
                "articles": [{"number": "2", "heading": "Reserva", "text": "Se reserva el 40 por ciento del suelo."}]}
        entries = [good,
                   {**good, "title": "Futuro", "published_on": "2099-01-01"},
                   {**good, "title": "Fuera", "canonical_url": "https://example.com/x.pdf"},
                   {**good, "title": "Vacío", "articles": []},
                   "not an entry"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "es_bills.json"
            path.write_text(_json.dumps({"bills": entries}), encoding="utf-8")
            loaded = intake.load_operator_file(path)
            self.assertEqual([entry["title"] for entry in loaded], ["Proyecto de Ley de Vivienda"])
            router = Router()
            with patch.object(intake, "ES_OPERATOR_FILE", path):
                async with router.client() as client:
                    status = await preload.preload_session(cfg, None, client)
            self.assertEqual(router.requests, [], "Spanish Bills are never scraped")
        self.assertEqual(status["resolved"][0]["title"], "Proyecto de Ley de Vivienda")
        claim = {"id": "c", "session": cfg.id, "quote": "El artículo 2 del proyecto reserva el 40 por ciento del suelo."}
        [item] = bill_evidence.bill_items(claim, cfg, AsOf("2026-07-20", False, "date"), jurisdiction="es",
                                          only="reference")
        self.assertEqual(item["source_type"], "reference")
        self.assertEqual(item["legal"]["provenance"], "operator_file")
        self.assertIn("operator-synced", item["label"])
        before = dataclasses.replace(cfg, date="2026-06-30")
        self.assertEqual(bill_evidence.bill_items(claim, before, AsOf("2026-06-30", False, "date"), jurisdiction="es"),
                         [], "published after the sitting")


class CitationBindingTests(unittest.TestCase):
    def refs(self, quote, bills, jurisdiction="uk"):
        from despatch.factcheck.statute.cite import refs_for_claim

        return [(ref.instrument, ref.title, ref.number, ref.path, ref.origin)
                for ref in refs_for_claim({"quote": quote}, None, bills, jurisdiction=jurisdiction, limit=None)]

    def test_an_active_bill_title_binds_its_clauses_with_or_without_the_hl_marker(self):
        bill = [{"jurisdiction": "uk", "bill_id": "4125", "title": BILL_TITLE}]
        spoken = "Clause 7 of the Civil Aviation (Consumer Protection and Regulatory Reform) Bill only asks for a review."
        self.assertEqual(self.refs(spoken, bill), [("bill", BILL_TITLE, "4125", ("clause", "7"), "quote")])

    def test_spanish_articles_bind_to_the_named_or_the_only_active_bill(self):
        one = [{"jurisdiction": "es", "title": "Proyecto de Ley de Vivienda"}]
        two = one + [{"jurisdiction": "es", "title": "Proyecto de Ley de Movilidad Sostenible"}]
        named = "El artículo 2 del Proyecto de Ley de Vivienda reserva suelo."
        self.assertEqual(self.refs(named, two, "es"),
                         [("bill", "Proyecto de Ley de Vivienda", None, ("article", "2"), "quote")])
        said = "El artículo 2 del proyecto reserva el 40 por ciento del suelo."
        self.assertEqual(self.refs(said, one, "es"),
                         [("bill", "Proyecto de Ley de Vivienda", None, ("article", "2"), "sitting_bill")])
        self.assertEqual(self.refs("El proyecto, en su artículo 2, reserva suelo.", one, "es")[0][3], ("article", "2"))
        self.assertEqual(self.refs(said, two, "es"), [], "never guessed between two Bills")
        bare = "El artículo 135 obliga a la estabilidad presupuestaria."
        self.assertEqual(self.refs(bare, one, "es"), [], "a bare Spanish article is not the sitting's Bill")
        self.assertEqual(self.refs("La cláusula 7 del proyecto", one, "es"), [])
        uk_bare = [{"jurisdiction": "uk", "bill_id": "4125", "title": BILL_TITLE}]
        self.assertEqual(self.refs("Clause 7 only asks for a review.", uk_bare)[0][4], "sitting_bill",
                         "a bare UK clause can only be a Bill's")
        explicit = "El artículo 18 de la Ley 12/2023 permite declarar zonas tensionadas."
        self.assertEqual(self.refs(explicit, one, "es")[0][:2], ("ley", "Ley 12/2023"))


class SharedCapTests(unittest.TestCase):
    def test_operator_bill_clauses_and_connector_items_share_three_slots(self):
        from despatch.factcheck import statute

        def item(n, kind, size=3000):
            return {"url": f"https://example.gov.uk/{kind}/{n}", "label": f"{kind} {n}", "text": "x" * size,
                    "legal": {"legal_kind": kind}}
        merged = statute.merge_legal([item(1, "bill"), item(2, "bill")],
                                     [item(1, "bill"), item(3, "statute"), item(4, "statute")])
        self.assertEqual([entry["url"].rsplit("/", 2)[-2:] for entry in merged],
                         [["bill", "1"], ["bill", "2"], ["statute", "3"]])
        big = statute.merge_legal([item(1, "bill", 7900), item(2, "bill", 7900)], [item(3, "statute", 7900)])
        self.assertLessEqual(sum(len(entry["text"]) for entry in big), statute.MAX_TOTAL_CHARS)
        self.assertLessEqual(len(big), statute.MAX_ITEMS)


if __name__ == "__main__":
    unittest.main()
