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
from despatch.factcheck.asof import AsOf
from despatch.factcheck.cache import ByteLRU, sizeof
from despatch.factcheck.packs import UK
from despatch.factcheck.worker import Source, Verdict, check_pack_claim, country_for_session, deep_search, fetch_cached, fetch_source, guard_verdict, investigate, process, run_editor, run_fast_editor, search_results, session_supported, trusted_url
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
        self.assertEqual(await self._interrupt_check("session.reset"), [9, 1])

    async def test_cutoff_cancels_work_without_automatically_rechecking_the_recording(self):
        self.assertEqual(await self._interrupt_check("evidence.cutoff"), [9])

    async def _interrupt_check(self, kind):
        claim = {"type": "claim", "id": "c_1", "session": "s", "checkable": True}
        reset = {"type": kind, "session": claim["session"], "evidence_cutoff": "2019-01-15"}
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
            self.assertEqual(request.url.params["types"], "claim,claim.retract,session.reset,evidence.cutoff,verify.request")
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
                if kind == "session.reset":
                    await asyncio.wait_for(restarted.wait(), timeout=2)
                await asyncio.wait_for(cancelled.wait(), timeout=2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        self.assertEqual(revisions.next_revision("other", "check", "c_1"), 6)
        return stamps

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
        async def fake_spanish(_client, _mistral, _claim, _turn, report_sources, *, pack, session=None, review=None):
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


class _DatedResponse:
    """A web_search tool result whose entries carry search-engine dates."""

    def __init__(self, entries: dict):
        self.entries = entries

    def model_dump(self, **kwargs):
        return {"outputs": [{"type": "tool.execution", "name": "web_search", "info": {"result": json.dumps(self.entries)}}]}


DATED_UK = {
    "old": {"url": "https://www.gov.uk/government/news/old", "title": "Old", "date": "2019-01-10"},
    "future": {"url": "https://www.gov.uk/government/news/future", "title": "Future", "date": "2019-02-01"},
    "url_future": {"url": "https://www.gov.uk/2020/03/01/page", "title": "URL-dated future"},
    "undated": {"url": "https://www.gov.uk/government/news/undated", "title": "Undated"},
}


class CutoffAndCacheTests(unittest.TestCase):
    def test_query_terms_include_decree_but_never_explanation(self):
        claim = {"argument": "The decree changed it", "context": [
            {"kind": "decree", "term": "Real Decreto 1/2024", "explanation": "explains the decree in prose"},
            {"kind": "person", "term": "Someone", "explanation": "a person"},
        ]}
        terms = query_terms(claim)
        self.assertIn("Real Decreto 1/2024", terms)
        self.assertNotIn("Someone", terms)
        self.assertFalse(any("prose" in term for term in terms))

    def test_merged_excerpt_lets_a_quote_cross_the_window_seam(self):
        # Windows of 1000 characters step by 800: the windows at 800 and 1600 overlap in 1600..1800.
        filler = "x " * 2500
        body = ("welfare spending rose sharply " * 14)[:400]
        text = filler[:1500] + body + filler[1900:]
        claim = {"argument": "welfare spending rose sharply"}
        excerpt = relevant_excerpt(text, claim, width=1000, maximum=2)
        self.assertNotIn("[...]", excerpt)
        self.assertEqual(excerpt, text[800:2600])
        quote = text[1520:1880].strip()  # crosses the 1800 boundary and starts before the 1600 window
        evidence = [{"url": "https://www.gov.uk/x", "label": "Official", "text": excerpt}]
        verdict = Verdict(status="supported", summary="Yes", sources=[Source(label="x", url="https://www.gov.uk/x", quote=quote)])
        guarded = guard_verdict(verdict, evidence)
        self.assertEqual(guarded.status, "supported")
        self.assertEqual(guarded.sources[0].quote, quote)

    def test_separate_excerpt_windows_still_marked(self):
        filler = "x " * 4000
        text = filler[:200] + "welfare spending billion" + filler[224:6000] + "welfare spending billion" + filler[6024:]
        excerpt = relevant_excerpt(text, {"argument": "welfare spending billion"}, width=1000, maximum=2)
        self.assertEqual(excerpt.count(" [...] "), 1)

    def test_uk_search_results_are_date_filtered_and_replays_drop_undated(self):
        response = _DatedResponse(DATED_UK)
        replay = search_results(response, pack=UK, as_of=AsOf("2019-01-15", False, "date"))
        self.assertEqual([(item["url"], item.get("date")) for item in replay],
                         [("https://www.gov.uk/government/news/old", "2019-01-10")])
        live = search_results(response, pack=UK, as_of=AsOf("2019-01-15", True, "date"))
        self.assertEqual([item["url"] for item in live],
                         ["https://www.gov.uk/government/news/old", "https://www.gov.uk/government/news/undated"])
        # Legacy string cutoff: dated items still filtered, undated kept; no cutoff: unchanged UK output.
        legacy = search_results(response, pack=UK, as_of="2019-01-15")
        self.assertNotIn("https://www.gov.uk/government/news/future", [item["url"] for item in legacy])
        self.assertIn("https://www.gov.uk/government/news/undated", [item["url"] for item in legacy])
        self.assertEqual(len(search_results(response, pack=UK)), 4)
        self.assertNotIn("date", search_results(response, pack=UK)[0])

    def test_byte_lru_charges_real_string_storage_and_evicts(self):
        cyrillic = "ж" * 1_000_000
        self.assertGreaterEqual(sizeof(cyrillic), 2_000_000)
        self.assertGreaterEqual(sizeof({"text": cyrillic}), 2_000_000)
        self.assertGreaterEqual(sizeof(("k", "😀" * 1000)), 4000)
        cache = ByteLRU(max_bytes=5 * 2**20)
        cache["a"] = {"text": cyrillic}
        cache["b"] = {"text": cyrillic}
        self.assertIn("a", cache)
        cache["a"]  # touch: "b" is now least recently used
        cache["c"] = {"text": cyrillic}
        self.assertEqual(sorted(cache), ["a", "c"])
        self.assertLessEqual(cache.total_bytes, cache.max_bytes)
        cache["huge"] = "y" * (6 * 2**20)  # larger than the whole budget: never stored
        self.assertNotIn("huge", cache)
        self.assertEqual(sorted(cache), ["a", "c"])

    def test_byte_lru_ttl_and_patch_dict(self):
        now = [0.0]
        cache = ByteLRU(max_bytes=2**20, ttl_s=300, clock=lambda: now[0])
        cache["k"] = "value"
        with patch.dict(cache, {"temp": "x"}, clear=True):
            self.assertEqual(dict(cache), {"temp": "x"})
        self.assertEqual(dict(cache), {"k": "value"})
        now[0] = 301
        self.assertIsNone(cache.get("k"))
        self.assertEqual(len(cache), 0)
        self.assertEqual(cache.total_bytes, 0)

    def test_source_cache_is_a_byte_lru_mapping(self):
        self.assertIsInstance(worker.source_cache, ByteLRU)
        self.assertEqual(worker.source_cache.max_bytes, 24 * 2**20)
        self.assertEqual(worker.source_cache.ttl_s, 300)
        self.assertIsInstance(worker.source_inflight, dict)

    def test_long_quotes_are_trimmed_to_a_verbatim_prefix_or_dropped(self):
        url = "https://www.gov.uk/long"
        words = " ".join(f"word{index}" for index in range(200))
        evidence = [{"url": url, "label": "Official", "text": "Intro. " + words + " End."}]
        verdict = Verdict(status="supported", summary="Yes", sources=[Source(label="x", url=url, quote=words)])
        guarded = guard_verdict(verdict, evidence)
        self.assertEqual(guarded.status, "supported")
        trimmed = guarded.sources[0].quote
        self.assertLessEqual(len(trimmed), worker.MAX_QUOTE_CHARS)
        self.assertTrue(words.startswith(trimmed))
        self.assertEqual(words[len(trimmed)], " ")  # ends on a word boundary
        token = "a" * 700
        unbroken = Verdict(status="supported", summary="Yes", sources=[Source(label="x", url=url, quote=token)])
        self.assertEqual(guard_verdict(unbroken, [{"url": url, "label": "Official", "text": token}]).status, "unverified")
        cjk = "国内生产总值增长百分之五" * 60
        cjk_verdict = Verdict(status="supported", summary="Yes", sources=[Source(label="x", url=url, quote=cjk)])
        cjk_guarded = guard_verdict(cjk_verdict, [{"url": url, "label": "Official", "text": cjk}])
        self.assertEqual(cjk_guarded.status, "supported")
        self.assertEqual(cjk_guarded.sources[0].quote, cjk[:worker.MAX_QUOTE_CHARS])
        short = Verdict(status="supported", summary="Yes", sources=[Source(label="x", url=url, quote=words[:300])])
        self.assertEqual(guard_verdict(short, evidence).sources[0].quote, words[:300])
        # A Latin quote whose only space is near the start has no usable boundary: dropped, not cut to a stub.
        early_space = "Intro " + "b" * 700
        early = Verdict(status="supported", summary="Yes", sources=[Source(label="x", url=url, quote=early_space)])
        self.assertEqual(guard_verdict(early, [{"url": url, "label": "Official", "text": early_space}]).status, "unverified")

    def test_long_cjk_quote_with_an_early_ascii_space_is_sliced_not_dropped(self):
        url = "https://www.gov.cn/long"
        cjk = "2023 " + "国内生产总值增长百分之五" * 60
        self.assertEqual(worker._trim_quote(cjk), cjk[:worker.MAX_QUOTE_CHARS])
        verdict = Verdict(status="supported", summary="Yes", sources=[Source(label="x", url=url, quote=cjk)])
        guarded = guard_verdict(verdict, [{"url": url, "label": "Official", "text": cjk}])
        self.assertEqual(guarded.status, "supported")
        self.assertEqual(len(guarded.sources[0].quote), worker.MAX_QUOTE_CHARS)
        self.assertEqual(guarded.sources[0].quote, cjk[:worker.MAX_QUOTE_CHARS])

    def test_byte_lru_rejects_invalid_ttl_and_overhead(self):
        for kwargs in ({"ttl_s": 0}, {"ttl_s": -1}, {"overhead": -1}):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                ByteLRU(max_bytes=1024, **kwargs)
        self.assertIsNone(ByteLRU(max_bytes=1024, ttl_s=None, overhead=0).ttl_s)


class CutoffAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch("despatch.factcheck.exa.enabled", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_web_retriever_passes_as_of_to_deep_search(self):
        as_of = AsOf("2019-01-15", False, "as_of")
        with patch.object(worker, "deep_search", new_callable=AsyncMock, return_value=[]) as deep:
            await investigate(None, None, {"id": "c_1", "session": "2026-12-08-upload"}, None, retriever="web", as_of=as_of)
        self.assertIs(deep.await_args.kwargs["as_of"], as_of)
        with patch.object(worker, "deep_search", new_callable=AsyncMock, return_value=[]) as deep, \
             patch.object(worker, "all_sessions", return_value={}):
            await investigate(None, None, {"id": "c_1", "session": "2019-01-15-x"}, None, retriever="web")
        self.assertEqual(deep.await_args.kwargs["as_of"], AsOf("2019-01-15", False, "session_id"))

    async def test_speculative_deep_search_and_investigate_receive_the_session_cutoff(self):
        upload = SessionConfig(
            id="2026-12-08-upload-old", title="Old recording", house="Commons", date="2026-12-08",
            clip_start_utc="2026-12-08T00:00:00Z", video="", parliamentlive_event=None, chair="Speaker",
            government_parties=(), briefing="", imported=True, as_of="2019-01-15",
        )
        claim = {"type": "claim", "id": "c_1", "session": upload.id, "checkable": True}
        response = httpx.Response(200, json={"turns": []}, request=httpx.Request("GET", "http://test/state"))
        client = AsyncMock()
        client.get.return_value = response
        expected = AsOf("2019-01-15", False, "as_of")
        with patch.object(worker, "RETRIEVER", "official"), patch.object(worker, "DEEP_FALLBACK", True), \
             patch.object(worker, "all_sessions", return_value={upload.id: upload}), \
             patch.object(worker, "publish", new_callable=AsyncMock), \
             patch.object(worker, "deep_search", new_callable=AsyncMock, return_value=[]) as deep, \
             patch.object(worker, "investigate", new_callable=AsyncMock,
                          return_value=Verdict(status="context", summary="Context")) as investigate_mock:
            await process(client, None, claim, asyncio.Semaphore(1))
        self.assertEqual(deep.await_args.kwargs["as_of"], expected)
        self.assertEqual([call.kwargs["as_of"] for call in investigate_mock.await_args_list], [expected, expected])

    async def test_payload_sitting_is_the_effective_cutoff(self):
        payload = json.loads(worker.payload_for({"session": "2026-12-08-upload"}, None, [], AsOf("2019-01-15", False, "as_of")))
        self.assertEqual(payload["sitting"], "2019-01-15")
        self.assertEqual(json.loads(worker.payload_for({"session": "2016-02-22-x"}, None, []))["sitting"], "2016-02-22")

    async def test_fetch_cache_stays_under_its_byte_cap(self):
        async def big(client, candidate):
            return {"url": candidate["url"], "label": "x", "text": "a" * 1_000_000}
        with patch.dict(worker.source_cache, {}, clear=True), patch.dict(worker.source_inflight, {}, clear=True), \
             patch.object(worker, "fetch_source", side_effect=big):
            for index in range(300):
                await fetch_cached(None, {"url": f"https://www.gov.uk/page-{index}", "label": "x"})
                self.assertLessEqual(worker.source_cache.total_bytes, worker.source_cache.max_bytes)
            self.assertLess(len(worker.source_cache), 30)
            self.assertIn(("https://www.gov.uk/page-299", None), worker.source_cache)

    async def test_fetch_cache_keys_replays_by_cutoff_and_shares_live(self):
        candidate = {"url": "https://www.gov.uk/keyed", "label": "Official"}
        with patch.dict(worker.source_cache, {}, clear=True), patch.dict(worker.source_inflight, {}, clear=True), \
             patch.object(worker, "fetch_source", new_callable=AsyncMock, return_value={**candidate, "text": "Text"}) as fetch:
            await fetch_cached(None, candidate, as_of=AsOf("2019-01-15", False, "date"))
            await fetch_cached(None, candidate, as_of=AsOf("2016-02-22", False, "date"))
            await fetch_cached(None, candidate, as_of=AsOf("2019-01-15", False, "date"))
            await fetch_cached(None, candidate, as_of=AsOf("2026-12-08", True, "date"))
            await fetch_cached(None, candidate)
            keys = set(worker.source_cache)
        self.assertEqual(fetch.await_count, 3)
        self.assertEqual(keys, {("https://www.gov.uk/keyed", "2019-01-15"), ("https://www.gov.uk/keyed", "2016-02-22"),
                                ("https://www.gov.uk/keyed", None)})
        self.assertEqual(worker.source_key("https://u", AsOf("2019-01-15", True, "date")), ("https://u", None))

    async def test_large_pages_are_parsed_off_the_event_loop(self):
        page = "<html><body><p>" + ("Official statistics paragraph. " * 20000) + "</p></body></html>"
        transport = httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": "text/html"}, text=page))
        real_to_thread = asyncio.to_thread
        with patch.object(worker.asyncio, "to_thread", side_effect=real_to_thread) as to_thread:
            async with httpx.AsyncClient(transport=transport) as client:
                doc = await fetch_source(client, {"url": "https://www.gov.uk/big", "label": "Big"})
        to_thread.assert_called_once()
        self.assertEqual(len(doc["text"]), worker.MAX_SOURCE_CHARS)
        self.assertTrue(doc["text"].startswith("Official statistics paragraph."))

    async def test_library_documents_keep_more_text_than_ordinary_web_pages(self):
        paragraph = "Article 50 of the Withdrawal Agreement sets out the arrangements. "
        page = paragraph * 15000  # about a million characters
        transport = httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": "text/plain"}, text=page))
        url = "https://assets.publishing.service.gov.uk/withdrawal-agreement.pdf"
        entry = {"url": url, "label": "Withdrawal Agreement"}
        with patch.dict(worker.source_cache, {}, clear=True), patch.dict(worker.source_inflight, {}, clear=True), \
             patch.dict(worker.library._documents, {}, clear=True), patch.dict(worker.library._loading, {}, clear=True):
            async with httpx.AsyncClient(transport=transport) as client:
                web = await fetch_cached(client, {"url": url, "label": "Web"})
                self.assertEqual(len(web["text"]), worker.MAX_SOURCE_CHARS)
                self.assertEqual(len((await fetch_source(client, {"url": url, "label": "Web"}))["text"]), worker.MAX_SOURCE_CHARS)
                document = await worker.library.document(client, fetch_cached, entry)
                self.assertGreater(len(document["text"]), worker.MAX_SOURCE_CHARS)
                self.assertEqual(len(document["text"]), len(" ".join(page.split())))
                # The capped web entry and the long library entry are cached separately.
                self.assertEqual(len((await fetch_cached(client, {"url": url, "label": "Web"}))["text"]), worker.MAX_SOURCE_CHARS)
                capped = await fetch_cached(client, {"url": url, "label": "Huge"}, max_chars=worker.library.MAX_DOCUMENT_CHARS)
                self.assertLessEqual(len(capped["text"]), worker.library.MAX_DOCUMENT_CHARS)
            worker.library._documents.clear()

            async def two_arg_fetch(client, candidate):  # test doubles take no max_chars
                return {"url": candidate["url"], "label": candidate["label"], "text": "short text"}

            document = await worker.library.document(None, two_arg_fetch, entry)
            self.assertEqual(document["text"], "short text")



class TransientFailureRetryTests(unittest.IsolatedAsyncioTestCase):
    def _transport(self, hub: Hub, posted: list) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json=hub.state(request.url.params["session"]))
            event = json.loads(request.content)
            hub.publish([event])
            posted.append(event)
            return httpx.Response(200, json={"seq": [hub.seq]})
        return httpx.MockTransport(handle)

    async def test_unavailable_check_is_retried_but_a_real_unverified_verdict_is_not(self):
        session = "2016-02-22-transient"
        claim = {"type": "claim", "id": "c_1", "session": session, "checkable": True, "argument": "The deal gives a special status"}
        claim_fp = fingerprint(claim)[:16]
        base = {"type": "check", "claim_id": "c_1", "session": session, "status": "unverified", "final": True,
                "claim_fp": claim_fp, "conclusion": "", "sources": []}
        self.assertTrue(worker.transient_failure({**base, "summary": worker.check_message("unavailable", "es")}))
        self.assertTrue(worker.transient_failure({**base, "summary": worker.QUICK_UNAVAILABLE}))
        self.assertFalse(worker.transient_failure({**base, "summary": "No source backs this."}))
        self.assertFalse(worker.transient_failure({**base, "status": "context", "summary": worker.check_message("unavailable")}))
        for summary, retried in ((worker.check_message("unavailable", "en"), True), ("No source backs this.", False)):
            with self.subTest(summary=summary):
                hub = Hub()
                hub.publish([claim, {**base, "summary": summary, "revision": 3}])
                posted: list[dict] = []
                with patch.object(worker, "check_revisions", RevisionTracker()), \
                     patch.object(worker, "all_sessions", return_value={}), \
                     patch.dict(worker.prechecked, {}, clear=True), \
                     patch.object(worker, "DEEP_FALLBACK", False), patch.object(worker, "RETRIEVER", "official"), \
                     patch.object(worker, "investigate", new_callable=AsyncMock,
                                  return_value=Verdict(status="unverified", summary="Still nothing")) as investigate_mock:
                    async with httpx.AsyncClient(transport=self._transport(hub, posted)) as client:
                        await process(client, MagicMock(), claim, asyncio.Semaphore(1))
                if retried:
                    self.assertEqual(posted[0]["status"], "checking")
                    self.assertTrue(investigate_mock.await_count >= 1)
                    self.assertTrue(posted[-1]["final"])
                else:
                    self.assertEqual(posted, [])
                    investigate_mock.assert_not_awaited()


class ManualVerifyIntersectionTests(unittest.IsolatedAsyncioTestCase):
    """Arco's on-demand verification meets PR 1's claim_fp idempotency and claim.retract cancellation."""

    SESSION = "2016-02-22-manual"

    def _claim(self, cid: str, argument: str) -> dict:
        return {"type": "claim", "id": cid, "session": self.SESSION, "checkable": True, "topic": "eu",
                "topic_id": "t_eu", "argument": argument, "t_audio": 3.0}

    @staticmethod
    def _transport(hub: Hub, posted: list, stream=None, gets: list | None = None) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/stream"):
                return httpx.Response(200, stream=stream)
            if request.method == "GET":
                if gets is not None:
                    gets.append(request.url.params["session"])
                return httpx.Response(200, json=hub.state(request.url.params["session"]))
            event = json.loads(request.content)
            hub.publish([event])
            posted.append(event)
            return httpx.Response(200, json={"seq": [hub.seq]})
        return httpx.MockTransport(handle)

    async def test_verify_request_verifies_budget_capped_claim_despite_recorded_claim_fp(self):
        hub = Hub()
        first, capped = self._claim("c_1", "The deal gives the UK a special status"), self._claim("c_2", "Net migration fell by half")
        hub.publish([first, capped])
        posted: list[dict] = []
        source = Source(label="ONS", url="https://www.ons.gov.uk/migration", quote="Net migration fell")
        with (
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "verify_budget", worker.SessionVerifyBudget()),
            patch.object(worker, "VERIFY_MODE", "budgeted"),
            patch.object(worker, "MAX_CHECKS_PER_SESSION", 1),
            patch.object(worker, "DEEP_FALLBACK", False),
            patch.object(worker, "RETRIEVER", "official"),
            patch.object(worker, "all_sessions", return_value={}),
            patch.dict(worker.prechecked, {}, clear=True),
            patch.object(worker, "investigate", new_callable=AsyncMock) as investigate_mock,
        ):
            investigate_mock.return_value = Verdict(status="supported", summary="Backed by ONS.", sources=[source])
            async with httpx.AsyncClient(transport=self._transport(hub, posted)) as client:
                await process(client, MagicMock(), first, asyncio.Semaphore(1))  # spends the whole budget
                investigate_mock.reset_mock()
                posted.clear()

                await process(client, MagicMock(), capped, asyncio.Semaphore(1))
                capped_check = hub.state(self.SESSION)["checks"][-1]
                self.assertEqual(capped_check["claim_id"], "c_2")
                self.assertTrue(capped_check["budget_capped"])
                self.assertTrue(capped_check["final"])
                self.assertEqual(capped_check["claim_fp"], fingerprint(capped)[:16])
                investigate_mock.assert_not_awaited()

                # A replayed claim (reconnect, restart) honours the recorded claim_fp: nothing is re-published.
                posted.clear()
                await process(client, MagicMock(), capped, asyncio.Semaphore(1))
                self.assertEqual(posted, [])
                investigate_mock.assert_not_awaited()

                # "Verify now" is explicit: neither the recorded claim_fp nor the spent budget may block it.
                await process(client, MagicMock(), capped, asyncio.Semaphore(1), manual=True)
        self.assertTrue(investigate_mock.await_count >= 1)
        self.assertEqual(posted[0]["status"], "checking")
        self.assertEqual(posted[-1]["status"], "supported")
        self.assertTrue(posted[-1]["final"])
        self.assertEqual({event["claim_fp"] for event in posted}, {fingerprint(capped)[:16]})
        final = next(check for check in hub.state(self.SESSION)["checks"] if check["claim_id"] == "c_2")
        self.assertEqual(final["status"], "supported")
        self.assertFalse(final.get("budget_capped"))
        self.assertFalse(final.get("on_demand_ready"))

    async def test_restored_verdict_counts_toward_budget_but_deferred_check_does_not(self):
        hub = Hub()
        done, waiting, fresh = (self._claim("c_1", "Done claim"), self._claim("c_2", "Waiting claim"),
                                self._claim("c_3", "Fresh claim"))
        verdict = {"type": "check", "id": "k_1", "claim_id": "c_1", "session": self.SESSION, "status": "context",
                   "summary": "Context.", "conclusion": "", "sources": [], "final": True, "revision": 3,
                   "claim_fp": fingerprint(done)[:16], "source_lang": "en", "t_audio": 3.0}
        deferred = {**verdict, "id": "k_2", "claim_id": "c_2", "status": "unverified", "budget_capped": True,
                    "on_demand_ready": True, "claim_fp": fingerprint(waiting)[:16]}
        hub.publish([done, waiting, fresh, verdict, deferred])
        budget = worker.SessionVerifyBudget()
        posted: list[dict] = []
        with (
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "verify_budget", budget),
            patch.object(worker, "MAX_CHECKS_PER_SESSION", 1),
            patch.object(worker, "all_sessions", return_value={}),
            patch.object(worker, "investigate", new_callable=AsyncMock) as investigate_mock,
        ):
            async with httpx.AsyncClient(transport=self._transport(hub, posted)) as client:
                for claim in (done, waiting):  # a restart replays both: neither is re-checked
                    await process(client, MagicMock(), claim, asyncio.Semaphore(1))
                self.assertEqual(posted, [])
                self.assertEqual(budget.count(self.SESSION), 1)  # only the real verdict spent the cap
                await process(client, MagicMock(), fresh, asyncio.Semaphore(1))
        investigate_mock.assert_not_awaited()
        self.assertTrue(posted[-1]["budget_capped"])  # the restart did not hand out a fresh budget

    async def test_plain_restart_seeds_budget_from_hub_state_and_caps_new_claims(self):
        hub = Hub()
        done, waiting, transient, fresh = (
            self._claim("c_1", "Done claim"),
            self._claim("c_2", "Deferred claim"),
            self._claim("c_3", "Transient failure claim"),
            self._claim("c_4", "Fresh claim after restart"),
        )
        verdict = {
            "type": "check",
            "id": "k_1",
            "claim_id": "c_1",
            "session": self.SESSION,
            "status": "supported",
            "summary": "Confirmed.",
            "conclusion": "Confirmed.",
            "sources": [{"label": "ONS", "url": "https://www.ons.gov.uk/test", "quote": "Done claim"}],
            "final": True,
            "revision": 3,
            "claim_fp": fingerprint(done)[:16],
            "source_lang": "en",
            "t_audio": 3.0,
        }
        deferred = {
            **verdict,
            "id": "k_2",
            "claim_id": "c_2",
            "status": "unverified",
            "sources": [],
            "budget_capped": True,
            "on_demand_ready": True,
            "claim_fp": fingerprint(waiting)[:16],
        }
        failed = {
            **verdict,
            "id": "k_3",
            "claim_id": "c_3",
            "status": "unverified",
            "sources": [],
            "summary": worker.QUICK_UNAVAILABLE,
            "claim_fp": fingerprint(transient)[:16],
        }
        hub.publish([done, waiting, transient, fresh, verdict, deferred, failed])
        budget = worker.SessionVerifyBudget()
        posted: list[dict] = []
        with (
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "verify_budget", budget),
            patch.object(worker, "MAX_CHECKS_PER_SESSION", 1),
            patch.object(worker, "VERIFY_MODE", "budgeted"),
            patch.object(worker, "all_sessions", return_value={}),
            patch.object(worker, "investigate", new_callable=AsyncMock) as investigate_mock,
        ):
            async with httpx.AsyncClient(transport=self._transport(hub, posted)) as client:
                await process(client, MagicMock(), fresh, asyncio.Semaphore(1))
        investigate_mock.assert_not_awaited()
        self.assertEqual(budget.count(self.SESSION), 1)  # only the real final verdict seeded the budget
        self.assertTrue(posted[-1]["budget_capped"])  # plain restart without replay does not reopen the cap

    async def test_claim_retract_cancels_in_flight_manual_verification_and_forgets_the_claim(self):
        hub = Hub()
        claim = self._claim("c_1", "The deal gives the UK a special status")
        hub.publish([claim])
        posted: list[dict] = []
        gets: list[str] = []
        investigating, cancelled, retracted, second_request = (asyncio.Event(), asyncio.Event(), asyncio.Event(),
                                                               asyncio.Event())
        verify = {"type": "verify.request", "session": self.SESSION, "claim_id": claim["id"]}
        retract = {"type": "claim.retract", "id": claim["id"], "session": self.SESSION}
        calls: list[bool] = []

        async def slow_investigate(*args, **kwargs):
            calls.append(True)
            investigating.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        class EventStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield f"data: {json.dumps(claim)}\n\n".encode()  # on-demand mode: parked, not checked
                while not posted:
                    await asyncio.sleep(0)
                yield f"data: {json.dumps(verify)}\n\n".encode()
                await investigating.wait()
                hub.publish([retract])
                retracted.set()
                yield f"data: {json.dumps(retract)}\n\n".encode()
                await cancelled.wait()
                # A late "Verify now" for the retracted claim must not resurrect a cached copy of it.
                yield f"data: {json.dumps(verify)}\n\n".encode()
                second_request.set()
                await asyncio.Future()

        client = httpx.AsyncClient(transport=self._transport(hub, posted, EventStream(), gets))
        with (
            patch.dict(os.environ, {"MISTRAL_API_KEY": "offline-test"}),
            patch.dict(worker.prechecked, {}, clear=True),
            patch.object(worker, "load_prechecked", return_value={}),
            patch.object(worker, "Mistral"),
            patch.object(worker.httpx, "AsyncClient", return_value=client),
            patch.object(worker.library, "preload", new_callable=AsyncMock),
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "verify_budget", worker.SessionVerifyBudget()),
            patch.object(worker, "VERIFY_MODE", "on_demand"),
            patch.object(worker, "DEEP_FALLBACK", False),
            patch.object(worker, "RETRIEVER", "official"),
            patch.object(worker, "all_sessions", return_value={}),
            patch.object(worker, "investigate", side_effect=slow_investigate),
        ):
            task = asyncio.create_task(worker.main())
            try:
                await asyncio.wait_for(cancelled.wait(), timeout=2)
                posted_at_retract = len(posted)
                gets_at_retract = len(gets)
                await asyncio.wait_for(second_request.wait(), timeout=2)
                for _ in range(20):
                    await asyncio.sleep(0.01)
                    if len(gets) > gets_at_retract:
                        break
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertTrue(retracted.is_set())
        self.assertEqual(len(calls), 1)  # only the first manual run ever investigated
        # Auto pass parked the claim (on_demand), then the manual run published "checking"; nothing after retract.
        self.assertEqual([event["status"] for event in posted], ["unverified", "checking"])
        self.assertTrue(posted[0]["on_demand_ready"])
        self.assertEqual(len(posted), posted_at_retract)
        # The retract dropped the cached claim: the late request had to ask the hub, which no longer has it.
        self.assertGreater(len(gets), gets_at_retract)
        self.assertEqual(hub.state(self.SESSION)["claims"], [])



