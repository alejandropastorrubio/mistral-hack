"""PR 4: selective sceptical second reader (plan 3.1-3.5, 4.5). Every model call is mocked; no network."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from despatch.factcheck import benchmark, second_reader, worker
from despatch.factcheck.asof import AsOf
from despatch.factcheck.messages import check_message, fixed_check_translation, is_check_message
from despatch.factcheck.packs import ES, UK
from despatch.factcheck.second_reader import (
    LegalReview,
    PATHS,
    SkepticReply,
    build_bundle,
    clamp_transition,
    second_read,
    should_second_read,
    triggers,
)
from despatch.factcheck.statute.cite import CitationRef
from despatch.factcheck.worker import EditorSource, Verdict, guard_verdict, process
from despatch.hub.store import Hub
from despatch.live.sessions import SessionConfig
from despatch.translate.schema import RevisionTracker, compute_source_hash

LEGAL_URL = "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-06-01#section-86"
LEGAL_TEXT = ("86 Threshold figure\n(1) OFCOM must carry out a consultation to inform the setting of the threshold "
              "figure for the purposes of section 85.\n(2) The threshold figure is to be set by regulations, subject "
              "to section 87.\n(3) The regulations may make different provision for different services.")
QUOTE = "OFCOM must carry out a consultation to inform the setting of the threshold figure"
QUOTE_2 = "The threshold figure is to be set by regulations"
WEB = {"url": "https://www.gov.uk/osa", "label": "GOV.UK", "text": "The Online Safety Act threshold consultation closed in May."}
WEB_QUOTE = "threshold consultation closed in May"
DRAFT_SUMMARY = "DRAFT-SUMMARY the minister misquoted the Act"
DRAFT_CONCLUSION = "DRAFT-CONCLUSION the Act requires no consultation"
REVIEWER_SUMMARY = "REVIEWER-SUMMARY the Act plainly requires consultation"
REVIEWER_CONCLUSION = "REVIEWER-CONCLUSION consultation is required"
SITTING = "2024-06-01"
AS_OF = AsOf(SITTING, False, "date")


def legal_item(url=LEGAL_URL, text=LEGAL_TEXT, **legal):
    return {"url": url, "label": "Online Safety Act 2023, s. 86 (as at 2024-06-01)", "text": text,
            "publisher": "legislation.gov.uk", "date": "2024-01-10", "source_type": "official",
            "legal": {"jurisdiction": "uk", "instrument": "act", "instrument_key": "ukpga/2023/50", "provision": "s. 86",
                      "ref": "section/86", "as_of": SITTING, "legal_kind": "statute", "legal_status": "in_force",
                      "valid_from": "2024-01-10", "valid_to": None, "version": "point_in_time",
                      "unapplied_effects": False, "retrospective_effect": False, "context_only": False,
                      "as_passed": False, **legal}}


def cite(status, *urls_and_quotes, summary=DRAFT_SUMMARY, conclusion=DRAFT_CONCLUSION):
    return Verdict(status=status, summary=summary, conclusion=conclusion,
                   sources=[EditorSource(label="model label", url=url, quote=quote) for url, quote in urls_and_quotes])


def draft(status="contradicted", evidence=None, *pairs):
    evidence = evidence if evidence is not None else [legal_item(), WEB]
    return guard_verdict(cite(status, *(pairs or ((LEGAL_URL, QUOTE),))), evidence), evidence


def reply(decision="uphold", status="contradicted", sources=((LEGAL_URL, QUOTE),), checks=(1, 7),
          summary=REVIEWER_SUMMARY, conclusion=REVIEWER_CONCLUSION):
    return json.dumps({"decision": decision, "status": status, "checks_failed": list(checks), "summary": summary,
                       "conclusion": conclusion, "sources": [{"label": "x", "url": url, "quote": quote}
                                                             for url, quote in sources]})


def model_response(content: str, prompt_tokens=1200, completion_tokens=150):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                           usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens))


def mistral_with(*contents, side_effect=None):
    mistral = MagicMock()
    if side_effect is None:
        side_effect = [model_response(content) for content in contents]
    mistral.chat.complete_async = AsyncMock(side_effect=side_effect)
    mistral.beta.conversations.start_async = AsyncMock(side_effect=RuntimeError("offline"))
    return mistral


def prose(verdict) -> str:
    return json.dumps(verdict.model_dump(), ensure_ascii=False)


SEVERITY = {"contradicted": 3, "misleading": 2, "context": 1, "unverified": 0, "supported": -1}
STATUSES = ("supported", "contradicted", "misleading", "context", "unverified")


class TriggerTests(unittest.TestCase):
    def test_trigger_needs_a_surviving_source_whose_evidence_item_is_legal(self):
        contradicted, evidence = draft()
        self.assertTrue(triggers(contradicted, evidence))
        misleading, _ = draft("misleading")
        self.assertTrue(triggers(misleading, evidence))
        for status in ("supported", "context"):
            verdict, _ = draft(status)
            self.assertFalse(triggers(verdict, evidence), status)
        unverified = guard_verdict(cite("contradicted", (LEGAL_URL, "an invented passage of statute")), evidence)
        self.assertEqual(unverified.status, "unverified")
        self.assertFalse(triggers(unverified, evidence))
        non_legal, _ = draft("contradicted", None, (WEB["url"], WEB_QUOTE))
        self.assertFalse(triggers(non_legal, evidence))

    def test_model_only_legal_claims_never_trigger(self):
        # A source dressed up with legal metadata but whose evidence item carries none.
        fake = Verdict(status="contradicted", summary="S", sources=[worker.Source(
            url=WEB["url"], label="x", quote=WEB_QUOTE, legal_kind="statute", legal={"legal_kind": "statute"})])
        self.assertFalse(triggers(fake, [WEB]))
        unknown = Verdict(status="contradicted", summary="S", sources=[EditorSource(url=LEGAL_URL, label="x", quote=QUOTE)])
        self.assertFalse(triggers(unknown, [WEB]))

    def test_disable_flag(self):
        contradicted, evidence = draft()
        with patch.object(second_reader, "ENABLED", False):
            self.assertFalse(should_second_read(contradicted, evidence))
        self.assertTrue(should_second_read(contradicted, evidence))


class ClampTests(unittest.TestCase):
    def test_allowed_transitions(self):
        cases = {
            ("contradicted", "uphold", "contradicted"): ("contradicted", False),
            ("contradicted", "soften", "misleading"): ("misleading", False),
            ("contradicted", "soften", "context"): ("context", False),
            ("misleading", "uphold", "misleading"): ("misleading", False),
            ("misleading", "soften", "context"): ("context", False),
            ("contradicted", "reject", "unverified"): ("context", False),
            ("contradicted", "soften", "contradicted"): ("misleading", True),
            ("misleading", "soften", "misleading"): ("context", True),
            ("contradicted", "uphold", "misleading"): ("misleading", True),
            ("contradicted", "uphold", "supported"): ("context", True),
            ("misleading", "uphold", "contradicted"): ("context", True),
            ("contradicted", "soften", "supported"): ("context", True),
        }
        for (draft_status, decision, status), expected in cases.items():
            with self.subTest(draft=draft_status, decision=decision, status=status):
                self.assertEqual(clamp_transition(draft_status, decision, status), expected)

    def test_the_clamp_never_upgrades(self):
        for draft_status in ("contradicted", "misleading"):
            for decision in ("uphold", "soften", "reject"):
                for status in STATUSES:
                    final, _ = clamp_transition(draft_status, decision, status)
                    self.assertIn(final, {"contradicted", "misleading", "context"})
                    self.assertLessEqual(SEVERITY[final], SEVERITY[draft_status])
                    self.assertGreaterEqual(SEVERITY[final], SEVERITY["context"])


class SecondReadTests(unittest.IsolatedAsyncioTestCase):
    async def read(self, mistral, verdict=None, evidence=None, path="live", pack=UK, language=None, client=None):
        if verdict is None:
            verdict, evidence = draft()
        claim = {"id": "c_sr", "session": "2024-06-01-x", "quote": "The Act requires no consultation"}
        return await second_read(client, mistral, claim, {"text": "turn"}, verdict, evidence, path=path, pack=pack,
                                 language=language, as_of=AS_OF)

    def assert_neutral(self, verdict):
        text = prose(verdict)
        for marker in ("DRAFT-SUMMARY", "DRAFT-CONCLUSION", "REVIEWER-SUMMARY", "REVIEWER-CONCLUSION"):
            self.assertNotIn(marker, text)

    async def test_uphold_keeps_reviewer_wording_after_the_guard(self):
        mistral = mistral_with(reply())
        result = await self.read(mistral)
        self.assertEqual((result.outcome, result.review, result.verdict.status), ("uphold", "second_read", "contradicted"))
        self.assertEqual(result.checks, [1, 7])
        self.assertEqual(result.verdict.summary, REVIEWER_SUMMARY)
        self.assertEqual(result.verdict.sources[0].provision, "s. 86")
        self.assertEqual((result.prompt_tokens, result.completion_tokens), (1200, 150))
        self.assertNotIn("DRAFT", prose(result.verdict))

    async def test_soften_to_misleading_uses_neutral_copy_and_a_guarded_quote(self):
        result = await self.read(mistral_with(reply("soften", "misleading")))
        verdict = result.verdict
        self.assertEqual((result.outcome, verdict.status), ("soften", "misleading"))
        self.assertEqual(verdict.summary, check_message("legal_softened"))
        self.assertTrue(verdict.conclusion.startswith("s. 86: “OFCOM must carry out"))
        self.assert_neutral(verdict)

    async def test_soften_and_reject_to_context_keep_only_legal_sources(self):
        contradicted, evidence = draft("contradicted", None, (LEGAL_URL, QUOTE), (WEB["url"], WEB_QUOTE))
        self.assertEqual(len(contradicted.sources), 2)
        for decision in ("soften", "reject"):
            with self.subTest(decision=decision):
                result = await self.read(mistral_with(reply(decision, "context")), contradicted, evidence)
                self.assertEqual(result.verdict.status, "context")
                self.assertEqual(result.verdict.summary, check_message("legal_review_context"))
                self.assertEqual([source.url for source in result.verdict.sources], [LEGAL_URL])
                self.assert_neutral(result.verdict)

    async def test_timeout_error_and_invalid_output_fail_closed_to_context(self):
        async def slow(**_):
            await asyncio.sleep(5)

        class SDKTimeoutError(Exception):
            pass

        cases = {
            "timeout": mistral_with(side_effect=slow),
            "invalid": mistral_with("not json at all"),
            "error": mistral_with(side_effect=RuntimeError("boom")),
        }
        schema_violation = mistral_with(json.dumps({"decision": "overrule", "status": "supported", "summary": "x"}))
        sdk_timeout = mistral_with(side_effect=SDKTimeoutError("read timeout"))
        live = PATHS["live"]
        with patch.dict(PATHS, {"live": second_reader.PathBudget(0.05, live.bundle_chars, live.turn_chars,
                                                                 live.provision_chars, False, live.max_tokens, False)}):
            for outcome, mistral in [*cases.items(), ("invalid", schema_violation), ("timeout", sdk_timeout)]:
                with self.subTest(outcome=outcome):
                    result = await self.read(mistral)
                    self.assertEqual(result.outcome, outcome)
                    self.assertEqual(result.review, "second_read_timeout")
                    self.assertEqual(result.verdict.status, "context")
                    self.assertEqual(result.verdict.summary, check_message("legal_unconfirmed"))
                    self.assertEqual([source.url for source in result.verdict.sources], [LEGAL_URL])
                    self.assertEqual(result.checks, [])
                    self.assert_neutral(result.verdict)
                    self.assertLess(result.latency_s, 1.0)

    async def test_an_invented_reviewer_quote_is_dropped_by_the_final_guard(self):
        invented = reply(sources=((LEGAL_URL, "OFCOM may never consult anyone about thresholds"),))
        result = await self.read(mistral_with(invented))
        self.assertEqual((result.outcome, result.verdict.status), ("guard_failed", "context"))
        self.assertEqual(result.verdict.summary, check_message("legal_unconfirmed"))
        self.assert_neutral(result.verdict)
        mixed = reply(sources=((LEGAL_URL, "OFCOM may never consult anyone"), (LEGAL_URL, QUOTE_2)))
        upheld = await self.read(mistral_with(mixed))
        self.assertEqual(upheld.verdict.status, "contradicted")
        self.assertEqual([source.quote for source in upheld.verdict.sources], [QUOTE_2])

    async def test_uphold_citing_only_non_legal_evidence_fails_the_official_check(self):
        result = await self.read(mistral_with(reply(sources=((WEB["url"], WEB_QUOTE),))))
        self.assertEqual(result.verdict.status, "context")
        self.assertEqual([source.url for source in result.verdict.sources], [LEGAL_URL])
        self.assert_neutral(result.verdict)

    async def test_retrospective_or_untrusted_legal_sources_never_stay_decisive(self):
        retro = legal_item(retrospective_effect=True)
        # The draft guard itself refuses decisive retrospective-only text, so build the draft by hand.
        source = worker.Source(url=LEGAL_URL, label=retro["label"], quote=QUOTE, provision="s. 86", legal=retro["legal"])
        contradicted = Verdict(status="contradicted", summary=DRAFT_SUMMARY, conclusion=DRAFT_CONCLUSION, sources=[source])
        result = await self.read(mistral_with(reply()), contradicted, [retro])
        self.assertEqual(result.verdict.status, "context")
        self.assert_neutral(result.verdict)
        untrusted_url = "https://legislation.example.org/ukpga/2023/50/section/86"
        untrusted = legal_item(url=untrusted_url)
        source = worker.Source(url=untrusted_url, label="x", quote=QUOTE, legal=untrusted["legal"])
        contradicted = Verdict(status="contradicted", summary=DRAFT_SUMMARY, conclusion=DRAFT_CONCLUSION, sources=[source])
        missing = await self.read(mistral_with(reply(sources=((untrusted_url, QUOTE),))), contradicted, [untrusted])
        self.assertEqual(missing.verdict.status, "unverified")
        self.assertEqual(missing.verdict.sources, [])
        self.assertEqual(missing.verdict.summary, check_message("no_verdict_quote"))
        self.assert_neutral(missing.verdict)

    async def test_wording_follows_the_editor_language(self):
        boe_url = "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a18"
        text = "Artículo 18\n1. Las Administraciones competentes podrán declarar zonas de mercado residencial tensionado."
        item = {"url": boe_url, "label": "Ley 12/2023, art. 18 (texto vigente a 2024-06-01)", "text": text,
                "source_type": "official", "legal": {"jurisdiction": "es", "instrument": "ley", "legal_kind": "statute_es",
                                                     "instrument_key": "BOE-A-2023-12203", "provision": "art. 18",
                                                     "ref": "a18", "as_of": SITTING, "legal_status": "in_force"}}
        verdict = guard_verdict(cite("contradicted", (boe_url, "Las Administraciones competentes podrán declarar zonas")),
                                [item], pack=ES, language="es")
        with patch.object(second_reader, "neighbour_context", new=AsyncMock(return_value=[])):
            result = await self.read(mistral_with(reply("reject", "context")), verdict, [item], path="pack", pack=ES,
                                     language="es")
        self.assertEqual(result.verdict.summary, check_message("legal_review_context", "es"))
        self.assertTrue(result.verdict.conclusion.startswith("art. 18: “Las Administraciones"))

    async def test_per_path_model_token_and_time_budgets(self):
        self.assertEqual([(PATHS[path].timeout_s, PATHS[path].bundle_chars, PATHS[path].max_tokens, PATHS[path].neighbours)
                          for path in ("live", "pack", "deep")],
                         [(3.5, 10_000, 400, False), (12.0, 30_000, 400, True), (45.0, 30_000, 600, True)])
        # Only the deep path reasons: an SDK `ReasoningEffort` value, with its own allowance beyond the 600-token answer.
        self.assertEqual((PATHS["live"].reasoning_effort, PATHS["pack"].reasoning_effort), (None, None))
        self.assertEqual(PATHS["deep"].reasoning_effort, "low")
        self.assertIn(PATHS["deep"].reasoning_effort, second_reader.REASONING_EFFORTS)
        self.assertEqual(PATHS["deep"].request_tokens, 600 + PATHS["deep"].reasoning_tokens)
        self.assertGreater(PATHS["deep"].reasoning_tokens, 0)
        self.assertEqual((PATHS["live"].request_tokens, PATHS["pack"].request_tokens), (400, 400))
        for path, model in (("live", second_reader.SKEPTIC_MODEL), ("pack", second_reader.SKEPTIC_MODEL),
                            ("deep", worker.REVIEW_MODEL)):
            with self.subTest(path=path):
                mistral = mistral_with(reply())
                with patch.object(second_reader, "neighbour_context", new=AsyncMock(return_value=[])) as neighbours:
                    result = await self.read(mistral, path=path)
                kwargs = mistral.chat.complete_async.await_args.kwargs
                self.assertEqual((kwargs["model"], kwargs["max_tokens"], kwargs["temperature"]),
                                 (model, PATHS[path].request_tokens, 0))
                if path == "deep":
                    self.assertEqual(kwargs["reasoning_effort"], "low")
                else:
                    self.assertNotIn("reasoning_effort", kwargs)  # the small model keeps short, plain replies
                self.assertLessEqual(kwargs["timeout_ms"], PATHS[path].timeout_s * 1000)
                self.assertLessEqual(len(kwargs["messages"][1]["content"]), PATHS[path].bundle_chars)
                self.assertEqual(neighbours.await_count, 0 if path == "live" else 1)
                self.assertEqual(result.model, model)
        self.assertEqual(second_reader.SKEPTIC_MODEL, "mistral-small-2603")

    async def test_the_budget_covers_neighbour_lookup_and_model_call_together(self):
        async def slow_neighbours(*_args, **_kwargs):
            await asyncio.sleep(5)
            return []

        pack = PATHS["pack"]
        mistral = mistral_with(reply())
        with patch.dict(PATHS, {"pack": second_reader.PathBudget(0.1, pack.bundle_chars, pack.turn_chars,
                                                                 pack.provision_chars, True, pack.max_tokens, False)}), \
             patch.object(second_reader, "neighbour_context", new=slow_neighbours):
            result = await self.read(mistral, path="pack")
        self.assertEqual(result.outcome, "timeout")
        mistral.chat.complete_async.assert_not_awaited()
        self.assertEqual(result.verdict.status, "context")

    async def test_cancellation_propagates_and_publishes_nothing(self):
        started = asyncio.Event()

        async def blocked(**_):
            started.set()
            await asyncio.sleep(60)

        task = asyncio.create_task(self.read(mistral_with(side_effect=blocked)))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_telemetry_line_is_machine_readable_and_text_free(self):
        with self.assertLogs("despatch.factcheck.second_reader", "INFO") as logs:
            await self.read(mistral_with(reply("soften", "misleading")))
        lines = [line for line in logs.output if "SECOND_READ " in line]
        self.assertEqual(len(lines), 1)
        event = benchmark.parse_telemetry(lines[0])
        self.assertEqual((event["marker"], event["path"], event["outcome"], event["status"], event["trigger"]),
                         ("SECOND_READ", "live", "soften", "misleading", "contradicted"))
        for key in ("latency_s", "prompt_tokens", "completion_tokens", "bundle_chars", "timeout", "model"):
            self.assertIn(key, event)
        self.assertNotIn("OFCOM", lines[0])
        self.assertNotIn("REVIEWER", lines[0])


class BundleTests(unittest.TestCase):
    def test_bundles_stay_under_the_path_caps_and_shrink_low_priorities_first(self):
        big_text = "\n".join(f"({index}) " + "statutory wording " * 30 for index in range(1, 120))
        item = legal_item(text=big_text + "\n(120) " + QUOTE + " in full.", pinpoint_span=[len(big_text) + 1, len(big_text) + 90])
        others = [{"url": f"https://www.gov.uk/doc-{index}", "label": "Doc", "text": "background " * 2000}
                  for index in range(4)]
        verdict = guard_verdict(cite("contradicted", (LEGAL_URL, QUOTE),
                                     *((other["url"], "background background background") for other in others[:2])),
                                [item, *others])
        neighbours = [{**legal_item(url=f"{LEGAL_URL}-n{index}", text="(1) “service” means a thing. " * 400),
                       "neighbour": "interpretation"} for index in range(3)]
        claim = {"speaker": "MP", "argument": "a" * 5000, "quote": "q" * 5000, "numbers": ["1"] * 50}
        turn = {"text": "turn words " * 5000}
        for path in ("live", "pack", "deep"):
            with self.subTest(path=path):
                bundle = build_bundle(claim, turn, verdict, [item, *others], neighbours, path=path, sitting=SITTING)
                size = len(json.dumps(bundle, ensure_ascii=False))
                self.assertLessEqual(size, PATHS[path].bundle_chars)
                self.assertTrue(bundle["legal_provisions"])
                self.assertIn(QUOTE, bundle["legal_provisions"][0]["text"])  # centred on the cited pinpoint
                self.assertTrue(bundle["legal_provisions"][0]["text"].lstrip().startswith("("))  # markers kept
                self.assertLessEqual(len(bundle["neighbouring_context"]), 2)
                self.assertLessEqual(len(bundle["turn_excerpt"]), PATHS[path].turn_chars)
                if path == "live":
                    self.assertEqual(bundle["neighbouring_context"], [])
                    self.assertLessEqual(len(bundle["legal_provisions"][0]["text"]), 6_000)
                for neighbour in bundle["neighbouring_context"]:
                    self.assertLessEqual(len(neighbour["text"]), 3_000)
                # Priority 6 (other evidence) goes before priority 5 (neighbours) is touched.
                if path != "live" and len(bundle["neighbouring_context"]) < 2:
                    self.assertEqual(bundle["other_evidence"], [])
        small = build_bundle({"quote": "x"}, None, verdict, [item, *others], neighbours, path="deep", sitting=SITTING)
        self.assertEqual(len(small["neighbouring_context"]), 2)  # never more than two, even when three are offered

    def test_bundle_is_deterministic_and_carries_evidence_metadata_only(self):
        verdict, evidence = draft()
        first = build_bundle({"quote": "x"}, None, verdict, evidence, [], path="pack", sitting=SITTING)
        second = build_bundle({"quote": "x"}, None, verdict, evidence, [], path="pack", sitting=SITTING)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        self.assertEqual(first["legal_provisions"][0]["legal"]["legal_status"], "in_force")
        self.assertEqual(first["sitting"], SITTING)
        self.assertEqual(first["other_evidence"], [])  # the web page was not cited by the draft

    def test_reply_schema_has_no_legal_fields(self):
        schema = json.dumps(SkepticReply.model_json_schema())
        for field in ("provision", "legal_kind", "legal_status", '"legal"', "as_of"):
            self.assertNotIn(field, schema)


class NeighbourTests(unittest.IsolatedAsyncioTestCase):
    INTERPRETATION = {**legal_item(url="https://www.legislation.gov.uk/ukpga/2023/50/section/236/2024-06-01#section-236",
                                   text="236 Interpretation\nIn this Act— “threshold figure” has the meaning given by "
                                        "section 86; “provider” means a person."), "label": "Online Safety Act 2023, s. 236"}
    PROVISO = legal_item(url="https://www.legislation.gov.uk/ukpga/2023/50/section/87/2024-06-01#section-87",
                         text="87 Exceptions\n(1) Regulations under section 86 may not apply to small services.")

    async def test_uk_candidates_are_named_provisos_and_the_verified_interpretation_section(self):
        with patch("despatch.factcheck.statute.interpretation_table", return_value={("ukpga", 2023, 50): "236"}):
            found = second_reader.candidates(legal_item())
        self.assertEqual([(c.role, c.ref.path) for c in found],
                         [("proviso", ("section", "87")), ("interpretation", ("section", "236"))])
        self.assertTrue(found[1].ref.definition)
        self.assertEqual(found[0].ref.title, "Online Safety Act 2023")
        bill = legal_item(legal_kind="bill")
        self.assertEqual(second_reader.candidates(bill), [])

    async def test_neighbours_are_capped_relevant_and_point_in_time(self):
        later = legal_item(url="https://www.legislation.gov.uk/ukpga/2023/50/section/88#x", as_of="2025-01-01")
        unrelated = {**self.INTERPRETATION, "url": self.INTERPRETATION["url"] + "-b",
                     "text": "236 Interpretation\n“widget” means a gadget."}
        refs = []

        async def resolve(_client, ref, as_of, *, deadline):
            refs.append((ref.path, as_of.date))
            return {"87": [self.PROVISO], "236": [self.INTERPRETATION]}.get(ref.path[1], [])

        with patch("despatch.factcheck.statute.interpretation_table", return_value={("ukpga", 2023, 50): "236"}), \
             patch("despatch.factcheck.statute.resolve_ref", new=resolve):
            loop = asyncio.get_running_loop()
            found = await second_reader.neighbour_context(object(), {"quote": "the threshold figure"}, [legal_item()],
                                                          AS_OF, deadline=loop.time() + 1, exclude={LEGAL_URL})
        self.assertEqual([item["neighbour"] for item in found], ["proviso", "interpretation"])
        self.assertTrue(all(date == SITTING for _, date in refs))

        async def resolve_bad(_client, ref, as_of, *, deadline):
            return {"87": [later], "236": [unrelated]}.get(ref.path[1], [])

        with patch("despatch.factcheck.statute.interpretation_table", return_value={("ukpga", 2023, 50): "236"}), \
             patch("despatch.factcheck.statute.resolve_ref", new=resolve_bad):
            loop = asyncio.get_running_loop()
            found = await second_reader.neighbour_context(object(), {"quote": "x"}, [legal_item()], AS_OF,
                                                          deadline=loop.time() + 1, exclude=set())
        self.assertEqual(found, [])  # a later text and an unrelated definitions section are both refused

    async def test_slow_cold_lookups_are_cancelled_at_the_deadline(self):
        cancelled = []

        async def resolve(_client, ref, as_of, *, deadline):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.append(ref.path)
                raise
            return []

        with patch("despatch.factcheck.statute.interpretation_table", return_value={("ukpga", 2023, 50): "236"}), \
             patch("despatch.factcheck.statute.resolve_ref", new=resolve):
            loop = asyncio.get_running_loop()
            found = await second_reader.neighbour_context(object(), {}, [legal_item()], AS_OF,
                                                          deadline=loop.time() + 0.05, exclude=set())
        self.assertEqual(found, [])
        self.assertEqual(len(cancelled), 2)

    async def test_spanish_candidates_and_entry_into_force_from_the_index(self):
        boe_item = {"url": "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a18",
                    "label": "Ley 12/2023, art. 18 (texto vigente a 2024-06-01)",
                    "text": "Artículo 18\n1. Salvo lo dispuesto en el artículo 5, las Administraciones podrán declarar zonas.",
                    "legal": {"jurisdiction": "es", "instrument": "ley", "instrument_key": "BOE-A-2023-12203",
                              "legal_kind": "statute_es", "ref": "a18", "provision": "art. 18", "as_of": SITTING,
                              "legal_status": "vacatio"}}
        found = second_reader.candidates(boe_item)
        self.assertEqual([(c.role, c.ref.path) for c in found],
                         [("proviso", ("article", "5")), ("interpretation", ("article", "2")),
                          ("commencement", ("disposicion", "final", "?"))])
        self.assertEqual(found[0].ref.number, "12/2023")
        entry = {"url": "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#df-9", "label": "Ley 12/2023, DF 9ª",
                 "text": "Disposición final novena. Entrada en vigor.\nEsta ley entrará en vigor el día siguiente.",
                 "legal": {"jurisdiction": "es", "as_of": SITTING, "legal_kind": "statute_es"}}
        seen = []

        async def resolve(_client, ref, as_of, *, deadline):
            seen.append(ref.path)
            return [entry] if ref.path[0] == "disposicion" else []

        blocks = [{"id": "df", "titulo": "Disposición final primera"}, {"id": "df-9", "titulo": "Disposición final novena"}]
        with patch("despatch.factcheck.statute.boe.indice", new=AsyncMock(return_value=blocks)), \
             patch("despatch.factcheck.statute.resolve_ref", new=resolve):
            loop = asyncio.get_running_loop()
            got = await second_reader.neighbour_context(object(), {"quote": "la ley ya está en vigor"}, [boe_item],
                                                        AS_OF, deadline=loop.time() + 1, exclude=set())
        self.assertIn(("disposicion", "final", "9"), seen)
        self.assertEqual([item["neighbour"] for item in got], ["commencement"])

    async def test_resolve_ref_is_point_in_time_and_fails_closed(self):
        from despatch.factcheck import statute

        ref = CitationRef("uk", "act", "Online Safety Act 2023", 2023, "50", ("section", "236"), "", "quote")
        self.assertEqual(await statute.resolve_ref(None, ref, AS_OF, deadline=0), [])
        with patch.object(statute, "_resolve", new=AsyncMock(side_effect=RuntimeError("x"))):
            self.assertEqual(await statute.resolve_ref(object(), ref, AS_OF, deadline=0), [])
        with patch.object(statute, "_resolve", new=AsyncMock(return_value=[self.INTERPRETATION])) as resolved:
            self.assertEqual(await statute.resolve_ref(object(), ref, AS_OF, deadline=0), [self.INTERPRETATION])
        self.assertEqual(resolved.await_args.args[2], SITTING)


class MessagesTests(unittest.TestCase):
    def test_new_copy_exists_in_four_languages_and_translates_as_fixed_copy(self):
        for key in ("legal_review", "legal_unconfirmed", "legal_review_context", "legal_softened", "legal_review_conclusion"):
            for lang in ("en", "es", "ru", "zh"):
                with self.subTest(key=key, lang=lang):
                    text = check_message(key, lang)
                    self.assertTrue(text)
                    self.assertTrue(is_check_message(text, key))
                    if lang != "en":
                        self.assertNotEqual(text, check_message(key, "en"))
                    self.assertEqual(fixed_check_translation(check_message(key, "en"), "en", lang), text)


# ---------------------------------------------------------------------------------------------------------------
# Through the real worker: hold, revisions, paths, cancellation, charging


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    SESSION = "2024-06-01-legal"

    def setUp(self):
        self.revisions = RevisionTracker()
        for patcher in (patch("despatch.factcheck.exa.enabled", return_value=False),
                        patch.object(worker, "DEEP_FALLBACK", False),
                        patch.object(worker, "all_sessions", return_value={}),
                        patch.object(worker, "check_revisions", self.revisions),
                        patch.object(worker, "verify_budget", worker.SessionVerifyBudget()),
                        patch.dict(worker.prechecked, {}, clear=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def official(self, legal=(), ref=()):
        return [
            patch("despatch.factcheck.worker.gov_search", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.library.divisions", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.parliament_votes", new_callable=AsyncMock, return_value=None),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=list(ref)),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock,
                  return_value=list(legal) or [legal_item()]),
            patch("despatch.factcheck.second_reader.neighbour_context", new=AsyncMock(return_value=[])),
        ]

    async def run_process(self, patches, mistral, *, retriever="official", session=None, claim=None):
        claim = claim or {"type": "claim", "id": "c_w", "session": self.SESSION, "checkable": True,
                          "quote": "Section 86 of the Online Safety Act 2023 requires no consultation"}
        hub = Hub()
        hub.publish([claim])
        posted: list[dict] = []

        def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json=hub.state(request.url.params["session"]))
            event = json.loads(request.content)
            hub.publish([event])
            posted.append(event)
            return httpx.Response(200, json={"seq": [hub.seq]})

        for patcher in patches:
            patcher.start()
        try:
            with patch.object(worker, "RETRIEVER", retriever):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                    await process(client, mistral, claim, asyncio.Semaphore(1), session=session)
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        self.hub = hub
        return posted

    def assert_no_unreviewed_negative(self, posted):
        for event in posted:
            if event["status"] in {"contradicted", "misleading"}:
                self.assertIn(event.get("review"), {"second_read", "second_read_timeout"})
            for marker in ("DRAFT-SUMMARY", "DRAFT-CONCLUSION"):
                self.assertNotIn(marker, json.dumps(event, ensure_ascii=False))

    async def test_uk_stage1_hold_then_reviewed_quick_then_deep_final(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        mistral = mistral_with(reply(), reply())
        posted = await self.run_process([*self.official(), quick, primary], mistral)
        statuses = [(event["status"], event["final"]) for event in posted]
        self.assertEqual(statuses, [("checking", False), ("checking", False), ("checking", False),
                                    ("contradicted", False), ("contradicted", True)])
        self.assertTrue(is_check_message(posted[1]["summary"], "reading"))
        hold = posted[2]
        self.assertTrue(is_check_message(hold["summary"], "legal_review"))
        self.assertEqual(hold["conclusion"], "")
        self.assertTrue(all("quote" not in source for source in hold["sources"]))
        self.assertNotIn("review", hold)
        self.assertEqual([event["revision"] for event in posted], [1, 2, 3, 4, 5])
        self.assertEqual([event.get("review") for event in posted[3:]], ["second_read", "second_read"])
        self.assertEqual(posted[3]["review_checks"], [1, 7])
        self.assert_no_unreviewed_negative(posted)
        models = [call.kwargs["model"] for call in mistral.chat.complete_async.await_args_list]
        self.assertEqual(models, [second_reader.SKEPTIC_MODEL, worker.REVIEW_MODEL])
        self.assertEqual(sum(is_check_message(event["summary"], "legal_review") for event in posted), 1)
        # Translations: the hold is fixed copy; the reviewed revisions carry new hashes.
        self.assertEqual(fixed_check_translation(hold["summary"], "en", "zh"), check_message("legal_review", "zh"))
        self.assertNotEqual(posted[3]["source_hash"], hold["source_hash"])
        self.assertEqual(posted[3]["source_hash"], compute_source_hash(posted[3]))
        self.assertEqual(worker.verify_budget.count(self.SESSION), 0 if worker.MAX_CHECKS_PER_SESSION == 0 else 1)

    async def test_untriggered_claims_do_no_second_read_work_and_publish_as_before(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("supported", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("contradicted", (WEB["url"], WEB_QUOTE)))
        mistral = mistral_with()
        with patch.object(second_reader, "build_bundle") as bundle, \
             patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=[WEB]):
            posted = await self.run_process([*self.official()[:1], *self.official()[2:], quick, primary], mistral)
        self.assertEqual([event["status"] for event in posted], ["checking", "checking", "supported", "contradicted"])
        bundle.assert_not_called()
        mistral.chat.complete_async.assert_not_awaited()
        self.assertFalse(any("review" in event for event in posted))
        self.assertFalse(any(is_check_message(event["summary"], "legal_review") for event in posted))

    async def test_stage2_trigger_holds_once_and_logs_a_flip_of_an_upheld_stage1(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("supported", (LEGAL_URL, QUOTE)))
        with self.assertLogs("despatch.factcheck.second_reader", "INFO") as logs:
            posted = await self.run_process([*self.official(), quick, primary], mistral_with(reply()))
        self.assertEqual([event["status"] for event in posted][-2:], ["contradicted", "supported"])
        self.assertNotIn("review", posted[-1])
        stage2 = [benchmark.parse_telemetry(line) for line in logs.output if "LEGAL_STAGE2 " in line]
        self.assertEqual(len(stage2), 1)
        self.assertTrue(stage2[0]["flip"] and stage2[0]["to_supported"])
        self.assertEqual((stage2[0]["from_status"], stage2[0]["to_status"]), ("contradicted", "supported"))
        self.assertTrue(any("LEGAL_FLIP " in line for line in logs.output))

    async def test_stage2_only_trigger_holds_once_with_exactly_one_extra_revision(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("context", (LEGAL_URL, QUOTE), summary="Editor context", conclusion="Editor context."))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("misleading", (LEGAL_URL, QUOTE)))
        posted = await self.run_process([*self.official(), quick, primary], mistral_with(reply("soften", "context")))
        self.assertEqual([event["status"] for event in posted], ["checking", "checking", "context", "checking", "context"])
        self.assertTrue(is_check_message(posted[3]["summary"], "legal_review"))
        self.assertFalse(posted[3]["final"])
        self.assertEqual(posted[-1]["review"], "second_read")
        self.assertEqual(posted[-1]["summary"], check_message("legal_review_context"))
        self.assert_no_unreviewed_negative(posted)

    async def test_stage2_unverified_after_an_upheld_quick_negative_keeps_neutral_wording(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("unverified"))
        posted = await self.run_process([*self.official(), quick, primary], mistral_with(reply()))
        final = posted[-1]
        self.assertEqual((final["status"], final["final"]), ("context", True))
        self.assertEqual(final["summary"], check_message("legal_unconfirmed"))
        self.assertNotIn("REVIEWER", json.dumps(final))

    async def test_live_timeout_demotes_quick_with_legal_sources_and_never_shows_the_draft(self):
        async def slow(**_):
            await asyncio.sleep(5)

        live = PATHS["live"]
        budget = second_reader.PathBudget(0.05, live.bundle_chars, live.turn_chars, live.provision_chars, False,
                                          live.max_tokens, False)
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("context", (LEGAL_URL, QUOTE), summary="Editor context", conclusion="Editor context."))
        with patch.dict(PATHS, {"live": budget}):
            posted = await self.run_process([*self.official(), quick, primary], mistral_with(side_effect=slow))
        reviewed = posted[3]
        self.assertEqual((reviewed["status"], reviewed["review"]), ("context", "second_read_timeout"))
        self.assertEqual(reviewed["sources"][0]["provision"], "s. 86")
        self.assertEqual(reviewed["summary"], check_message("legal_unconfirmed"))
        self.assert_no_unreviewed_negative(posted)

    async def test_web_final_path_replaces_the_existing_reviewer(self):
        reviewer = MagicMock()
        reviewer.run = AsyncMock()
        patches = [
            patch("despatch.factcheck.worker.deep_search", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[legal_item()]),
            patch("despatch.factcheck.worker.agents.Agent", return_value=reviewer),
            patch("despatch.factcheck.worker.run_deep_editor", new_callable=AsyncMock,
                  return_value=cite("contradicted", (LEGAL_URL, QUOTE))),
            patch("despatch.factcheck.second_reader.neighbour_context", new=AsyncMock(return_value=[])),
        ]
        mistral = mistral_with(reply())
        posted = await self.run_process(patches, mistral, retriever="web")
        reviewer.run.assert_not_awaited()
        self.assertEqual(mistral.chat.complete_async.await_count, 1)
        self.assertEqual(mistral.chat.complete_async.await_args.kwargs["model"], worker.REVIEW_MODEL)
        self.assertEqual([(event["status"], event["final"]) for event in posted][-2:],
                         [("checking", False), ("contradicted", True)])
        self.assertEqual(posted[-1]["review"], "second_read")

    async def test_web_reviewer_negative_from_a_supported_draft_is_itself_re_read(self):
        reviewer = MagicMock()
        reviewer.run = AsyncMock(return_value=MagicMock(output=cite("misleading", (LEGAL_URL, QUOTE))))
        patches = [
            patch("despatch.factcheck.worker.deep_search", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[legal_item()]),
            patch("despatch.factcheck.worker.agents.Agent", return_value=reviewer),
            patch("despatch.factcheck.worker.run_deep_editor", new_callable=AsyncMock,
                  return_value=cite("supported", (LEGAL_URL, QUOTE))),
            patch("despatch.factcheck.second_reader.neighbour_context", new=AsyncMock(return_value=[])),
        ]
        posted = await self.run_process(patches, mistral_with(reply("soften", "context")), retriever="web")
        reviewer.run.assert_awaited_once()
        self.assertEqual(posted[-1]["status"], "context")
        self.assertEqual(posted[-1]["review"], "second_read")
        self.assert_no_unreviewed_negative(posted)

    async def test_disabled_flag_keeps_the_legacy_flow(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE), summary="Legacy", conclusion="Legacy."))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("contradicted", (LEGAL_URL, QUOTE), summary="Legacy", conclusion="Legacy."))
        mistral = mistral_with()
        with patch.object(second_reader, "ENABLED", False), \
             self.assertLogs("despatch.factcheck.second_reader", "INFO") as logs:
            posted = await self.run_process([*self.official(), quick, primary], mistral)
        self.assertEqual([event["status"] for event in posted], ["checking", "checking", "contradicted", "contradicted"])
        mistral.chat.complete_async.assert_not_awaited()
        self.assertFalse(any("review" in event for event in posted))
        self.assertTrue(any('"outcome": "disabled"' in line for line in logs.output))

    def es_session(self):
        return SessionConfig(id="2024-06-01-es", title="Pleno", house="Congreso", date=SITTING,
                             clip_start_utc="2024-06-01T09:00:00Z", video="", parliamentlive_event=None, chair="P",
                             government_parties=("PSOE",), briefing="", source_language="es", country="es",
                             timezone="Europe/Madrid", uk_commons=False, imported=True)

    BOE_URL = "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a18"
    BOE_QUOTE = "Las Administraciones competentes podrán declarar zonas"

    def boe_item(self):
        return {"url": self.BOE_URL, "label": "Ley 12/2023, art. 18 (texto vigente a 2024-06-01)",
                "text": "Artículo 18\n1. Las Administraciones competentes podrán declarar zonas de mercado tensionado.",
                "publisher": "Boletín Oficial del Estado", "source_type": "official",
                "legal": {"jurisdiction": "es", "instrument": "ley", "instrument_key": "BOE-A-2023-12203",
                          "legal_kind": "statute_es", "ref": "a18", "provision": "art. 18", "as_of": SITTING,
                          "legal_status": "in_force"}}

    async def test_pack_path_holds_and_publishes_one_reviewed_final(self):
        session = self.es_session()
        claim = {"type": "claim", "id": "c_es", "session": session.id, "checkable": True, "source_lang": "es",
                 "quote": "El artículo 18 de la Ley 12/2023 obliga a declarar zonas"}
        mistral = mistral_with(reply("soften", "misleading", sources=((self.BOE_URL, self.BOE_QUOTE),)))
        patches = [
            patch.object(worker, "all_sessions", return_value={session.id: session}),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new_callable=AsyncMock, return_value=[self.boe_item()]),
            patch("despatch.factcheck.worker.fetch_cached", new_callable=AsyncMock, return_value=None),
            patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                  return_value=cite("contradicted", (self.BOE_URL, self.BOE_QUOTE))),
            patch("despatch.factcheck.second_reader.neighbour_context", new=AsyncMock(return_value=[])),
        ]
        posted = await self.run_process(patches, mistral, session=session, claim=claim)
        self.assertEqual([(event["status"], event["final"]) for event in posted],
                         [("checking", False), ("checking", False), ("checking", False), ("misleading", True)])
        self.assertEqual(posted[2]["summary"], check_message("legal_review", "es"))
        final = posted[-1]
        self.assertEqual((final["review"], final["summary"]), ("second_read", check_message("legal_softened", "es")))
        self.assertTrue(final["conclusion"].startswith("art. 18: “Las Administraciones"))
        kwargs = mistral.chat.complete_async.await_args.kwargs
        self.assertEqual((kwargs["model"], kwargs["max_tokens"]), (second_reader.SKEPTIC_MODEL, 400))
        self.assertLessEqual(kwargs["timeout_ms"], 12_000)
        self.assert_no_unreviewed_negative(posted)

    async def test_es_corpus_first_uploaded_bill_is_re_read_before_the_quick_return(self):
        session = self.es_session()
        bill_url = "https://www.congreso.es/public_oficiales/L15/CONG/BOCG/A/BOCG-15-A-1-1.PDF#articulo-3"
        bill_quote = "El Gobierno deberá aprobar un plan estatal de vivienda"
        bill = {"url": bill_url, "label": "Proyecto de Ley, art. 3 (as printed 2024-05-20); uploaded by operator",
                "text": "3\n1. El Gobierno deberá aprobar un plan estatal de vivienda cada cuatro años.",
                "source_type": "reference", "priority": -1, "date": "2024-05-20",
                "legal": {"jurisdiction": "es", "instrument": "bill", "legal_kind": "bill", "legal_status": "printed",
                          "provision": "art. 3", "ref": "article/3", "as_of": SITTING, "print_date": "2024-05-20",
                          "provenance": "uploaded_by_operator"}}
        claim = {"type": "claim", "id": "c_es_bill", "session": session.id, "checkable": True, "source_lang": "es",
                 "quote": "El artículo 3 del proyecto no obliga al Gobierno a nada"}
        mistral = mistral_with(reply("uphold", "contradicted", sources=((bill_url, bill_quote),)))
        legal = AsyncMock(return_value=[])
        patches = [
            patch.object(worker, "all_sessions", return_value={session.id: session}),
            patch.object(worker, "CORPUS_FIRST", True),
            patch("despatch.factcheck.worker.reference_evidence", new_callable=AsyncMock, return_value=[bill]),
            patch("despatch.factcheck.worker.statute.legal_evidence", new=legal),
            patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                  return_value=cite("contradicted", (bill_url, bill_quote))),
        ]
        posted = await self.run_process(patches, mistral, session=session, claim=claim)
        final = posted[-1]
        self.assertEqual((final["status"], final["final"], final["review"]), ("contradicted", True, "second_read"))
        self.assertEqual(final["sources"][0]["legal_kind"], "bill")
        self.assertEqual(sum(is_check_message(event["summary"], "legal_review") for event in posted), 1)
        mistral.beta.conversations.start_async.assert_not_awaited()  # quick return: no web search
        legal.assert_not_awaited()
        bundle = json.loads(mistral.chat.complete_async.await_args.kwargs["messages"][1]["content"])
        self.assertEqual(bundle["legal_provisions"][0]["legal"]["legal_kind"], "bill")
        self.assertEqual(bundle["neighbouring_context"], [])  # Bill clauses get no statute neighbours

    async def test_retract_cancels_the_read_and_nothing_is_published_after_the_hold(self):
        started = asyncio.Event()

        async def blocked(**_):
            started.set()
            await asyncio.sleep(60)

        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        mistral = mistral_with(side_effect=blocked)
        claim = {"type": "claim", "id": "c_rt", "session": self.SESSION, "checkable": True, "quote": "x"}
        hub = Hub()
        hub.publish([claim])
        posted: list[dict] = []

        def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json=hub.state(request.url.params["session"]))
            posted.append(json.loads(request.content))
            return httpx.Response(200, json={"seq": [1]})

        patches = [*self.official(), quick]
        for patcher in patches:
            patcher.start()
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                task = asyncio.create_task(process(client, mistral, claim, asyncio.Semaphore(1)))
                await asyncio.wait_for(started.wait(), 5)
                at_cancel = len(posted)
                task.cancel()  # what main() does on claim.retract and session.reset
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await asyncio.sleep(0.05)
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        self.assertEqual(len(posted), at_cancel)
        self.assertTrue(is_check_message(posted[-1]["summary"], "legal_review"))
        self.assertFalse(any(event["status"] in {"contradicted", "misleading"} for event in posted))

    async def test_exactly_once_budget_charge_and_revision_state(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        with patch.object(worker, "MAX_CHECKS_PER_SESSION", 5):
            posted = await self.run_process([*self.official(), quick, primary], mistral_with(reply(), reply()))
            self.assertEqual(worker.verify_budget.count(self.SESSION), 1)
        self.assertEqual([event["revision"] for event in posted], list(range(1, len(posted) + 1)))
        self.assertEqual(self.revisions.next_revision(self.SESSION, "check", "c_w"), len(posted) + 1)
        stored = self.hub.state(self.SESSION)["checks"][0]
        self.assertEqual((stored["status"], stored["final"], stored["review"]), ("contradicted", True, "second_read"))

    async def test_missing_source_reply_fails_closed(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("context", (LEGAL_URL, QUOTE), summary="Editor context", conclusion="Editor context."))
        no_sources = reply(sources=())
        posted = await self.run_process([*self.official(), quick, primary], mistral_with(no_sources))
        reviewed = posted[3]
        self.assertEqual(reviewed["status"], "context")
        self.assertEqual(reviewed["summary"], check_message("legal_unconfirmed"))
        self.assert_no_unreviewed_negative(posted)


class LegalReviewStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_hold_runs_once_and_annotations_follow_the_published_verdict(self):
        hold = AsyncMock()
        review = LegalReview(hold=hold)
        await review.ensure_hold()
        await review.ensure_hold()
        hold.assert_awaited_once()
        verdict = Verdict(status="context", summary="x")
        review.reads.append(second_reader.ReadResult(verdict=verdict, review="second_read", checks=[2], outcome="soften",
                                                     path="live", draft_status="contradicted"))
        check = {}
        review.annotate(check, verdict)
        self.assertEqual((check["review"], check["review_checks"]), ("second_read", [2]))
        review.annotate(check, Verdict(status="supported", summary="y"))
        self.assertNotIn("review", check)
        self.assertNotIn("review_checks", check)


class BenchmarkGateTests(unittest.TestCase):
    """Release-gate arithmetic only (the gates themselves need a paid, manual replay)."""

    @staticmethod
    def revision(status, latency, *, review=None, legal=True, summary="s", final=None):
        sources = [{"url": LEGAL_URL, "label": "x", **({"legal_kind": "statute"} if legal else {})}]
        return {"status": status, "latency_seconds": latency, "review": review, "sources": sources, "summary": summary,
                "final": final}

    def test_insufficient_samples_and_missing_baseline_are_never_a_pass(self):
        # A legacy (version 1) result: claim ids without sessions, LEGAL_STAGE2 only for upheld reads.
        result = {"observed": {"c1": [self.revision("checking", 0.1), self.revision("contradicted", 2.0, review="second_read")]},
                  "telemetry": [{"marker": "SECOND_READ", "path": "live", "outcome": "uphold", "claim": "c1", "latency_s": 1.2}],
                  "missing": []}
        gates = benchmark.release_gates(result)
        self.assertNotEqual(gates["overall"], "pass")
        self.assertEqual(gates["timeout_rate"]["live"]["gate"], "insufficient")
        self.assertEqual(gates["timeout_rate"]["live"]["triggered"], 1)
        self.assertEqual(gates["stage1_latency"]["triggered"]["gate"], "missing_baseline")
        self.assertIsNone(gates["legal_flip"]["to_supported_rate"])
        # The upheld read's Stage 2 never reported: censored, so the flip gate is incomplete, not insufficient.
        self.assertEqual((gates["legal_flip"]["gate"], gates["legal_flip"]["censored_claims"]), ("incomplete", ["|c1"]))
        self.assertEqual(gates["overall"], "incomplete")
        self.assertEqual(gates["unreviewed_negatives"]["gate"], "pass")
        self.assertEqual(gates["applicable_paths"], ["deep", "live", "pack"])  # no corpus metadata: all applicable

    def test_rates_denominators_unreviewed_negatives_and_latency_regression(self):
        hold = check_message("legal_review")
        observed, telemetry, baseline_observed = {}, [], {}
        for index in range(20):
            claim = f"c{index}"
            observed[claim] = [self.revision("checking", 0.1, summary=hold),
                               self.revision("contradicted", 4.0 + index * 0.1, review="second_read")]
            baseline_observed[claim] = [self.revision("contradicted", 1.0, review=None)]
            telemetry.append({"marker": "SECOND_READ", "path": "live", "claim": claim, "latency_s": 1.0,
                              "outcome": "timeout" if index < 3 else "uphold", "prompt_tokens": 2000,
                              "completion_tokens": 100})
            telemetry.append({"marker": "LEGAL_STAGE2", "claim": claim, "flip": index == 0,
                              "to_supported": index == 0})
        for index in range(20):
            observed[f"u{index}"] = [self.revision("supported", 1.5, legal=False)]
            baseline_observed[f"u{index}"] = [self.revision("supported", 1.4, legal=False)]
        observed["bad"] = [self.revision("misleading", 1.0, review=None)]
        result = {"observed": observed, "telemetry": telemetry, "missing": ["late"]}
        gates = benchmark.release_gates(result, {"observed": baseline_observed})
        live = gates["timeout_rate"]["live"]
        self.assertEqual((live["triggered"], live["timeouts"], live["gate"]), (20, 3, "fail"))
        self.assertAlmostEqual(live["timeout_rate"], 0.15)
        self.assertEqual((live["failures"], live["failure_rate"]), (3, 0.15))
        self.assertEqual((live["prompt_tokens"], live["completion_tokens"]), (40_000, 2_000))
        self.assertEqual(gates["timeout_rate"]["pack"]["gate"], "insufficient")
        flips = gates["legal_flip"]
        self.assertEqual((flips["denominator"], flips["to_supported"], flips["gate"]), (20, 1, "fail"))
        self.assertEqual(gates["unreviewed_negatives"]["unreviewed_claims"], ["|bad"])
        self.assertEqual(gates["unreviewed_negatives"]["gate"], "fail")
        triggered = gates["stage1_latency"]["triggered"]
        self.assertEqual((triggered["samples"], triggered["baseline_p95_s"]), (20, 1.0))
        self.assertAlmostEqual(triggered["regression_s"], 4.0 + 18 * 0.1 - 1.0, places=3)
        self.assertEqual(triggered["gate"], "fail")
        untriggered = gates["stage1_latency"]["untriggered"]
        self.assertEqual((untriggered["cohort"], untriggered["samples"]), (21, 20))
        self.assertEqual((untriggered["missing_baseline_samples"], untriggered["gate"]), (["|bad"], "incomplete"))
        self.assertEqual(untriggered["limit_s"], 0.0)  # "unchanged": default tolerance 0, reported
        self.assertEqual(gates["missing_claims"], ["|late"])
        self.assertEqual(gates["overall"], "fail")

    def test_telemetry_parsing_and_saved_result_loading(self):
        line = '2026-12-09 INFO SECOND_READ {"outcome": "uphold", "path": "deep"}'
        self.assertEqual(benchmark.parse_telemetry(line), {"marker": "SECOND_READ", "outcome": "uphold", "path": "deep"})
        self.assertIsNone(benchmark.parse_telemetry("plain log line"))
        self.assertIsNone(benchmark.parse_telemetry("SECOND_READ {broken"))
        self.assertEqual(benchmark.p95([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]), 19)
        self.assertIsNone(benchmark.p95([]))
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as stream:
            stream.write("CHECK x\nRESULT {\"observed\": {}, \"telemetry\": []}\n")
        self.assertEqual(benchmark.load_result(stream.name), {"observed": {}, "telemetry": []})


def synthetic_run(session, jurisdiction, *, triggered=20, untriggered=20, outcomes=None, causes=None,
                  stage2=None, recorded=True, retriever="official", first_verdict_s=6.5, read_s=1.6, to_supported=(),
                  not_upheld_to_supported=(), deep=True, seed=0):
    """A realistic synthetic replay (version 2): live/pack read latencies of 1-3.5 s, 2-5k prompt tokens, Stage 1
    verdicts in 5-9 s, untriggered claims identical to their baseline. Claim ids restart at c_0001 per sitting."""
    hold = check_message("legal_review")
    uk = jurisdiction == "uk"
    first_path = ("deep" if retriever == "web" else "live") if uk else "pack"
    claims, observed, telemetry = {}, {}, []
    for index in range(triggered + untriggered):
        claim = f"c_{index + 1:04d}"
        key = benchmark.claim_key(session, claim)
        is_triggered = index < triggered
        claims[key] = {"session": session, "claim": claim, "jurisdiction": jurisdiction, "checkable": True,
                       "recorded_legal": recorded and is_triggered, "expect_trigger": False, "expect_legal": False,
                       "retriever": retriever}
        jitter = ((index * 7 + seed) % 10) / 10
        if not is_triggered:
            observed[key] = [{"status": "checking", "latency_seconds": 0.3, "sources": [], "summary": "reading"},
                             {"status": "supported", "latency_seconds": 4.0 + jitter, "final": not uk, "sources": []},
                             *([{"status": "supported", "latency_seconds": 48.0 + jitter, "final": True, "sources": []}]
                               if uk else [])]
            continue
        outcome = (outcomes or {}).get(index, "uphold")
        status = "contradicted" if outcome == "uphold" else "context"
        review = "second_read" if outcome in {"uphold", "soften", "reject", "guard_failed"} else "second_read_timeout"
        legal = [{"url": LEGAL_URL, "label": "s. 86", "legal_kind": "statute_es" if not uk else "statute"}]
        observed[key] = [{"status": "checking", "latency_seconds": 0.3, "sources": [], "summary": "reading"},
                         {"status": "checking", "latency_seconds": 2.0, "sources": [], "summary": hold, "hold": True},
                         {"status": status, "latency_seconds": first_verdict_s + jitter, "review": review,
                          "sources": legal, "final": not uk}]
        telemetry.append({"marker": "SECOND_READ", "session": session, "claim": claim, "path": first_path,
                          "outcome": outcome, "cause": (causes or {}).get(index), "latency_s": read_s + jitter,
                          "prompt_tokens": 2400 + 100 * (index % 20), "completion_tokens": 140 + index % 30})
        if uk and retriever != "web":
            final_status = status
            if index in to_supported or index in not_upheld_to_supported:
                final_status = "supported"
            observed[key].append({"status": final_status, "latency_seconds": 55.0 + jitter, "final": True,
                                  "review": "second_read" if final_status != "supported" else None,
                                  "sources": legal})
            if deep:
                telemetry.append({"marker": "SECOND_READ", "session": session, "claim": claim, "path": "deep",
                                  "outcome": "uphold", "latency_s": 14.0 + 3 * jitter, "prompt_tokens": 6800,
                                  "completion_tokens": 900})
            if stage2 is None or index in stage2:
                upheld = outcome == "uphold"
                flip = upheld and final_status != status
                telemetry.append({"marker": "LEGAL_STAGE2", "session": session, "claim": claim, "upheld": upheld,
                                  "outcome": outcome, "from_status": status, "to_status": final_status, "flip": flip,
                                  "to_supported": flip and final_status == "supported",
                                  "draft_to_supported": final_status == "supported"})
    return {"version": 2, "retriever": retriever, "claims": claims, "observed": observed, "telemetry": telemetry,
            "missing": []}


def synthetic_baseline(run, *, first_verdict_s=5.2, drop=()):
    """The same corpus with the second reader off: triggered claims answered earlier, untriggered ones identical."""
    observed = {}
    for key, revisions in run["observed"].items():
        if key in drop:
            continue
        held = any(revision.get("hold") for revision in revisions)
        observed[key] = ([{"status": "contradicted", "latency_seconds": first_verdict_s, "final": True, "sources": []}]
                         if held else [dict(revision) for revision in revisions])
    return {"version": 2, "retriever": run["retriever"], "claims": run["claims"], "observed": observed,
            "telemetry": [], "missing": []}


class BenchmarkAggregateTests(unittest.TestCase):
    def setUp(self):
        self.uk = synthetic_run("2026-11-18-pmqs", "uk", seed=1)
        self.es = synthetic_run("2026-11-19-pleno", "es", seed=2)

    def gates(self, *pairs, **options):
        merged, baseline, sources = benchmark.aggregate(list(pairs))
        report = benchmark.release_gates(merged, baseline, **options)
        report["aggregated_runs"] = sources
        return report

    def test_uk_and_es_runs_with_baselines_pass_and_colliding_ids_stay_apart(self):
        report = self.gates((self.uk, synthetic_baseline(self.uk)), (self.es, synthetic_baseline(self.es)))
        self.assertEqual(report["overall"], "pass", report["blocking"])
        self.assertEqual(report["unique_claims"], 80)  # c_0001..c_0040 in both sittings, never merged
        self.assertEqual(report["corpus"]["recorded_legal_claims"], {"uk": 20, "es": 20})
        self.assertEqual(report["applicable_paths"], ["deep", "live", "pack"])
        self.assertEqual({path: report["timeout_rate"][path]["triggered"] for path in ("live", "pack", "deep")},
                         {"live": 20, "pack": 20, "deep": 20})
        self.assertEqual(report["trigger_rate"]["checkable_claims"], 80)
        self.assertEqual(report["trigger_rate"]["by_jurisdiction"]["es"], {"checkable": 40, "triggered": 20, "rate": 0.5})
        latency = report["stage1_latency"]
        self.assertEqual((latency["triggered"]["samples"], latency["untriggered"]["samples"]), (40, 40))
        self.assertLess(latency["triggered"]["regression_s"], 4.0)
        self.assertEqual(latency["untriggered"]["regression_s"], 0.0)
        self.assertEqual(report["legal_flip"]["denominator"], 20)

    def test_repeated_runs_and_duplicate_events_are_counted_once(self):
        noisy = json.loads(json.dumps(self.uk))
        noisy["telemetry"] = noisy["telemetry"] + noisy["telemetry"][:10]  # a repeated log tail
        once = self.gates((self.uk, synthetic_baseline(self.uk)), (self.es, synthetic_baseline(self.es)))
        twice = self.gates((noisy, synthetic_baseline(self.uk)), (self.es, synthetic_baseline(self.es)),
                           (self.uk, synthetic_baseline(self.uk)))
        self.assertEqual(twice["unique_claims"], once["unique_claims"])
        self.assertEqual(twice["aggregated_runs"][2]["repeated_ignored"], 40)
        self.assertEqual(twice["aggregated_runs"][2]["counted"], 0)
        self.assertEqual(twice["duplicate_events_ignored"], 10)
        for path in ("live", "pack", "deep"):
            self.assertEqual(twice["timeout_rate"][path]["triggered"], once["timeout_rate"][path]["triggered"])
        self.assertEqual(twice["legal_flip"]["denominator"], once["legal_flip"]["denominator"])
        self.assertEqual(twice["overall"], once["overall"])

    def test_error_only_reads_fail_even_below_the_sample_minimum(self):
        broken = synthetic_run("2026-11-19-pleno", "es", triggered=5, outcomes={i: "error" for i in range(5)},
                               causes={i: "http_503" for i in range(5)})
        report = self.gates((broken, synthetic_baseline(broken)))
        pack = report["timeout_rate"]["pack"]
        self.assertEqual((pack["timeouts"], pack["timeout_rate"], pack["failure_rate"]), (0, 0.0, 1.0))
        self.assertEqual(pack["failure_causes"], {"http_503": 5})
        self.assertEqual((pack["gate"], report["overall"]), ("fail", "fail"))
        invalid = synthetic_run("2026-11-19-pleno", "es", outcomes={i: "invalid" for i in range(20)},
                                causes={i: "length" for i in range(20)})
        self.assertEqual(self.gates((invalid, synthetic_baseline(invalid)))["timeout_rate"]["pack"]["gate"], "fail")
        mostly = synthetic_run("2026-11-19-pleno", "es", outcomes={i: "guard_failed" for i in range(3)})
        report = self.gates((mostly, synthetic_baseline(mostly)))
        self.assertEqual((report["timeout_rate"]["pack"]["timeout_rate"], report["timeout_rate"]["pack"]["failure_rate"]),
                         (0.0, 0.15))
        self.assertIsNone(report["timeout_rate"]["pack"]["failure_limit"])
        self.assertEqual(self.gates((mostly, synthetic_baseline(mostly)), max_failure_rate=0.1)["timeout_rate"]["pack"]["gate"],
                         "fail")
        self.assertEqual(self.gates((mostly, synthetic_baseline(mostly)), max_failure_rate=0.2)["timeout_rate"]["pack"]["gate"],
                         "pass")

    def test_missing_baseline_samples_and_censored_claims_are_incomplete(self):
        uk_keys = sorted(self.uk["observed"])
        partial = synthetic_baseline(self.uk, drop={uk_keys[0], uk_keys[-1]})
        report = self.gates((self.uk, partial), (self.es, synthetic_baseline(self.es)))
        self.assertEqual(report["stage1_latency"]["triggered"]["gate"], "incomplete")
        self.assertEqual(report["stage1_latency"]["untriggered"]["gate"], "incomplete")
        self.assertEqual(report["overall"], "incomplete")
        no_baseline = self.gates((self.uk, None), (self.es, None))
        self.assertEqual(no_baseline["stage1_latency"]["triggered"]["gate"], "missing_baseline")
        self.assertNotEqual(no_baseline["overall"], "pass")
        censored = json.loads(json.dumps(self.uk))
        censored["missing"] = [uk_keys[5]]
        censored["observed"][uk_keys[5]] = censored["observed"][uk_keys[5]][:2]  # still held when the run ended
        report = self.gates((censored, synthetic_baseline(self.uk)), (self.es, synthetic_baseline(self.es)))
        self.assertEqual(report["overall"], "incomplete")
        self.assertIn(uk_keys[5], report["stage1_latency"]["triggered"]["missing_samples"])
        unlogged = synthetic_run("2026-11-18-pmqs", "uk", stage2=set(range(19)))
        self.assertEqual(self.gates((unlogged, synthetic_baseline(unlogged)))["legal_flip"]["gate"], "incomplete")

    def test_partial_results_expected_triggers_and_legal_context(self):
        expected = json.loads(json.dumps(self.es))
        extra = benchmark.claim_key("2026-11-19-pleno", "c_0099")
        expected["claims"][extra] = {"session": "2026-11-19-pleno", "claim": "c_0099", "jurisdiction": "es",
                                     "checkable": True, "recorded_legal": True, "expect_trigger": True,
                                     "expect_legal": True, "retriever": "official"}
        expected["observed"][extra] = [{"status": "supported", "latency_seconds": 3.0, "final": True, "sources": []}]
        baseline = synthetic_baseline(expected)
        report = self.gates((self.uk, synthetic_baseline(self.uk)), (expected, baseline))
        self.assertEqual(report["timeout_rate"]["pack"]["missing_expected_triggers"], [extra])
        self.assertEqual(report["timeout_rate"]["pack"]["gate"], "incomplete")
        self.assertEqual(report["missing_expected_legal"], [extra])
        self.assertEqual(report["overall"], "incomplete")

    def test_paths_are_scoped_to_the_corpus_and_retriever(self):
        es_only = self.gates((self.es, synthetic_baseline(self.es)))
        self.assertEqual(es_only["applicable_paths"], ["pack"])
        for name in ("live", "deep"):
            self.assertEqual(es_only["timeout_rate"][name]["gate"], "not_applicable")
        self.assertEqual(es_only["legal_flip"]["gate"], "not_applicable")
        self.assertEqual(es_only["corpus"]["recorded_legal_claims"], {"uk": 0, "es": 20})
        self.assertEqual(es_only["overall"], "insufficient")  # per-path gates pass, but the corpus is not there
        self.assertTrue(any("corpus" in reason for reason in es_only["blocking"]))
        web = synthetic_run("2026-11-18-pmqs", "uk", retriever="web")
        report = self.gates((web, synthetic_baseline(web)))
        self.assertEqual(report["applicable_paths"], ["deep"])
        self.assertEqual(report["timeout_rate"]["live"]["gate"], "not_applicable")

    def test_unrecorded_corpus_never_claims_the_release_gates(self):
        uk = synthetic_run("2026-11-18-pmqs", "uk", recorded=False)
        es = synthetic_run("2026-11-19-pleno", "es", recorded=False)
        report = self.gates((uk, synthetic_baseline(uk)), (es, synthetic_baseline(es)))
        self.assertTrue(all(value == "pass" for value in report["gates"].values()))
        self.assertEqual(report["overall"], "insufficient")
        self.assertFalse(report["corpus"]["ready"])

    def test_flip_gate_uses_every_live_trigger_and_only_published_negatives_flip(self):
        uk = synthetic_run("2026-11-18-pmqs", "uk", outcomes={0: "soften", 1: "timeout"}, causes={1: "budget_model"},
                           not_upheld_to_supported=(0, 1), to_supported=(5,))
        report = self.gates((uk, synthetic_baseline(uk)), (self.es, synthetic_baseline(self.es)))
        flips = report["legal_flip"]
        self.assertEqual((flips["denominator"], flips["to_supported"]), (20, 1))
        self.assertEqual(flips["draft_to_supported"], 3)
        self.assertEqual(flips["supplemental_upheld_only"]["denominator"], 18)
        self.assertEqual(flips["supplemental_upheld_only"]["to_supported"], 1)
        self.assertEqual(flips["gate"], "fail")  # 1/20 = 5% > 1%
        big = synthetic_run("2026-11-18-pmqs", "uk", triggered=100, to_supported=(7,))
        self.assertEqual(self.gates((big, synthetic_baseline(big)))["legal_flip"]["gate"], "pass")  # 1/100 <= 1%

    def test_stage1_latency_counts_live_and_pack_triggers_not_deep_only_ones(self):
        uk = synthetic_run("2026-11-18-pmqs", "uk")
        deep_only = benchmark.claim_key("2026-11-18-pmqs", "c_0030")  # untriggered at Stage 1
        uk["telemetry"].append({"marker": "SECOND_READ", "session": "2026-11-18-pmqs", "claim": "c_0030",
                                "path": "deep", "outcome": "soften", "latency_s": 12.0})
        report = self.gates((uk, synthetic_baseline(uk)))
        self.assertEqual(report["stage1_latency"]["triggered"]["cohort"], 20)
        self.assertEqual(report["stage1_latency"]["untriggered"]["cohort"], 20)
        self.assertEqual(report["timeout_rate"]["deep"]["triggered"], 21)
        self.assertNotIn(deep_only, report["stage1_latency"]["triggered"]["missing_samples"])

    def test_offline_cli_aggregates_saved_reports(self):
        import contextlib
        import io
        import os
        import sys
        import tempfile

        folder = tempfile.mkdtemp()
        paths = {}
        for name, payload in (("uk", self.uk), ("uk_base", synthetic_baseline(self.uk)), ("es", self.es),
                              ("es_base", synthetic_baseline(self.es))):
            paths[name] = os.path.join(folder, f"{name}.json")
            with open(paths[name], "w", encoding="utf-8") as stream:
                json.dump(payload, stream)
        legacy = os.path.join(folder, "legacy.log")
        with open(legacy, "w", encoding="utf-8") as stream:
            stream.write("RESULT " + json.dumps({"observed": {"c_0001": [self.revision_ok()]}, "telemetry": [],
                                                 "missing": []}) + "\n")

        def run(*argv):
            out = io.StringIO()
            with patch.object(sys, "argv", ["benchmark", *argv]), contextlib.redirect_stdout(out):
                asyncio.run(benchmark.main())
            line = next(line for line in out.getvalue().splitlines() if line.startswith("GATES "))
            return json.loads(line[len("GATES "):])

        report = run("--pair", paths["uk"], paths["uk_base"], "--pair", paths["es"], paths["es_base"])
        self.assertEqual(report["overall"], "pass")
        self.assertEqual([source["counted"] for source in report["aggregated_runs"]], [40, 40])
        strict = run("--pair", paths["uk"], paths["uk_base"], "--pair", paths["es"], paths["es_base"],
                     "--min-samples", "50")
        self.assertEqual(strict["overall"], "insufficient")
        partial = run("--pair", paths["uk"], paths["uk_base"], "--run", paths["es"], "--run", legacy)
        self.assertEqual(partial["stage1_latency"]["triggered"]["gate"], "incomplete")
        self.assertEqual(partial["aggregated_runs"][2]["legacy"], True)
        self.assertEqual(partial["unique_claims"], 81)  # the legacy run's c_0001 is kept apart, not merged
        single = run("--report", paths["es"], "--baseline", paths["es_base"])
        self.assertEqual(single["applicable_paths"], ["pack"])

    @staticmethod
    def revision_ok():
        return {"status": "supported", "latency_seconds": 3.0, "final": True, "sources": []}


# ---------------------------------------------------------------------------------------------------------------
# PR 4 review fixes: decisive eligibility, visible evidence, structure, causes, neighbours, breaker, fallbacks


def handmade(status, items_and_quotes, summary=DRAFT_SUMMARY, conclusion=DRAFT_CONCLUSION):
    """A draft whose sources carry their evidence metadata as `guard_verdict` would copy it (built by hand, because
    the draft guard itself refuses some of these combinations)."""
    sources = []
    for item, quote in items_and_quotes:
        legal = item.get("legal")
        sources.append(worker.Source(url=item["url"], label=item["label"], quote=quote,
                                     snippet_only=True if item.get("snippet_only") else None,
                                     **({key: legal.get(key) for key in worker.LEGAL_WIRE_FIELDS} if legal else {}),
                                     legal=dict(legal) if legal else None))
    return Verdict(status=status, summary=summary, conclusion=conclusion, sources=sources)


class FailureTimeout(Exception):
    pass


class StatusError(Exception):
    def __init__(self, status):
        super().__init__(f"status {status}")
        self.status_code = status


class ReviewFixReadTests(unittest.IsolatedAsyncioTestCase):
    read = SecondReadTests.read
    assert_neutral = SecondReadTests.assert_neutral

    async def test_check_ids_outside_1_to_7_never_ride_on_an_uphold(self):
        for checks in ((1, 9), (0,), (-3, 2), (1000,)):
            with self.subTest(checks=checks):
                result = await self.read(mistral_with(reply(checks=checks)))
                self.assertEqual((result.outcome, result.review, result.verdict.status),
                                 ("invalid", "second_read_timeout", "context"))
                self.assertEqual(result.checks, [])
                self.assertEqual(result.cause, "incoherent_uphold")
                self.assertEqual(result.verdict.summary, check_message("legal_unconfirmed"))
                self.assert_neutral(result.verdict)
        softened = await self.read(mistral_with(reply("soften", "misleading", checks=(2, 9, 4))))
        self.assertEqual((softened.outcome, softened.checks), ("soften", [2, 4]))  # only valid ids reach the wire
        self.assert_neutral(softened.verdict)

    async def test_a_clean_uphold_needs_no_failed_checks_but_needs_a_summary(self):
        clean = await self.read(mistral_with(reply(checks=())))
        self.assertEqual((clean.outcome, clean.verdict.status, clean.checks), ("uphold", "contradicted", []))
        blank = await self.read(mistral_with(reply(summary="   ")))
        self.assertEqual((blank.outcome, blank.verdict.status), ("invalid", "context"))
        self.assert_neutral(blank.verdict)

    async def test_uphold_needs_a_legal_source_eligible_under_every_pr2_rule(self):
        caveats = {"prospective": {"legal_status": "prospective"}, "repealed": {"legal_status": "repealed"},
                   "vacatio": {"legal_status": "vacatio"}, "unapplied": {"unapplied_effects": True},
                   "context_only": {"context_only": True}, "retrospective": {"retrospective_effect": True}}
        for name, legal in caveats.items():
            with self.subTest(caveat=name):
                caveated = legal_item(**legal)
                # A caveated statute beside an eligible non-legal page: the pair must not stand in for an eligible
                # legal source, even though the guard alone would keep the verdict decisive.
                contradicted = handmade("contradicted", [(caveated, QUOTE), (WEB, WEB_QUOTE)])
                mistral = mistral_with(reply(sources=((LEGAL_URL, QUOTE), (WEB["url"], WEB_QUOTE))))
                result = await self.read(mistral, contradicted, [caveated, WEB])
                self.assertNotEqual(result.outcome, "uphold")
                self.assertEqual(result.verdict.status, "context")
                self.assert_neutral(result.verdict)
        snippet = {**legal_item(), "snippet_only": True}
        contradicted = handmade("contradicted", [(snippet, QUOTE), (WEB, WEB_QUOTE)])
        result = await self.read(mistral_with(reply(sources=((LEGAL_URL, QUOTE), (WEB["url"], WEB_QUOTE)))),
                                 contradicted, [snippet, WEB])
        self.assertEqual(result.verdict.status, "context")
        self.assertFalse(second_reader.official_legal(result.verdict.sources[0], UK))
        self.assertTrue(second_reader.official_legal(guard_verdict(cite("contradicted", (LEGAL_URL, QUOTE)),
                                                                   [legal_item()]).sources[0], UK))

    async def test_uphold_is_guarded_against_the_evidence_actually_shown(self):
        filler = "\n".join(f"({index}) " + "ordinary statutory wording " * 12 for index in range(1, 80))
        early = "(0) OFCOM may publish guidance about any matter in this Part."
        text = early + "\n" + filler + "\n(80) " + QUOTE + " in every case."
        long_item = legal_item(text=text)
        contradicted = guard_verdict(cite("contradicted", (LEGAL_URL, QUOTE)), [long_item, WEB])
        self.assertEqual(contradicted.status, "contradicted")
        mistral = mistral_with(reply(sources=((LEGAL_URL, "OFCOM may publish guidance about any matter in this Part"),)))
        result = await self.read(mistral, contradicted, [long_item, WEB])
        bundle = json.loads(mistral.chat.complete_async.await_args.kwargs["messages"][1]["content"])
        shown = bundle["legal_provisions"][0]["text"]
        self.assertIn(QUOTE, shown)          # the draft's quote stays in the window
        self.assertNotIn("OFCOM may publish guidance", shown)
        # A passage that exists in the provision but was trimmed out of the reader's window cannot uphold.
        self.assertEqual((result.outcome, result.verdict.status), ("guard_failed", "context"))
        self.assert_neutral(result.verdict)
        visible = await self.read(mistral_with(reply()), contradicted, [long_item, WEB])
        self.assertEqual((visible.outcome, visible.verdict.status), ("uphold", "contradicted"))

    async def test_uphold_cannot_cite_a_source_the_reader_was_not_given(self):
        other_url = "https://www.legislation.gov.uk/ukpga/2023/50/section/87/2024-06-01#section-87"
        other = legal_item(url=other_url, text="87 Exceptions\n(1) OFCOM must publish the threshold figure in full.")
        contradicted, _ = draft("contradicted", [legal_item(), other, WEB])
        mistral = mistral_with(reply(sources=((other_url, "OFCOM must publish the threshold figure in full"),)))
        result = await self.read(mistral, contradicted, [legal_item(), other, WEB])
        bundle = json.loads(mistral.chat.complete_async.await_args.kwargs["messages"][1]["content"])
        self.assertEqual([entry["url"] for entry in bundle["legal_provisions"]], [LEGAL_URL])
        self.assertEqual((result.outcome, result.verdict.status), ("guard_failed", "context"))
        self.assertEqual([source.url for source in result.verdict.sources], [LEGAL_URL])

    async def test_failure_causes_are_recorded_for_metrics(self):
        async def slow(**_):
            await asyncio.sleep(5)

        truncated = model_response(reply())
        truncated.choices[0].finish_reason = "length"
        live = PATHS["live"]
        short = second_reader.PathBudget(0.05, live.bundle_chars, live.turn_chars, live.provision_chars, False,
                                         live.max_tokens, False)
        cases = [
            (mistral_with(side_effect=slow), "timeout", "budget_model"),
            (mistral_with(side_effect=httpx.ReadTimeout("slow read")), "timeout", "sdk_ReadTimeout"),
            (mistral_with(side_effect=FailureTimeout("x")), "timeout", "sdk_FailureTimeout"),
            (mistral_with(side_effect=StatusError(504)), "timeout", "http_504"),
            (mistral_with(side_effect=StatusError(503)), "error", "http_503"),
            (mistral_with(side_effect=RuntimeError("boom")), "error", "RuntimeError"),
            (mistral_with(side_effect=[truncated]), "invalid", "length"),
            (mistral_with("{not json"), "invalid", "ValidationError"),
        ]
        with patch.dict(PATHS, {"live": short}):
            for mistral, outcome, cause in cases:
                with self.subTest(cause=cause), self.assertLogs("despatch.factcheck.second_reader", "INFO") as logs:
                    result = await self.read(mistral)
                    self.assertEqual((result.outcome, result.cause), (outcome, cause))
                    self.assertEqual(result.review, "second_read_timeout")
                    self.assert_neutral(result.verdict)
                    event = next(benchmark.parse_telemetry(line) for line in logs.output if "SECOND_READ " in line)
                    self.assertEqual((event["outcome"], event["cause"]), (outcome, cause))
                    self.assertEqual(event["stage"], "model")

        async def slow_neighbours(*_args, **_kwargs):
            await asyncio.sleep(5)

        pack = PATHS["pack"]
        with patch.dict(PATHS, {"pack": second_reader.PathBudget(0.05, pack.bundle_chars, pack.turn_chars,
                                                                 pack.provision_chars, True, pack.max_tokens, False)}), \
             patch.object(second_reader, "neighbour_context", new=slow_neighbours):
            result = await self.read(mistral_with(reply()), path="pack")
        self.assertEqual((result.outcome, result.cause), ("timeout", "budget_neighbours"))


class ReviewFixBundleTests(unittest.TestCase):
    def test_every_field_is_capped_and_the_cited_quote_survives_shrinking(self):
        middle = "\n".join(f"({index}) " + "statutory wording " * 40 for index in range(1, 60))
        text = middle + "\n(60) " + QUOTE + " always.\n" + middle
        huge = "Z" * 50_000
        item = legal_item(text=text, provision=huge, print_label=huge, unapplied_effects=[{"x": huge}])
        item["label"] = huge
        web = {**WEB, "label": huge, "publisher": huge, "date": huge, "text": WEB["text"] + huge}
        long_url = "https://www.gov.uk/" + "p" * 5_000
        far = {"url": long_url, "label": "far", "text": "far away text " * 100}
        verdict = guard_verdict(cite("contradicted", (LEGAL_URL, QUOTE), (WEB["url"], WEB_QUOTE),
                                     (long_url, "far away text far away text")), [item, web, far])
        verdict = Verdict(status="contradicted", summary=huge, conclusion=huge, sources=verdict.sources)
        claim = {"speaker": huge, "party": huge, "argument": huge, "quote": huge, "numbers": [huge] * 100}
        neighbours = [{**legal_item(url=f"{LEGAL_URL}-n{index}", text=huge), "label": huge, "neighbour": "proviso"}
                      for index in range(2)]
        for path in ("live", "pack", "deep"):
            with self.subTest(path=path):
                bundle = build_bundle(claim, {"text": huge}, verdict, [item, web, far], neighbours, path=path,
                                      sitting=SITTING + huge)
                self.assertLessEqual(len(json.dumps(bundle, ensure_ascii=False)), PATHS[path].bundle_chars)
                self.assertEqual(bundle["sitting"], SITTING)
                self.assertIn(QUOTE, bundle["legal_provisions"][0]["text"])
                self.assertNotIn(long_url, json.dumps(bundle["legal_provisions"] + bundle["other_evidence"]))
                visible = second_reader.visible_evidence(bundle, [item, web, far, *neighbours])
                self.assertIn(QUOTE, visible[0]["text"])
                self.assertTrue(all(item["url"] != long_url for item in visible))

    def test_cap_holds_for_arbitrarily_oversized_inputs(self):
        for size in (10, 1_000, 20_000, 200_000):
            blob = "word " * size
            item = legal_item(text=blob + QUOTE, provision=blob, decision=blob)
            item["label"] = blob
            verdict = Verdict(status="contradicted", summary=blob, conclusion=blob, sources=[
                worker.Source(url=LEGAL_URL, label=blob, quote=QUOTE, legal=item["legal"])])
            for path in ("live", "pack", "deep"):
                with self.subTest(size=size, path=path):
                    bundle = build_bundle({"quote": blob, "speaker": blob}, blob, verdict, [item], [], path=path,
                                          sitting=SITTING)
                    self.assertLessEqual(len(json.dumps(bundle, ensure_ascii=False)), PATHS[path].bundle_chars)


class ReviewFixNeighbourTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from despatch.factcheck.statute_fixtures import fresh_index, reset_state

        reset_state()
        fresh_index()

    async def test_references_to_another_instrument_are_never_resolved_against_the_cited_one(self):
        uk = legal_item(text="86 Threshold\n(1) Subject to section 5 of the Equality Act 2010, OFCOM must consult.\n"
                             "(2) Subject to section 6 of this Act, the figure is set by regulations.\n"
                             "(3) Except as provided by section 7 of that Act, nothing applies.\n"
                             "(4) Notwithstanding section 8(2), regulations may differ.")
        with patch("despatch.factcheck.statute.interpretation_table", return_value={}):
            found = second_reader.candidates(uk)
        self.assertEqual([candidate.ref.path for candidate in found], [("section", "6"), ("section", "8")])
        es = {"url": "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a1-10", "label": "Ley 12/2023, art. 18",
              "text": "Artículo 18\n1. Salvo lo dispuesto en el artículo 5 de la Ley 39/2015, se aplicará.\n"
                      "2. Sin perjuicio de lo dispuesto en el artículo 7 de esta ley, podrán declarar.\n"
                      "3. Salvo lo previsto en el artículo 9 del Código Penal, nada.",
              "legal": {"jurisdiction": "es", "instrument": "ley", "instrument_key": "BOE-A-2023-12203",
                        "legal_kind": "statute_es", "ref": "a1-10", "provision": "art. 18", "as_of": SITTING}}
        found = second_reader.candidates(es)
        self.assertEqual([candidate.ref.path for candidate in found if candidate.role == "proviso"], [("article", "7")])
        # The BOE block id ("a1-10") is never read as the cited article number.
        self.assertEqual(second_reader._cited_number(es["legal"]), "18")
        bill = {"url": "https://bills.parliament.uk/x#clause-2", "label": "Bill, Clause 2 (as printed 2024-05-01)",
                "text": "2 Duty\n(1) Subject to section 3 of the Data Protection Act 2018, a person must report.\n"
                        "(2) Subject to section 4, the duty lapses.",
                "legal": {"jurisdiction": "uk", "instrument": "bill", "legal_kind": "bill", "ref": "clause/2",
                          "print_id": "api:1:2:3", "print_date": "2024-05-01", "as_of": SITTING}}
        self.assertEqual([candidate.bill for candidate in second_reader.candidates(bill)], [("api:1:2:3", "clause/4")])

    async def test_uk_commencement_is_read_only_with_its_dated_heading(self):
        equality = legal_item(url="https://www.legislation.gov.uk/ukpga/2010/15/section/13/2024-06-01#section-13",
                              text="13 Direct discrimination\n(1) A person discriminates against another if...",
                              instrument_key="ukpga/2010/15", ref="section/13", provision="s. 13")
        equality["label"] = "Equality Act 2010, s. 13 (as at 2024-06-01)"
        found = second_reader.candidates(equality)
        self.assertIn(("commencement", ("section", "216")), [(c.role, c.ref.path) for c in found])
        good = legal_item(url="https://www.legislation.gov.uk/ukpga/2010/15/section/216/2024-06-01#section-216",
                          text="216 Commencement\n(1) The following provisions come into force on the day on which "
                               "this Act is passed—\n(a) section 13...")
        wrong = {**good, "text": "216 Short title\nThis Act may be cited as the Equality Act 2010."}
        later = legal_item(url=good["url"] + "-later", text=good["text"], as_of="2025-01-01")
        claim = {"quote": "Section 13 of the Equality Act is not even in force yet"}
        for found_item, expected in ((good, ["commencement"]), (wrong, []), (later, [])):
            async def resolve(_client, ref, as_of, *, deadline, found_item=found_item):
                return [found_item] if ref.path == ("section", "216") else []

            with self.subTest(text=found_item["text"][:20], as_of=found_item["legal"]["as_of"]), \
                 patch("despatch.factcheck.statute.resolve_ref", new=resolve):
                loop = asyncio.get_running_loop()
                got = await second_reader.neighbour_context(object(), claim, [equality], AS_OF,
                                                            deadline=loop.time() + 1, exclude=set())
                self.assertEqual([item["neighbour"] for item in got], expected)
        named = legal_item(text="86 Threshold\n(1) This section comes into force in accordance with section 240.")
        roles = [(c.role, c.ref.path, c.named) for c in second_reader.candidates(named)]
        self.assertIn(("commencement", ("section", "240"), True), roles)
        elsewhere = legal_item(text="86 Threshold\n(1) This section comes into force in accordance with section 4 "
                                    "of the Online Safety Act 2021.")
        self.assertNotIn("commencement", [c.role for c in second_reader.candidates(elsewhere)])

    async def test_es_entry_into_force_is_verified_on_dated_blocks_not_the_last_index_entry(self):
        boe_item = {"url": "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#a18",
                    "label": "Ley 12/2023, art. 18 (texto vigente a 2024-06-01)",
                    "text": "Artículo 18\n1. Las Administraciones podrán declarar zonas.",
                    "legal": {"jurisdiction": "es", "instrument": "ley", "instrument_key": "BOE-A-2023-12203",
                              "legal_kind": "statute_es", "ref": "a18", "provision": "art. 18", "as_of": SITTING}}
        entry = {"url": "https://www.boe.es/buscar/act.php?id=BOE-A-2023-12203#df-2", "label": "Ley 12/2023, DF 2ª",
                 "text": "Disposición final segunda. Entrada en vigor.\nEsta ley entrará en vigor al día siguiente.",
                 "legal": {"jurisdiction": "es", "as_of": SITTING, "legal_kind": "statute_es"}}
        modification = {**entry, "url": entry["url"].replace("df-2", "df-3"),
                        "text": "Disposición final tercera. Modificación de la Ley 29/1994.\nSe modifica..."}
        mislabelled = {**entry, "url": entry["url"].replace("df-2", "df"),
                       "text": "Disposición final segunda. Entrada en vigor.\n(block served for another title)"}
        dated = {("disposicion", "final", "4"): [],   # added after the sitting: absent at the sitting date
                 ("disposicion", "final", "3"): [modification],
                 ("disposicion", "final", "2"): [entry],
                 ("disposicion", "final", "1"): [mislabelled]}
        seen = []

        async def resolve(_client, ref, as_of, *, deadline):
            seen.append(ref.path)
            self.assertEqual(as_of.date, SITTING)
            return dated.get(ref.path, [])

        blocks = [{"id": "df", "titulo": "Disposición final primera"}, {"id": "df-2", "titulo": "Disposición final segunda"},
                  {"id": "df-3", "titulo": "Disposición final tercera"}, {"id": "df-4", "titulo": "Disposición final cuarta"}]
        with patch("despatch.factcheck.statute.boe.indice", new=AsyncMock(return_value=blocks)), \
             patch("despatch.factcheck.statute.resolve_ref", new=resolve):
            loop = asyncio.get_running_loop()
            got = await second_reader.neighbour_context(object(), {"quote": "la ley ya está en vigor"}, [boe_item],
                                                        AS_OF, deadline=loop.time() + 1, exclude=set())
        self.assertEqual([(item["neighbour"], item["url"]) for item in got], [("commencement", entry["url"])])
        finals = [path for path in seen if path[0] == "disposicion"]
        self.assertEqual(finals, [("disposicion", "final", "4"), ("disposicion", "final", "3"),
                                  ("disposicion", "final", "2")])  # at most three probes, latest first
        self.assertFalse(second_reader._heading_is(mislabelled, ("disposicion", "final", "1")))

    async def test_a_bill_proviso_comes_from_the_same_dated_print_through_the_index(self):
        from despatch.factcheck.statute import index

        printed = {"print_id": "api:4125:1:2", "bill_key": "bill:uk:4125", "jurisdiction": "uk", "house": "Lords",
                   "label": "HL Bill 40", "source": "api", "format": "akn", "publication_id": "1", "document_id": "2",
                   "group_key": "Lords|2024-05-20|hl bill 40|as introduced", "display_date": "2024-05-20",
                   "url": "https://bills-api.parliament.uk/api/v1/Publications/1/Documents/2/Download",
                   "title": "Civil Aviation Bill [HL]"}
        clauses = [{"ref": f"clause/{n}", "heading": heading, "text": text, "ord": n, "publisher": "UK Parliament Bills",
                    "url": f"https://bills-api.parliament.uk/api/v1/Publications/1/Documents/2/Download#clause-{n}"}
                   for n, heading, text in ((2, "Duty", "(1) Subject to section 4, an operator must publish charges."),
                                            (4, "Exemptions", "(1) The duty in section 2 does not apply to small airports."))]
        index.store_print(printed, clauses)
        from despatch.factcheck.statute import bill_evidence

        cited = bill_evidence.clause_item(clauses[0], printed, AS_OF, how="ref")
        loop = asyncio.get_running_loop()
        got = await second_reader.neighbour_context(None, {"quote": "Clause 2 makes every airport publish"}, [cited],
                                                    AS_OF, deadline=loop.time() + 1, exclude={cited["url"]})
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["neighbour"], got[0]["legal"]["ref"], got[0]["legal"]["print_id"]),
                         ("proviso", "clause/4", "api:4125:1:2"))
        self.assertIn("small airports", got[0]["text"])
        self.assertEqual(got[0]["legal"]["print_date"], cited["legal"]["print_date"])
        # A print dated after the sitting is never read, even if the cited item claims it.
        early = AsOf("2024-05-01", False, "date")
        later = await second_reader.neighbour_context(None, {}, [{**cited, "legal": {**cited["legal"], "as_of": "2024-05-01"}}],
                                                      early, deadline=loop.time() + 1, exclude=set())
        self.assertEqual(later, [])


class NeighbourBreakerTests(unittest.IsolatedAsyncioTestCase):
    """Cold neighbour lookups under the second reader's own sub-budget never trip the shared connector breaker."""

    URL = "https://www.legislation.gov.uk/ukpga/2023/50/section/86/2024-06-01/data.xml"

    def setUp(self):
        from despatch.factcheck.statute_fixtures import fresh_index, reset_state

        reset_state()
        fresh_index()

    async def get(self, handler, *, deadline_s=None, local=False):
        from despatch.factcheck.statute import http as statute_http

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            loop = asyncio.get_running_loop()
            deadline = None if deadline_s is None else loop.time() + deadline_s
            if local:
                with statute_http.local_budget():
                    return await statute_http.bounded_get(client, self.URL, accept="application/xml", max_bytes=64,
                                                          hosts=(statute_http.LEGISLATION_HOST,), deadline=deadline)
            return await statute_http.bounded_get(client, self.URL, accept="application/xml", max_bytes=64,
                                                  hosts=(statute_http.LEGISLATION_HOST,), deadline=deadline)

    async def test_a_sub_budget_timeout_is_budget_but_genuine_failures_still_count(self):
        from despatch.factcheck.statute import http as statute_http

        def timeout(request):
            raise httpx.ReadTimeout("slow", request=request)

        breaker = statute_http.breaker_for(statute_http.LEGISLATION_HOST)
        for _ in range(5):
            result = await self.get(timeout, deadline_s=0.5, local=True)
            self.assertEqual(result.reason, "budget")
        self.assertEqual((breaker.failures, breaker.is_open), (0, False))
        # The full connector timeout (no shorter sub-budget) is a genuine host timeout, inside the scope or not.
        self.assertEqual((await self.get(timeout, local=True)).reason, "timeout")
        self.assertEqual(breaker.failures, 1)
        # The same clamped timeout on the live path (outside the scope) keeps counting as before.
        self.assertEqual((await self.get(timeout, deadline_s=0.5)).reason, "timeout")
        self.assertEqual(breaker.failures, 2)
        # A 5xx is host health whatever the budget.
        self.assertEqual((await self.get(lambda request: httpx.Response(503), deadline_s=0.5, local=True)).status, 503)
        self.assertTrue(breaker.is_open)

    async def test_neighbour_cancellation_cleans_up_tasks_and_leaves_the_breaker_alone(self):
        from despatch.factcheck.statute import http as statute_http

        started = []

        class Hanging(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                started.append(request.url.path)
                await asyncio.sleep(30)
                return httpx.Response(200)

        breaker = statute_http.breaker_for(statute_http.LEGISLATION_HOST)
        before = asyncio.all_tasks()
        pack = PATHS["pack"]
        mistral = mistral_with(reply())
        with patch("despatch.factcheck.statute.interpretation_table", return_value={("ukpga", 2023, 50): "236"}), \
             patch.object(second_reader, "NEIGHBOUR_BUDGET_S", 0.2):
            async with httpx.AsyncClient(transport=Hanging()) as client:
                verdict, evidence = draft()
                result = await second_read(client, mistral, {"id": "c_n", "quote": "the threshold figure"},
                                           {"text": "turn"}, verdict, evidence, path="pack", pack=UK, as_of=AS_OF)
        self.assertTrue(started)                       # the cold neighbour fetches really started
        self.assertEqual(result.neighbours, 0)         # and were cancelled at the sub-budget
        self.assertEqual(result.outcome, "uphold")     # the read itself went ahead without them
        self.assertLess(result.neighbour_s, 1.0)
        await asyncio.sleep(0)
        self.assertEqual({task for task in asyncio.all_tasks() - before if not task.done()}, set())
        self.assertEqual((breaker.failures, breaker.is_open, breaker._probing), (0, False, False))
        self.assertEqual(pack, PATHS["pack"])


class ReviewFixWorkerTests(unittest.IsolatedAsyncioTestCase):
    SESSION = WorkerTests.SESSION
    setUp = WorkerTests.setUp
    official = WorkerTests.official
    run_process = WorkerTests.run_process
    assert_no_unreviewed_negative = WorkerTests.assert_no_unreviewed_negative

    async def test_stage2_fallback_editor_legal_negative_is_neutralised_through_process(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        side_effect=RuntimeError("primary down"))
        posted = await self.run_process([*self.official(), quick, primary], mistral_with(reply("soften", "context")))
        final = posted[-1]
        self.assertEqual((final["status"], final["final"]), ("context", True))
        self.assertEqual(final["summary"], check_message("legal_unconfirmed"))
        self.assertTrue(final["conclusion"].startswith("s. 86: “OFCOM must carry out"))
        self.assertNotIn("review", final)
        self.assert_no_unreviewed_negative(posted)

    async def test_stage2_fallback_negative_after_a_non_legal_quick_also_loses_its_prose(self):
        responses = [cite("context", (WEB["url"], WEB_QUOTE), summary="Editor context", conclusion="Editor context."),
                     cite("misleading", (LEGAL_URL, QUOTE))]
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock, side_effect=responses)
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        side_effect=RuntimeError("primary down"))
        mistral = mistral_with()
        with patch("despatch.factcheck.worker.library.library_evidence", new_callable=AsyncMock, return_value=[WEB]):
            posted = await self.run_process([*self.official()[:1], *self.official()[2:], quick, primary], mistral)
        final = posted[-1]
        self.assertEqual((final["status"], final["final"]), ("context", True))
        self.assertEqual(final["summary"], check_message("legal_unconfirmed"))
        self.assertTrue(final["conclusion"].startswith("s. 86: “"))
        mistral.chat.complete_async.assert_not_awaited()   # demoted before any trigger: no read, no hold
        self.assert_no_unreviewed_negative(posted)

    async def test_live_trigger_telemetry_counts_every_triggered_claim_not_only_upheld_ones(self):
        quick = patch("despatch.factcheck.worker.run_fast_editor", new_callable=AsyncMock,
                      return_value=cite("contradicted", (LEGAL_URL, QUOTE)))
        primary = patch("despatch.factcheck.worker.run_primary_editor", new_callable=AsyncMock,
                        return_value=cite("supported", (LEGAL_URL, QUOTE)))
        with self.assertLogs("despatch.factcheck.second_reader", "INFO") as logs:
            await self.run_process([*self.official(), quick, primary], mistral_with(reply("soften", "context")))
        stage2 = [benchmark.parse_telemetry(line) for line in logs.output if "LEGAL_STAGE2 " in line]
        self.assertEqual(len(stage2), 1)
        self.assertEqual((stage2[0]["upheld"], stage2[0]["flip"], stage2[0]["to_supported"],
                          stage2[0]["draft_to_supported"], stage2[0]["outcome"]), (False, False, False, True, "soften"))
        self.assertFalse(any("LEGAL_FLIP " in line for line in logs.output))


class SourcePolicyTests(unittest.TestCase):
    def test_a_source_policy_demotion_of_a_legal_negative_is_neutral(self):
        snippet = {**legal_item(), "snippet_only": True}
        verdict = handmade("contradicted", [(snippet, QUOTE)])
        demoted = worker.apply_source_policy(verdict, UK, language="en")
        self.assertEqual(demoted.status, "context")
        self.assertEqual(demoted.summary, check_message("legal_unconfirmed"))
        self.assertTrue(demoted.conclusion.startswith("s. 86: “"))
        plain = Verdict(status="supported", summary="Plain", conclusion="Plain.",
                        sources=[worker.Source(url=WEB["url"], label="x", quote=WEB_QUOTE, snippet_only=True)])
        self.assertEqual(worker.apply_source_policy(plain, UK).summary, "Plain")  # non-legal: wording unchanged


if __name__ == "__main__":
    unittest.main()
