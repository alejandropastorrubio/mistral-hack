import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from mistralai import agents

from despatch.factcheck import worker
from despatch.factcheck.worker import Source, Verdict, country_for_session, deep_search, fetch_cached, fetch_source, guard_verdict, investigate, process, run_editor, run_fast_editor, search_results, session_supported, trusted_url
from despatch.factcheck.retrieval import gov_search, parliament_votes, query_terms, relevant_excerpt
from despatch.factcheck.prechecked import fingerprint, load_prechecked
from despatch.hub.store import Hub
from despatch.live.sessions import SessionConfig
from despatch.translate.schema import RevisionTracker


class Response:
    def model_dump(self, **kwargs):
        return {"outputs": [{"type": "tool.execution", "name": "web_search", "info": {"result": json.dumps({"a": {"url": "https://www.gov.uk/example", "title": "Official"}, "b": {"url": "https://gov.uk.evil.test/", "title": "Fake"}})}}]}


class GuardTests(unittest.TestCase):
    def test_prechecked_requires_review_evidence_and_exact_claim(self):
        claim = {"type": "claim", "id": "c_1", "session": "s", "argument": "Original", "checkable": True}
        check = {"type": "check", "claim_id": "c_1", "session": "s", "status": "supported", "summary": "Supported", "sources": [{"label": "Official", "url": "https://www.gov.uk/example"}]}
        record = {"reviewed": True, "claim": claim, "check": check}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checks.jsonl"
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")
            loaded = load_prechecked(str(path))
            self.assertIn(fingerprint(claim), loaded)
            self.assertNotIn(fingerprint({**claim, "argument": "Changed"}), loaded)
            record["check"]["sources"] = []
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")
            self.assertEqual(load_prechecked(str(path)), {})
            record["reviewed"] = False
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")
            self.assertEqual(load_prechecked(str(path)), {})

    def test_duplicate_prechecked_claim_is_never_reused(self):
        claim = {"type": "claim", "id": "c_1", "session": "s", "checkable": True}
        check = {"type": "check", "claim_id": "c_1", "session": "s", "status": "unverified", "summary": "Pending", "sources": []}
        record = {"reviewed": True, "claim": claim, "check": check}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checks.jsonl"
            path.write_text((json.dumps(record) + "\n") * 2, encoding="utf-8")
            self.assertEqual(load_prechecked(str(path)), {})

    def test_excerpt_selects_matching_passage(self):
        passage = "The official amount was 180 billion pounds for working age welfare."
        text = ("irrelevant text " * 500) + passage + ("unrelated content " * 500)
        excerpt = relevant_excerpt(text, {"argument": "working age welfare cost 180 billion"})
        self.assertIn(passage, excerpt)
        self.assertLess(len(excerpt), len(text))

    def test_context_terms_are_only_search_hints(self):
        terms = query_terms({"argument": "A report was published", "context": [{"kind": "report", "term": "Milburn report", "explanation": "not evidence"}]})
        self.assertIn("Milburn report", terms)
        self.assertNotIn("not evidence", terms)

    def test_domain_restrictions(self):
        self.assertTrue(trusted_url("https://www.gov.uk/example"))
        for url in ("http://gov.uk/", "https://gov.uk.evil.test/", "https://gov.uk@evil.test/", "https://gov.uk:8000/"):
            self.assertFalse(trusted_url(url))

    def test_search_uses_tool_results_only(self):
        self.assertEqual(search_results(Response()), [{"url": "https://www.gov.uk/example", "label": "Official"}])

    def test_verdict_requires_fetched_url(self):
        verdict = Verdict(status="supported", summary="Yes", sources=[Source(label="Fake", url="https://gov.uk/missing", quote="Evidence explicitly confirms the figure")])
        self.assertEqual(guard_verdict(verdict, []).status, "unverified")
        evidence = [{"url": "https://gov.uk/missing", "label": "Official", "text": "Evidence explicitly confirms the figure"}]
        self.assertEqual(guard_verdict(verdict, evidence).sources[0].label, "Official")
        verdict.sources[0].quote = "A fabricated quotation with no match"
        self.assertEqual(guard_verdict(verdict, evidence).status, "unverified")