# ---------------------------------------------------------------------------------------------------------------
# PR 2: legal evidence in the worker (guarded internal Source vs model-facing EditorSource, wire contract, paths)

LEGAL_URL = "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-06-01#section-86"
LEGAL_TEXT = ("86 Threshold figure\n(1) OFCOM must carry out a consultation to inform the setting of the threshold "
              "figure for the purposes of section 85.\n(2) The threshold figure is to be set by regulations.")


def legal_item(url=LEGAL_URL, text=LEGAL_TEXT, **legal):
    return {"url": url, "label": "Online Safety Act 2023, s. 86 (as at 2024-06-01)", "text": text,
            "publisher": "legislation.gov.uk", "date": "2024-01-10", "source_type": "official",
            "legal": {"jurisdiction": "uk", "instrument": "act", "provision": "s. 86", "ref": "section/86",
                      "as_of": "2024-06-01", "legal_kind": "statute", "legal_status": "in_force", "valid_from": "2024-01-10",
                      "valid_to": None, "version": "point_in_time", "unapplied_effects": False,
                      "retrospective_effect": False, "context_only": False, "as_passed": False, **legal}}


QUOTE = "OFCOM must carry out a consultation to inform the setting of the threshold figure"
OTHER = {"url": "https://www.gov.uk/osa", "label": "GOV.UK", "text": "The Online Safety Act threshold consultation closed in May."}


def cite(status, *urls_and_quotes):
    return Verdict(status=status, summary="S", conclusion="C",
                   sources=[worker.EditorSource(label="whatever the model wrote", url=url, quote=quote) for url, quote in urls_and_quotes])


class LegalSchemaTests(unittest.TestCase):
    def test_model_facing_schema_has_no_legal_fields(self):
        schema = json.dumps(Verdict.model_json_schema())
        for field in ("provision", "as_of", "legal_kind", "legal_status", '"legal"', "valid_from", "context_only"):
            self.assertNotIn(field, schema)
        self.assertEqual(set(worker.EditorSource.model_fields), {"label", "url", "quote"})

    def test_model_supplied_legal_status_is_ignored(self):
        raw = json.dumps({"status": "supported", "summary": "S", "sources": [
            {"label": "x", "url": LEGAL_URL, "quote": QUOTE, "legal_status": "repealed", "provision": "s. 99",
             "legal_kind": "bill", "as_of": "2030-01-01", "legal": {"retrospective_effect": False}}]})
        proposed = Verdict.model_validate_json(raw)
        self.assertNotIn("legal_status", proposed.sources[0].model_dump())
        guarded = guard_verdict(proposed, [legal_item()])
        source = guarded.sources[0]
        self.assertEqual((source.provision, source.as_of, source.legal_kind, source.legal_status),
                         ("s. 86", "2024-06-01", "statute", "in_force"))
        self.assertEqual(source.label, "Online Safety Act 2023, s. 86 (as at 2024-06-01)")
        unguarded = guard_verdict(Verdict.model_validate_json(raw.replace(LEGAL_URL, OTHER["url"]).replace(QUOTE, "threshold consultation closed in May")), [OTHER])
        self.assertIsNone(unguarded.sources[0].legal_status)
        self.assertIsNone(unguarded.sources[0].legal)

    def test_guard_copies_legal_metadata_from_the_evidence_item(self):
        item = legal_item(vacatio_gap=False)
        guarded = guard_verdict(cite("supported", (LEGAL_URL, QUOTE)), [item])
        self.assertEqual(guarded.status, "supported")
        self.assertEqual(guarded.sources[0].legal, item["legal"])
        self.assertIsNot(guarded.sources[0].legal, item["legal"])

    def test_wire_contract_carries_four_legal_fields_and_never_the_internal_dict(self):
        check = {"type": "check", "claim_id": "c_1", "session": "s"}
        worker.apply_verdict(check, guard_verdict(cite("supported", (LEGAL_URL, QUOTE)), [legal_item()]), True)
        source = check["sources"][0]
        self.assertNotIn("legal", source)
        self.assertEqual({key: source[key] for key in worker.LEGAL_WIRE_FIELDS},
                         {"provision": "s. 86", "as_of": "2024-06-01", "legal_kind": "statute", "legal_status": "in_force"})
        from despatch.contracts import CheckEvent
        CheckEvent.model_validate({**check, "status": "supported"})

    def test_editor_payload_carries_legal_metadata_beside_the_text(self):
        payload = json.loads(worker.payload_for({"quote": "q"}, None, [legal_item(), OTHER], "2024-06-01"))
        legal = payload["sources"][0]["legal"]
        self.assertEqual(payload["sources"][0]["text"], LEGAL_TEXT)
        self.assertEqual(legal["provision"], "s. 86")
        self.assertNotIn("valid_to", legal)  # None values are dropped
        self.assertNotIn("legal", payload["sources"][1])