class SnippetCleaningTests(unittest.TestCase):
    def test_entry_snippet_strips_inline_tags_and_unescapes_entities(self):
        entry = {"description": "The council said <strong>24 member states supported the proposal</strong>. &quot;We&#x27;re ready,&quot; it added &amp; voted."}
        self.assertEqual(worker._entry_snippet(entry),
                         "The council said 24 member states supported the proposal. \"We're ready,\" it added & voted.")
        self.assertEqual(worker._entry_snippet({"snippet": "<p>First paragraph.</p><p>Second<br>line.</p>"}),
                         "First paragraph. Second line.")

    def test_entry_snippet_joins_distinct_extra_snippets(self):
        entry = {
            "description": "Inflation rose to <strong>3.2%</strong> in March.",
            "snippets": ["rose to 3.2%", "The Bank of England held rates at 5.25%.", "", 7, "The Bank of England held rates at 5.25%."],
        }
        self.assertEqual(worker._entry_snippet(entry),
                         "Inflation rose to 3.2% in March. [...] The Bank of England held rates at 5.25%.")
        self.assertEqual(worker._entry_snippet({"snippets": ["Only <b>extra</b> passages here."]}), "Only extra passages here.")
        self.assertEqual(worker._entry_snippet({}), "")

    def test_snippet_fallback_cleans_html(self):
        from despatch.factcheck.packs import RU
        candidate = {"url": "https://www.imf.org/x", "label": "IMF",
                     "snippet": "<strong>24 member states supported the proposal</strong>. &quot;Agreed&quot;"}
        fallback = worker._snippet_fallback(candidate, "timeout", pack=RU)
        self.assertEqual(fallback["text"], '24 member states supported the proposal. "Agreed"')
        self.assertTrue(fallback["unreachable"])

    def test_quote_matches_normalises_typography_but_keeps_case(self):
        source = "The minister said \u201cwe\u2019ll deliver 2020\u20132024 growth\u201d \u2014 a clear pledge."
        self.assertTrue(worker._quote_matches("said \"we'll deliver 2020-2024 growth\" - a clear pledge", source))
        self.assertTrue(worker._quote_matches("said \u201cwe\u2019ll deliver", 'The minister said "we\'ll deliver it.'))
        self.assertTrue(worker._quote_matches("<strong>we\u2019ll deliver</strong>", source))
        self.assertFalse(worker._quote_matches("The Minister said \u201cwe\u2019ll deliver", source))
        self.assertFalse(worker._quote_matches("The minister said [...] a clear pledge", source))


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Tests exercise the Mistral search path; Exa is used only when a key is configured.
        patcher = patch("despatch.factcheck.exa.enabled", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_primary_source_verdict_is_decisive_and_keeps_metadata(self):
        source = {"url": "https://www.gov.uk/quick", "label": "Official", "publisher": "GOV.UK", "date": "2018-11-25", "text": "Evidence explicitly confirms the figure"}
        proposed = Verdict(status="supported", summary="Proposed", conclusion="The figure is confirmed.", sources=[Source(url=source["url"], label=source["label"], quote=source["text"])])
        with patch("despatch.factcheck.worker.gov_search", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=[source]), \
             patch("despatch.factcheck.worker.library.divisions", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.parliament_votes", new_callable=AsyncMock, return_value=None), \
             patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock, return_value=proposed):
            result = await investigate(None, None, {"id": "c_1", "session": "2019-01-15-x"}, None, retriever="official")
        self.assertEqual(result.status, "supported")
        self.assertEqual(result.conclusion, "The figure is confirmed.")
        self.assertEqual((result.sources[0].publisher, result.sources[0].date), ("GOV.UK", "2018-11-25"))

    async def test_deep_search_survives_one_failed_angle(self):
        mistral = MagicMock()
        mistral.beta.conversations.start_async = AsyncMock(side_effect=[Response(), RuntimeError("unavailable"), Response()])
        result = await deep_search(mistral, {"argument": "test"})
        self.assertEqual(len(result), 1)
        self.assertEqual(mistral.beta.conversations.start_async.await_count, 3)

    async def test_fetch_cache_deduplicates_concurrent_requests(self):
        candidate = {"url": "https://www.gov.uk/a-cache-test", "label": "Official"}
        source = {**candidate, "text": "Source text"}
        async def slow_fetch(client, item):
            await asyncio.sleep(0.01)
            return source
        with patch.dict("despatch.factcheck.worker.source_cache", {}, clear=True), patch.dict("despatch.factcheck.worker.source_inflight", {}, clear=True), patch("despatch.factcheck.worker.fetch_source", new_callable=AsyncMock, side_effect=slow_fetch) as fetch:
            first, second = await asyncio.gather(fetch_cached(None, candidate), fetch_cached(None, candidate))
            third = await fetch_cached(None, candidate)
        self.assertEqual(first, second)
        self.assertEqual(second, third)
        self.assertEqual(fetch.await_count, 1)

    async def test_fast_editor_validates_json_output(self):
        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(return_value=MagicMock(choices=[MagicMock(message=MagicMock(content='{"status":"unverified","summary":"Insufficient evidence","sources":[]}'))]))
        result = await run_fast_editor(mistral, "test")
        self.assertEqual(result.status, "unverified")
        self.assertEqual(mistral.chat.complete_async.await_args.kwargs["max_tokens"], 900)

    async def test_running_agent_is_cancelled_not_treated_as_a_verdict(self):
        agent = MagicMock()
        agent.run = AsyncMock(return_value=agents.Running(session_id="session", turn_id="turn", cursor="cursor", text=None))
        agent.session.return_value.cancel = AsyncMock()
        with self.assertRaises(TimeoutError):
            await run_editor(agent, "test", 1)
        agent.session.return_value.cancel.assert_awaited_once()

    async def test_gov_search_excludes_future_and_non_government_results(self):
        payload = {"results": [
            {"link": "/government/news/old", "title": "Old", "public_timestamp": "2026-11-17T00:00:00Z"},
            {"link": "/government/news/future", "title": "Future", "public_timestamp": "2026-11-19T00:00:00Z"},
            {"link": "//evil.test/", "title": "Bad", "public_timestamp": "2026-11-17T00:00:00Z"},
        ]}
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await gov_search(client, {"topic": "welfare", "argument": "welfare spending", "session": "2026-11-18-pmqs"})
        self.assertEqual([entry["url"] for entry in result], ["https://www.gov.uk/government/news/old"])

    async def test_vote_lookup_never_assumes_speaker_is_target(self):
        client = AsyncMock()
        result = await parliament_votes(client, {"argument": "Opposition voted against welfare", "quote": "she voted against it", "member_id": 1427})
        self.assertIsNone(result)
        client.get.assert_not_awaited()

    async def test_vote_lookup_requires_matching_member_and_date(self):
        records = [{"MemberId": 4597, "MemberVotedAye": False, "MemberVotedNo": True, "PublishedDivision": {"DivisionId": 1, "Date": "2026-11-11T15:59:00", "Title": "Welfare amendment"}}]
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=records))
        async with httpx.AsyncClient(transport=transport) as client:
            source = await parliament_votes(client, {"argument": "I voted against welfare", "quote": "I voted against it", "member_id": 4597, "topic": "welfare", "session": "2026-11-18-pmqs"})
        self.assertIn('"MemberVotedNo": true', source["text"])
        self.assertTrue(trusted_url(source["url"]))

    async def test_decisive_verdict_is_independently_reviewed(self):
        source = {"url": "https://gov.uk/example", "label": "Official", "text": "Evidence explicitly confirms the figure"}
        proposed = Verdict(status="supported", summary="Yes", sources=[Source(**{key: source[key] for key in ("url", "label")}, quote=source["text"])])
        reviewed = Verdict(status="unverified", summary="Insufficient evidence")
        reviewer = MagicMock()
        reviewer.run = AsyncMock(return_value=MagicMock(output=reviewed))
        with patch("despatch.factcheck.worker.deep_search", new_callable=AsyncMock, return_value=[source]), patch("despatch.factcheck.worker.fetch_source", new_callable=AsyncMock, return_value=source), patch("despatch.factcheck.worker.run_deep_editor", new_callable=AsyncMock, return_value=proposed), patch("despatch.factcheck.worker.agents.Agent", return_value=reviewer):
            result = await investigate(None, None, {"id": "c_1"}, None, retriever="web")
        self.assertEqual(result.status, "unverified")
        reviewer.run.assert_awaited_once()

    async def test_redirect_cannot_escape_trusted_domains(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(302, headers={"location": "https://evil.test/"}))
        async with httpx.AsyncClient(transport=transport) as client:
            self.assertIsNone(await fetch_source(client, {"url": "https://gov.uk/start", "label": "Test"}))

    async def test_noncheckable_is_ignored(self):
        with patch("despatch.factcheck.worker.publish", new_callable=AsyncMock) as publish:
            await process(None, None, {"checkable": False}, None)
            publish.assert_not_awaited()

    async def test_prechecked_hit_skips_live_research(self):
        claim = {"type": "claim", "id": "c_1", "session": "s", "checkable": True}
        ready = {"status": "unverified", "summary": "Precomputed, marked as human-reviewed: insufficient evidence", "sources": []}
        hub = Hub()
        hub.publish([{**worker.initial_check(claim), "revision": 8}])
        published = []

        def handle(request):
            if request.method == "GET":
                return httpx.Response(200, json=hub.state(claim["session"]))
            hub.publish([json.loads(request.content)])
            published.append(hub.state(claim["session"])["checks"][0])
            return httpx.Response(200)

        with (
            patch.dict(worker.prechecked, {fingerprint(claim): ready}, clear=True),
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "investigate", new_callable=AsyncMock) as investigate_mock,
        ):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                await process(client, None, claim, None)
        self.assertEqual([(event["revision"], event["status"]) for event in published],
                         [(9, "checking"), (10, "unverified")])
        investigate_mock.assert_not_awaited()

    async def test_session_reset_cancels_work_and_allows_same_claim_to_be_checked_again(self):
        claim = {"type": "claim", "id": "c_1", "session": "s", "checkable": True}
        reset = {"type": "session.reset", "session": claim["session"]}
        revisions = RevisionTracker()
        revisions.seed_revision("s", "check", "c_1", 8)
        revisions.seed_revision("other", "check", "c_1", 5)
        started, restarted, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        stamps = []

        async def fake_process(_client, _mistral, incoming, _semaphore):
            stamps.append(worker.stamp_check(worker.initial_check(incoming))["revision"])
            if started.is_set():
                restarted.set()
                return
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        class EventStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield f"data: {json.dumps(claim)}\n\n".encode()
                await started.wait()
                yield f"data: {json.dumps(reset)}\n\n".encode()
                yield f"data: {json.dumps(claim)}\n\n".encode()
                await asyncio.Future()

        def handle(request):
            self.assertEqual(request.url.params["types"], "claim,verify.request,session.reset")
            return httpx.Response(200, stream=EventStream())

        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with (
            patch.dict(os.environ, {"MISTRAL_API_KEY": "offline-test"}),
            patch.dict(worker.prechecked, {}, clear=True),
            patch.object(worker, "load_prechecked", return_value={}),
            patch.object(worker, "Mistral"),
            patch.object(worker.httpx, "AsyncClient", return_value=client),
            patch.object(worker.library, "preload", new_callable=AsyncMock),
            patch.object(worker, "check_revisions", revisions),
            patch.object(worker, "process", side_effect=fake_process),
        ):
            task = asyncio.create_task(worker.main())
            try:
                await asyncio.wait_for(restarted.wait(), timeout=2)
                await asyncio.wait_for(cancelled.wait(), timeout=2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        self.assertEqual(stamps, [9, 1])
        self.assertEqual(revisions.next_revision("other", "check", "c_1"), 6)

    async def test_initial_and_final_event(self):
        claim = {"type": "claim", "id": "c_1", "session": "s", "checkable": True, "t_audio": 1}
        response = httpx.Response(200, json={"turns": []}, request=httpx.Request("GET", "http://test/state"))
        client = AsyncMock()
        client.get.return_value = response
        with patch("despatch.factcheck.worker.DEEP_FALLBACK", False), patch("despatch.factcheck.worker.publish", new_callable=AsyncMock) as publish, patch("despatch.factcheck.worker.investigate", new_callable=AsyncMock, return_value=Verdict(status="context", summary="Context")):
            await process(client, None, claim, __import__("asyncio").Semaphore(1))
            self.assertEqual(publish.await_count, 3)
            self.assertEqual(publish.await_args_list[0].args[1]["status"], "checking")
            self.assertEqual(publish.await_args_list[0].args[1]["summary"], "Checking sources.")
            self.assertEqual([call.args[1]["final"] for call in publish.await_args_list], [False, False, True])

    async def test_imported_spanish_session_routes_by_country(self):
        imported = SessionConfig(
            id="2026-12-01-imported-es",
            title="Imported Spanish debate",
            house="Congreso",
            date="2026-12-01",
            clip_start_utc="2026-12-01T18:00:00Z",
            video="",
            parliamentlive_event=None,
            chair="Moderador",
            government_parties=("PSOE",),
            briefing="Spanish debate.",
            source_language="es",
            country="es",
            timezone="Europe/Madrid",
            uk_commons=False,
            imported=True,
        )
        claim = {"type": "claim", "id": "c_es_1", "session": imported.id, "checkable": True, "t_audio": 5}
        response = httpx.Response(200, json={"turns": []}, request=httpx.Request("GET", "http://test/state"))
        client = AsyncMock()
        client.get.return_value = response
        expected = Verdict(status="context", summary="Spanish context")
        async def fake_spanish(_client, _mistral, _claim, _turn, report_sources, *, pack, session=None):
            self.assertEqual(pack.code, "es")
            self.assertIs(session, imported)
            await report_sources([{"label": "BOE", "url": "https://www.boe.es/example",
                                   "source_type": "state", "snippet_only": True, "text": "An excerpt"}])
            return expected
        with patch("despatch.factcheck.worker.all_sessions", return_value={imported.id: imported}), \
             patch("despatch.factcheck.worker.publish", new_callable=AsyncMock) as publish, \
             patch("despatch.factcheck.worker.check_pack_claim", new_callable=AsyncMock, side_effect=fake_spanish) as spanish_mock, \
             patch("despatch.factcheck.worker.investigate", new_callable=AsyncMock) as uk_mock:
            self.assertEqual(country_for_session(imported.id), "es")
            self.assertTrue(session_supported(imported.id))
            await process(client, None, claim, asyncio.Semaphore(1))
        spanish_mock.assert_awaited_once()
        uk_mock.assert_not_awaited()
        self.assertEqual(publish.await_count, 3)
        self.assertEqual(publish.await_args_list[0].args[1]["status"], "checking")
        self.assertEqual(publish.await_args_list[0].args[1]["summary"], "Comprobando fuentes.")
        self.assertEqual(publish.await_args_list[1].args[1]["status"], "checking")
        self.assertEqual(publish.await_args_list[1].args[1]["summary"], "Leyendo las fuentes.")
        self.assertEqual(publish.await_args_list[1].args[1]["sources"], [
            {"label": "BOE", "url": "https://www.boe.es/example", "source_type": "state", "snippet_only": True},
        ])
        self.assertEqual(publish.await_args_list[2].args[1]["status"], "context")
        self.assertTrue(publish.await_args_list[2].args[1]["final"])

    async def test_session_supported_uses_all_sessions_not_built_in(self):
        ru_cfg = SessionConfig(
            id="2026-12-01-imported-ru", title="Duma", house="State Duma", date="2026-12-01",
            clip_start_utc="2026-12-01T09:00:00Z", video="", parliamentlive_event=None,
            chair="Speaker", government_parties=("ER",), briefing="RU",
            source_language="ru", country="ru", timezone="Europe/Moscow", uk_commons=False, imported=True,
        )
        es_cfg = SessionConfig(
            id="2026-12-01-imported-es2", title="Debate", house="TV", date="2026-12-01",
            clip_start_utc="2026-12-01T20:00:00Z", video="", parliamentlive_event=None,
            chair="Mod", government_parties=("PSOE",), briefing="ES",
            source_language="es", country="es", timezone="Europe/Madrid", uk_commons=False, imported=True,
        )
        fr_cfg = SessionConfig(
            id="2026-12-01-imported-fr", title="Débat", house="TV", date="2026-12-01",
            clip_start_utc="2026-12-01T20:00:00Z", video="", parliamentlive_event=None,
            chair="Mod", government_parties=(), briefing="FR",
            source_language="fr", country="fr", timezone="Europe/Paris", uk_commons=False, imported=True,
        )
        with patch("despatch.factcheck.worker.all_sessions", return_value={ru_cfg.id: ru_cfg, es_cfg.id: es_cfg, fr_cfg.id: fr_cfg}):
            self.assertEqual(country_for_session(ru_cfg.id), "ru")
            self.assertTrue(session_supported(ru_cfg.id))  # Phase 5a adds the ru/cn packs
            self.assertEqual(country_for_session(fr_cfg.id), "fr")
            self.assertFalse(session_supported(fr_cfg.id))
            self.assertEqual(country_for_session(es_cfg.id), "es")
            self.assertTrue(session_supported(es_cfg.id))
            self.assertEqual(country_for_session("unknown-session"), "uk")
            self.assertTrue(session_supported("unknown-session"))

    async def test_progressive_official_then_web_checks(self):
        claim = {"type": "claim", "id": "c_1", "session": "s", "checkable": True}
        response = httpx.Response(200, json={"turns": []}, request=httpx.Request("GET", "http://test/state"))
        client = AsyncMock()
        client.get.return_value = response
        results = [Verdict(status="context", summary="Early context"), Verdict(status="unverified", summary="Final result")]
        with patch("despatch.factcheck.worker.RETRIEVER", "official"), patch("despatch.factcheck.worker.DEEP_FALLBACK", True), patch("despatch.factcheck.worker.SPECULATIVE_SEARCH", False), patch("despatch.factcheck.worker.publish", new_callable=AsyncMock) as publish, patch("despatch.factcheck.worker.investigate", new_callable=AsyncMock, side_effect=results) as investigate_mock:
            await process(client, None, claim, __import__("asyncio").Semaphore(1))
        self.assertEqual(publish.await_count, 3)
        self.assertEqual([call.args[1]["final"] for call in publish.await_args_list], [False, False, True])
        self.assertTrue(investigate_mock.await_args_list[0].kwargs["quick"])
        self.assertNotIn("quick", investigate_mock.await_args_list[1].kwargs)
        # A final "unverified" does not erase the sourced quick assessment.
        self.assertEqual(publish.await_args_list[2].args[1]["status"], "context")


if __name__ == "__main__":
    unittest.main()