class LegalDecisivenessTests(unittest.TestCase):
    def test_retrospective_only_decisive_verdict_becomes_context(self):
        for flag in ("retrospective_effect", "context_only"):
            with self.subTest(flag=flag):
                guarded = guard_verdict(cite("contradicted", (LEGAL_URL, QUOTE)), [legal_item(**{flag: True})])
                self.assertEqual(guarded.status, "context")
                self.assertEqual(len(guarded.sources), 1)

    def test_an_eligible_source_keeps_the_verdict_decisive(self):
        evidence = [legal_item(retrospective_effect=True), OTHER]
        guarded = guard_verdict(cite("supported", (LEGAL_URL, QUOTE), (OTHER["url"], "threshold consultation closed in May")), evidence)
        self.assertEqual(guarded.status, "supported")

    def test_context_and_unverified_are_untouched(self):
        self.assertEqual(guard_verdict(cite("context", (LEGAL_URL, QUOTE)), [legal_item(retrospective_effect=True)]).status, "context")

    def test_legal_evidence_urls_stay_unique(self):
        from despatch.factcheck import statute
        long_text = "\n".join(f"({index}) " + "word " * 300 for index in range(1, 10))
        items = statute.cap_items([legal_item(text=long_text), legal_item(url=LEGAL_URL.replace("86", "87")), legal_item()])
        urls = [item["url"] for item in items]
        self.assertEqual(len(urls), len(set(urls)))
        # Leading slices first: one long provision never crowds out the other cited provisions.
        self.assertEqual(urls, [LEGAL_URL + "-slice-1", LEGAL_URL.replace("86", "87"), LEGAL_URL])

    def test_legal_quote_repair_trigger(self):
        evidence = [legal_item(), OTHER]
        proposed = cite("supported", (LEGAL_URL, "OFCOM must consult on the threshold"))
        result = guard_verdict(proposed, evidence)
        self.assertTrue(worker.needs_legal_quote_repair(proposed, result, evidence))
        other = cite("supported", (OTHER["url"], "a paraphrase"))
        self.assertFalse(worker.needs_legal_quote_repair(other, guard_verdict(other, evidence), evidence))


class LegalPathTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch("despatch.factcheck.exa.enabled", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def official(self, editor, legal=None, ref_docs=(), library_docs=()):
        return [
            patch("despatch.factcheck.worker.gov_search", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=list(library_docs)),
            patch("despatch.factcheck.worker.library.divisions", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.parliament_votes", new_callable=AsyncMock, return_value=None),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=list(ref_docs)),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=list(legal or [])),
            editor,
        ]

    async def run_patched(self, patches, coro_factory):
        self.mocks = [patcher.start() for patcher in patches]
        try:
            return await coro_factory()
        finally:
            for patcher in reversed(patches):
                patcher.stop()

    async def test_official_path_orders_reference_docs_first_then_legal(self):
        ref_doc = {"url": "https://reference.local/doc-1", "label": "Briefing", "text": "Reference text on thresholds.", "reference": True}
        library_doc = {"url": "https://commonslibrary.parliament.uk/x", "label": "Library", "text": "Library text."}
        editor = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                       return_value=cite("supported", (LEGAL_URL, QUOTE)))
        patches = self.official(editor, legal=[legal_item()], ref_docs=[ref_doc], library_docs=[library_doc])
        result = await self.run_patched(patches, lambda: investigate(None, None, {"id": "c_l1", "session": "2024-06-01-x", "quote": "Section 86"},
                                                                     {"text": "turn text"}, retriever="official"))
        self.assertEqual(result.status, "supported")
        self.assertEqual(result.sources[0].provision, "s. 86")
        sent = json.loads(self.mocks[-1].await_args.args[1])["sources"]
        self.assertEqual([source["url"] for source in sent], [ref_doc["url"], library_doc["url"], LEGAL_URL])
        self.assertEqual(self.mocks[5].await_args.kwargs["turn"], "turn text")
        self.assertIs(self.mocks[5].await_args.kwargs["pack"], UK)

    async def test_legal_quote_repair_runs_once_for_legal_citations(self):
        bad = cite("supported", (LEGAL_URL, "OFCOM must consult on the threshold"))
        editor = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                       side_effect=[bad, cite("supported", (LEGAL_URL, QUOTE))])
        patches = self.official(editor, legal=[legal_item()])
        result = await self.run_patched(patches, lambda: investigate(None, None, {"id": "c_l2", "session": "2024-06-01-x"}, None, retriever="official"))
        self.assertEqual(result.status, "supported")
        calls = self.mocks[-1].await_args_list
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].args[1].endswith(worker.QUOTE_REPAIR_NOTE))

    async def test_quick_path_includes_legal_evidence(self):
        editor = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock, return_value=cite("context", (LEGAL_URL, QUOTE)))
        patches = self.official(editor, legal=[legal_item()])
        result = await self.run_patched(patches, lambda: investigate(None, None, {"id": "c_l3", "session": "2024-06-01-x"}, None,
                                                                     retriever="official", quick=True))
        self.assertEqual(result.status, "context")
        self.assertIn(LEGAL_URL, self.mocks[-1].await_args.args[1])

    async def test_web_path_keeps_whole_legal_provisions(self):
        long_text = LEGAL_TEXT + "\n" + "\n".join(f"({index}) filler subsection text." for index in range(3, 60))
        editor = patch("despatch.factcheck.worker.run_deep_editor", new_callable=AsyncMock, return_value=cite("context", (LEGAL_URL, QUOTE)))
        patches = [
            patch("despatch.factcheck.worker.deep_search", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[legal_item(text=long_text)]),
            editor,
        ]
        result = await self.run_patched(patches, lambda: investigate(None, None, {"id": "c_l4", "session": "2024-06-01-x"}, None, retriever="web"))
        self.assertEqual(result.status, "context")
        sent = json.loads(self.mocks[-1].await_args.args[1])["sources"]
        self.assertEqual(sent[0]["text"], long_text)  # never windowed into "[...]" excerpts

    async def test_legal_lookup_failure_never_breaks_the_claim(self):
        editor = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                       return_value=cite("supported", (OTHER["url"], "threshold consultation closed in May")))
        patches = self.official(editor, library_docs=[OTHER])
        patches[5] = patch("despatch.factcheck.statute._legal_evidence", new_callable=AsyncMock, side_effect=RuntimeError("bug"))
        result = await self.run_patched(patches, lambda: investigate(None, None, {"id": "c_l5", "session": "2024-06-01-x"}, None, retriever="official"))
        self.assertEqual(result.status, "supported")

    async def test_spanish_pack_adds_boe_provisions_without_refetching(self):
        from despatch.factcheck.packs import ES
        boe_url = "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a1-10"
        boe_text = "Artículo 18. Declaración de zonas de mercado residencial tensionado.\n1. Las Administraciones competentes podrán declarar zonas."
        item = {**legal_item(url=boe_url, text=boe_text), "publisher": "Boletín Oficial del Estado"}
        mistral = MagicMock()
        mistral.beta.conversations.start_async = AsyncMock(side_effect=RuntimeError("offline"))
        editor = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                       return_value=cite("supported", (boe_url, "Las Administraciones competentes podrán declarar zonas")))
        patches = [
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[item]),
            patch("despatch.factcheck.worker.fetch_cached", new_callable=AsyncMock, return_value=None),
            editor,
        ]
        claim = {"id": "c_l6", "session": "s", "source_lang": "es", "quote": "El artículo 18 de la Ley 12/2023"}
        result = await self.run_patched(patches, lambda: check_pack_claim(None, mistral, claim, {"text": "turno"}, AsyncMock(), pack=ES))
        self.assertEqual(result.status, "supported")
        self.assertEqual(result.sources[0].legal_kind, "statute")
        self.assertEqual(self.mocks[1].await_args.kwargs["turn"], "turno")
        self.assertTrue(all(call.args[1]["url"] != boe_url for call in self.mocks[2].await_args_list))

    async def test_uk_pack_path_never_calls_the_spanish_connector(self):
        from despatch.factcheck.packs import RU
        mistral = MagicMock()
        mistral.beta.conversations.start_async = AsyncMock(side_effect=RuntimeError("offline"))
        legal = patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[])
        patches = [patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]), legal]
        await self.run_patched(patches, lambda: check_pack_claim(None, mistral, {"id": "c_l7", "session": "s"}, None, AsyncMock(), pack=RU))
        self.mocks[1].assert_not_awaited()



class LegalDemotionTests(unittest.TestCase):
    """Caveated legal text never backs decisive prose: status AND both prose fields become neutral, in every language."""

    def test_caveated_legal_sources_alone_demote_with_neutral_copy(self):
        caveats = [{"legal_status": "prospective"}, {"legal_status": "repealed"}, {"legal_status": "vacatio"},
                   {"unapplied_effects": True}, {"retrospective_effect": True}, {"context_only": True}]
        for caveat in caveats:
            for status in ("supported", "contradicted", "misleading"):
                with self.subTest(caveat=caveat, status=status):
                    result = guard_verdict(cite(status, (LEGAL_URL, QUOTE)), [legal_item(**caveat)])
                    self.assertEqual(result.status, "context")
                    self.assertEqual(result.summary, worker.check_message("legal_context", "en"))
                    self.assertEqual(result.conclusion, worker.check_message("legal_context_conclusion", "en"))
                    self.assertNotIn("S", (result.summary, result.conclusion))  # the draft prose never survives
                    self.assertEqual(result.sources[0].provision, "s. 86")

    def test_neutral_copy_follows_the_editor_language(self):
        for lang in ("es", "ru", "zh"):
            with self.subTest(lang=lang):
                result = guard_verdict(cite("contradicted", (LEGAL_URL, QUOTE)), [legal_item(legal_status="repealed")],
                                       language=lang)
                self.assertEqual((result.summary, result.conclusion),
                                 (worker.check_message("legal_context", lang), worker.check_message("legal_context_conclusion", lang)))
                self.assertNotEqual(result.summary, worker.check_message("legal_context", "en"))
                self.assertEqual(worker.fixed_check_translation(result.summary, lang, "en"),
                                 worker.check_message("legal_context", "en"))

    def test_snippet_only_page_beside_caveated_legal_text_still_demotes(self):
        snippet = {**OTHER, "snippet_only": True}
        result = guard_verdict(cite("supported", (LEGAL_URL, QUOTE), (OTHER["url"], "threshold consultation closed in May")),
                               [legal_item(legal_status="prospective"), snippet])
        self.assertEqual(result.status, "context")
        self.assertEqual(result.summary, worker.check_message("legal_context", "en"))
        self.assertEqual(len(result.sources), 2)

    def test_a_full_text_eligible_source_keeps_the_verdict(self):
        result = guard_verdict(cite("supported", (LEGAL_URL, QUOTE), (OTHER["url"], "threshold consultation closed in May")),
                               [legal_item(legal_status="prospective"), OTHER])
        self.assertEqual((result.status, result.summary), ("supported", "S"))
        in_force = guard_verdict(cite("supported", (LEGAL_URL, QUOTE)), [legal_item(vacatio_gap=True)])
        self.assertEqual(in_force.status, "supported")  # old wording still in force during a vacatio gap

    def test_snippet_only_without_legal_caveats_keeps_the_existing_policy(self):
        result = guard_verdict(cite("supported", (OTHER["url"], "threshold consultation closed in May")),
                               [{**OTHER, "snippet_only": True}])
        self.assertEqual((result.status, result.summary), ("context", "S"))

    def test_wire_keeps_source_type_publisher_and_drops_the_internal_dict(self):
        check: dict = {}
        worker.apply_verdict(check, guard_verdict(cite("supported", (LEGAL_URL, QUOTE)), [legal_item()]), final=True)
        source = check["sources"][0]
        self.assertEqual((source["source_type"], source["publisher"], source["legal_kind"]), ("official", "legislation.gov.uk", "statute"))
        self.assertNotIn("legal", source)
        for key in ("pinpoint_span", "pinpoint", "excluded_children"):
            self.assertNotIn(key, json.dumps(check))


class LegalStageTests(unittest.IsolatedAsyncioTestCase):
    """Legal evidence through the real worker stages: payload order, repair, variants and task cleanup."""

    def setUp(self):
        for patcher in (patch("despatch.factcheck.exa.enabled", return_value=False),
                        patch.object(worker, "DEEP_FALLBACK", False),
                        patch.object(worker, "all_sessions", return_value={}),
                        patch.object(worker, "check_revisions", RevisionTracker()),
                        patch.dict(worker.prechecked, {}, clear=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def hub_transport(hub: Hub, posted: list) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json=hub.state(request.url.params["session"]))
            event = json.loads(request.content)
            hub.publish([event])
            posted.append(event)
            return httpx.Response(200, json={"seq": [hub.seq]})
        return httpx.MockTransport(handle)

    async def run_process(self, retriever: str, patches: list) -> list[dict]:
        session = "2024-06-01-legal"
        claim = {"type": "claim", "id": "c_ls", "session": session, "checkable": True,
                 "quote": "Section 86 of the Online Safety Act 2023 requires a consultation"}
        hub = Hub()
        hub.publish([claim])
        posted: list[dict] = []
        for patcher in patches:
            patcher.start()
        try:
            with patch.object(worker, "RETRIEVER", retriever):
                async with httpx.AsyncClient(transport=self.hub_transport(hub, posted)) as client:
                    await process(client, MagicMock(), claim, asyncio.Semaphore(1))
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        return posted

    async def test_deep_path_repairs_a_legal_quote_and_publishes_the_provision(self):
        bad = cite("supported", (LEGAL_URL, "OFCOM must consult on the threshold"))
        good = cite("supported", (LEGAL_URL, QUOTE))
        reviewer = MagicMock()
        reviewer.run = AsyncMock(return_value=MagicMock(output=good))
        deep = AsyncMock(side_effect=[bad, good])
        patches = [
            patch("despatch.factcheck.worker.deep_search", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[legal_item()]),
            patch("despatch.factcheck.worker.agents.Agent", return_value=reviewer),
            patch("despatch.factcheck.worker.run_deep_editor", deep),
        ]
        posted = await self.run_process("web", patches)
        final = posted[-1]
        self.assertTrue(final["final"])
        self.assertEqual(final["status"], "supported")
        self.assertEqual(final["sources"][0]["provision"], "s. 86")
        self.assertNotIn("legal", final["sources"][0])
        self.assertEqual(deep.await_count, 2)
        self.assertTrue(deep.await_args_list[1].args[1].endswith(worker.QUOTE_REPAIR_NOTE))
        self.assertEqual(reviewer.run.await_count, 1)

    async def test_official_stages_repair_the_legal_quote_in_stage_2(self):
        good = cite("supported", (LEGAL_URL, QUOTE))
        bad = cite("supported", (LEGAL_URL, "OFCOM must consult on the threshold"))
        primary = AsyncMock(side_effect=[bad, good])
        patches = [
            patch("despatch.factcheck.worker.gov_search", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.library.divisions", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.parliament_votes", new_callable=AsyncMock, return_value=None),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[legal_item()]),
            patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock, return_value=cite("context", (LEGAL_URL, QUOTE))),
            patch("despatch.factcheck.worker.run_primary_editor", primary),
        ]
        posted = await self.run_process("official", patches)
        self.assertEqual([event["status"] for event in posted if event.get("type") == "check"][-2:], ["context", "supported"])
        self.assertEqual(posted[-1]["sources"][0]["provision"], "s. 86")
        self.assertEqual(primary.await_count, 2)
        self.assertTrue(primary.await_args_list[1].args[1].endswith(worker.QUOTE_REPAIR_NOTE))

    async def test_deep_editor_repair_runs_once_and_reference_docs_lead_the_payload(self):
        ref_doc = {"url": "https://reference.local/doc-1", "label": "Briefing", "text": "Reference text on thresholds.", "reference": True}
        bad = cite("supported", (LEGAL_URL, "OFCOM must consult on the threshold"))
        deep = AsyncMock(side_effect=[bad, cite("context", (LEGAL_URL, QUOTE))])
        with patch("despatch.factcheck.worker.deep_search", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[ref_doc]), \
             patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[legal_item()]), \
             patch("despatch.factcheck.worker.run_deep_editor", deep):
            result = await investigate(None, None, {"id": "c_lw", "session": "2024-06-01-x"}, None, retriever="web")
        self.assertEqual(result.status, "context")
        self.assertEqual(deep.await_count, 2)
        sent = json.loads(deep.await_args_list[0].args[1])["sources"]
        self.assertEqual([source["url"] for source in sent], [ref_doc["url"], LEGAL_URL])
        self.assertTrue(deep.await_args_list[1].args[1].endswith(worker.QUOTE_REPAIR_NOTE))

    async def test_current_text_of_the_resolved_act_never_sits_beside_the_point_in_time_provision(self):
        current = {"url": "https://www.legislation.gov.uk/ukpga/2023/50/section/86", "label": "OSA s.86 (current)", "text": "Today's text."}
        unrelated = {"url": "https://www.legislation.gov.uk/ukpga/2010/15/section/1", "label": "EqA s.1", "text": "Other Act."}

        async def legal(*args, resolved=None, **kwargs):
            resolved.update({("uk", "ukpga/2023/50"), ("admitted", "uk", "ukpga/2023/50")})
            return [legal_item()]

        editor = AsyncMock(return_value=cite("supported", (LEGAL_URL, QUOTE)))
        with patch("despatch.factcheck.worker.gov_search", new_callable=AsyncMock, return_value=[current, unrelated]), \
             patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.library.divisions", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.parliament_votes", new_callable=AsyncMock, return_value=None), \
             patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.statute.legal_evidence", legal), \
             patch("despatch.factcheck.worker.run_primary_editor", editor):
            await investigate(None, None, {"id": "c_lv", "session": "2024-06-01-x"}, None, retriever="official")
        urls = [source["url"] for source in json.loads(editor.await_args.args[1])["sources"]]
        self.assertIn(LEGAL_URL, urls)
        self.assertIn(unrelated["url"], urls)
        self.assertNotIn(current["url"], urls)

    async def test_spanish_consolidated_text_of_the_resolved_norm_is_dropped(self):
        import dataclasses
        from despatch.factcheck.packs import ES
        boe_url = "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a1-10"
        boe_text = "Artículo 18. Declaración de zonas.\n1. Las Administraciones competentes podrán declarar zonas."
        item = {**legal_item(url=boe_url, text=boe_text), "publisher": "Boletín Oficial del Estado"}
        consolidated = {"url": "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203", "label": "Ley 12/2023", "text": "Texto de hoy."}
        unrelated = {"url": "https://www.boe.es/buscar/act.php?id=BOE-A-2015-11430", "label": "ET", "text": "Otra norma."}

        async def legal(*args, resolved=None, **kwargs):
            resolved.update({("es", "ley", "12/2023"), ("es_id", "BOE-A-2023-12203")})
            return [item]

        mistral = MagicMock()
        mistral.beta.conversations.start_async = AsyncMock(side_effect=RuntimeError("offline"))
        editor = AsyncMock(return_value=cite("context", (boe_url, "Las Administraciones competentes podrán declarar zonas")))
        with patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.statute.legal_evidence", legal), \
             patch("despatch.factcheck.worker.fetch_cached", new_callable=AsyncMock, return_value=None), \
             patch("despatch.factcheck.worker.run_fast_editor", editor):
            pack = dataclasses.replace(ES, documents_fn=lambda claim, cutoff: [consolidated, unrelated])
            await check_pack_claim(None, mistral, {"id": "c_le", "session": "2024-06-01-es", "source_lang": "es"}, None,
                                   AsyncMock(), pack=pack)
        urls = [source["url"] for source in json.loads(editor.await_args.args[1])["sources"]]
        self.assertEqual(urls, [boe_url, unrelated["url"]])

    async def test_uk_and_es_legal_lookups_are_drained_on_cancellation_and_errors(self):
        from despatch.factcheck.packs import ES
        lookups: list[str] = []

        async def legal(*args, **kwargs):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                lookups.append("cancelled")
                raise
            return []

        async def hang(*args, **kwargs):
            await asyncio.sleep(30)

        with patch("despatch.factcheck.worker.statute.legal_evidence", legal), \
             patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.gov_search", hang), \
             patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.library.divisions", new_callable=AsyncMock, return_value=[]), \
             patch("despatch.factcheck.worker.parliament_votes", new_callable=AsyncMock, return_value=None):
            task = asyncio.create_task(investigate(None, None, {"id": "c_lc", "session": "2024-06-01-x"}, None, retriever="official"))
            await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(lookups, ["cancelled"])

            async def exa_down(*args, **kwargs):
                await asyncio.sleep(0.05)  # the legal lookup is already running when discovery fails
                raise RuntimeError("exa down")

            mistral = MagicMock()
            with patch("despatch.factcheck.worker.exa.enabled", return_value=True), \
                 patch("despatch.factcheck.worker.exa.pack_search", exa_down):
                with self.assertRaises(RuntimeError):
                    await check_pack_claim(None, mistral, {"id": "c_lc2", "session": "2024-06-01-es"}, None, AsyncMock(), pack=ES)
            self.assertEqual(lookups, ["cancelled", "cancelled"])
        leftovers = [other for other in asyncio.all_tasks() if other is not asyncio.current_task()]
        self.assertEqual(leftovers, [])

if __name__ == "__main__":
    unittest.main()
