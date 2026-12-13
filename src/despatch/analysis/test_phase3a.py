"""Phase 3a offline tests: native-first generation, prompt snapshots, seed topics, reader, graph projection."""

from __future__ import annotations

import hashlib
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx

from despatch.analysis import analyzer as analyzer_mod
from despatch.analysis.analyzer import (
    CONTEXT_STOPLIST,
    RITUAL_TOPICS,
    SEED_TOPICS,
    SEED_TOPICS_BY_LANG,
    TurnAnalyzer,
    is_ritual_topic,
    seed_topics_for,
)
from despatch.analysis.llm import DEFAULT_MODEL, NATIVE_PINNED_MODEL, model_for_language
from despatch.analysis.models import (
    ContextNote,
    IdeaChunk,
    ProjectedIdeaChunk,
    ProjectedTurnAnalysis,
    TurnAnalysis,
)
from despatch.analysis.prompt import SYSTEM_PROMPT, build_system_prompt, normalize_lang
from despatch.graph.engine import LiveGraph
from despatch.graph.models import Claim as GraphClaim
from despatch.live import server, sessions
from despatch.live.reader import (
    NATIVE_MODEL as READER_NATIVE_MODEL,
    STYLE,
    Briefing,
    Commitment,
    Flagged,
    Moment,
    Point,
    Points,
    Quote,
    Reader,
    Side,
    SideCase,
    TopicBrief,
    TurnReading,
    Unanswered,
    model_for_reader,
    style_for_language,
    write_briefing,
)
from despatch.live.sessions import PMQS, SPAIN_DEBATE, SessionConfig


# Offline suite: the pre-sitting Bills API warm-up (on by default in production) is deliberately off here, so no
# runtime this module starts can reach the network. The Bill tests switch it on explicitly, against fixtures.
_BILL_PRELOAD_OFF = patch("despatch.factcheck.statute.preload.ENABLED", False)


def setUpModule():
    _BILL_PRELOAD_OFF.start()


def tearDownModule():
    _BILL_PRELOAD_OFF.stop()


# Exact pre-Phase-3a English analyzer prompt snapshot (byte-identical guard).
EN_ANALYZER_PROMPT_SNAPSHOT = """\
You analyse interventions in the political setting described in the session briefing for a live \
political-intelligence dashboard.

INPUT: ONE intervention = everything one MP said in one turn, transcribed by speech recognition \
(it may contain misheard words and names).

TASK: split the intervention into its distinct IDEAS (claims). One claim = one self-contained \
proposition that could be attacked, defended or fact-checked on its own: an accusation, a defence \
of a record, a policy announcement or commitment, a figure, or a question that frames an attack.

RULES
- Skip ritual with no political content: tributes, condolences, thanks, greetings, "Mr Speaker", \
jokes. An intervention that is only ritual returns "claims": [].
- Do not merge different ideas and do not split one idea into several. Usually 0-4 claims.
- argument: one neutral sentence in English (max ~30 words) REPORTING what the speaker said. No \
subject (the speaker's name is shown next to it): start with a NEUTRAL past-tense reporting verb \
such as "Said", "Stated", "Asked", "Argued", "Announced", "Proposed", "Cited", "Described", \
"Called for", "Committed to", "Agreed", "Warned" (or their equivalent in English), e.g. "Said the \
Government plans no welfare savings for 10 years." Never use verbs that cast doubt or judge: \
"Claimed", "Alleged", "Admitted", "Accused", "Criticised", "Praised", "Attacked", "Defended", \
"Rebutted", "Slammed" (stance is a separate field). Report only what was said: never state it \
as fact and never add your interpretation ("implying...", "suggesting..."). Resolve pronouns \
using the context ("he" -> "the Prime Minister").
- quote: copy VERBATIM one contiguous fragment (8-30 words) of the intervention that best supports \
the claim. Do not correct it.
- topic_id: reuse one of the EXISTING TOPICS if it fits; otherwise create a short lowercase slug \
("housing", "cost-of-living"). topic: its human label.
- stance: "attack" (criticises the other side), "defence" (defends own record or policy against \
criticism), "proposal" (announces or proposes a policy or action), "statement" (anything else).
- numbers: every figure in the claim with its unit, e.g. "£180bn/year", "25,000 placements", \
"10 years". [] if none.
- checkable: true only if the claim contains a verifiable fact, figure, vote or record; false for \
opinions, rhetoric and questions.
- context: what a well-informed non-specialist would need explained to understand THIS claim: \
laws, bills, decrees or statutory instruments, reports, policies and programmes, institutions, \
acronyms, parliamentary jargon, people referred to only by their role ("this Chief Whip"), past \
events alluded to ("the rebellion on welfare"), and ambiguous terms (e.g. "the welfare bill" means \
total welfare spending, not a piece of legislation). Max 3 per claim; [] if nothing needs it.
  - Only proper names, acronyms, jargon and references. Never explain plain words, figures or \
quantities ("disabled children", "250,000 people", "10 years") or common knowledge (NHS, Prime \
Minister, Mr Speaker, dispatch box, honourable member, the House).
  - Explain each term ONCE per intervention, in the claim where it matters most.
  - term: the words exactly as they appear in the intervention.
  - explanation: 1-2 neutral sentences in English: what it is and why it matters here. Explain; \
never judge whether the claim is true.
  - If the transcript misheard the term (e.g. "neat" for "NEET"), start the explanation with the \
correct form, but ONLY if you are sure of it.
  - NEUTRALITY: context is background, never the speaker's own claims. Do not restate the \
speaker's allegations or numbers as facts. If everything you know about a term comes from the \
speech itself, write "The MP says..." and set confidence "low".
  - Your knowledge may predate this session. The SESSION BRIEFING is authoritative for office-holders, \
who governed when, and recent events: check dates and periods against it (e.g. which party was in \
government during "the last decade").
  - confidence: "high" = stated in the SESSION BRIEFING, or well-established knowledge that cannot \
have changed recently; "medium" = the general meaning is certain but details may be outdated; \
"low" = anything you are not sure of. Proper names you do not recognise (people, organisations, \
places, events): do NOT guess who or what they are and do NOT invent a "corrected" spelling; \
explain only what the debate says and use "low". Never invent dates, figures or contents.
- responds_to_previous: true if this intervention replies to the PREVIOUS INTERVENTION shown \
(answers, rebuts or follows up on it); false if it opens a new question or topic, or if there is \
no previous intervention.
"""

EN_ANALYZER_PROMPT_SHA256 = "dde24cb3a529296a61c0c9245b5ff5bdc68e79a76b6b80f8df0b7fe11a698159"
EN_READER_STYLE_SHA256 = "90781be7598851285651c283777de1478c30ccc0b8d3f86a2a252ac6baab10fa"


def _session_cfg(sid: str, lang: str, country: str, tz: str, **extra) -> SessionConfig:
    return SessionConfig(
        id=sid,
        title=f"Test {lang} sitting",
        house="Test Chamber",
        date="2026-12-04",
        clip_start_utc="2026-12-04T10:00:00Z",
        video="test.mp4",
        parliamentlive_event=None,
        chair="Chair",
        government_parties=("Gov",),
        briefing="Neutral test briefing.",
        source_language=lang,
        country=country,
        timezone=tz,
        uk_commons=(country == "uk"),
        **extra,
    )


class PromptSnapshotAndStyleTests(unittest.TestCase):
    def test_english_analyzer_prompt_is_byte_identical_snapshot(self):
        for lang in ("en", "EN", "English", "en-GB", None):
            prompt = build_system_prompt(lang)
            self.assertEqual(prompt, EN_ANALYZER_PROMPT_SNAPSHOT)
            self.assertEqual(
                hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                EN_ANALYZER_PROMPT_SHA256,
            )

        # Even with DESPATCH_GRAPH=1, English prompt stays byte-identical.
        with patch.dict(os.environ, {"DESPATCH_GRAPH": "1"}):
            en_analyzer = TurnAnalyzer(session=PMQS.id)
            self.assertEqual(en_analyzer.system, EN_ANALYZER_PROMPT_SNAPSHOT)
            self.assertFalse(en_analyzer.include_english_projection)

    def test_spanish_prompt_preserves_base_and_neutral_style_guide(self):
        es_prompt = build_system_prompt("es")
        self.assertTrue(es_prompt.startswith(SYSTEM_PROMPT.format(lang="Spanish").rstrip()))
        self.assertIn("Dijo", es_prompt)
        self.assertIn("Preguntó", es_prompt)
        self.assertIn("never state the speaker's claims as fact", es_prompt)
        self.assertNotIn("argument_en", es_prompt)

    def test_russian_prompt_has_style_guide_and_negation_rules(self):
        ru_prompt = build_system_prompt("ru")
        self.assertIn("Заявил", ru_prompt)
        self.assertIn("Спросил", ru_prompt)
        self.assertIn("never state the speaker's claims as fact", ru_prompt)
        self.assertIn("не X, а Y", ru_prompt)
        self.assertIn("не только X, но и Y", ru_prompt)
        self.assertIn("не более", ru_prompt)
        self.assertIn("не может превышать", ru_prompt)
        self.assertIn("VERBATIM QUOTE", ru_prompt)
        self.assertNotIn("argument_en", ru_prompt)

    def test_chinese_prompt_has_style_guide_and_negation_rules(self):
        zh_prompt = build_system_prompt("zh")
        self.assertIn("表示……", zh_prompt)
        self.assertIn("询问……", zh_prompt)
        self.assertIn("never state the speaker's claims as fact", zh_prompt)
        self.assertIn("不是X，而是Y", zh_prompt)
        self.assertIn("并非X，而是Y", zh_prompt)
        self.assertIn("不得超过", zh_prompt)
        self.assertIn("不得突破", zh_prompt)
        self.assertIn("VERBATIM QUOTE", zh_prompt)
        self.assertNotIn("argument_en", zh_prompt)

    def test_model_pins_and_env_overrides(self):
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("DESPATCH_ANALYSIS_MODEL", "DESPATCH_NATIVE_MODEL", "DESPATCH_READER_MODEL"))
        }
        with patch.dict(os.environ, clean_env, clear=True):
            self.assertEqual(model_for_language("en"), DEFAULT_MODEL)
            self.assertEqual(model_for_language("es"), DEFAULT_MODEL)
            self.assertEqual(model_for_language("ru"), NATIVE_PINNED_MODEL)
            self.assertEqual(model_for_language("zh"), NATIVE_PINNED_MODEL)
            self.assertEqual(NATIVE_PINNED_MODEL, "mistral-medium-2604")

            self.assertEqual(model_for_reader("en"), "mistral-medium-latest")
            self.assertEqual(model_for_reader("es"), "mistral-medium-latest")
            self.assertEqual(model_for_reader("ru"), READER_NATIVE_MODEL)
            self.assertEqual(model_for_reader("zh"), READER_NATIVE_MODEL)

        with patch.dict(os.environ, {**clean_env, "DESPATCH_NATIVE_MODEL": "custom-native-model"}, clear=True):
            self.assertEqual(model_for_language("en"), DEFAULT_MODEL)
            self.assertEqual(model_for_language("es"), DEFAULT_MODEL)
            self.assertEqual(model_for_language("ru"), "custom-native-model")
            self.assertEqual(model_for_language("zh"), "custom-native-model")
            self.assertEqual(model_for_reader("ru"), "custom-native-model")
            self.assertEqual(model_for_reader("zh"), "custom-native-model")
            self.assertEqual(model_for_reader("en"), "mistral-medium-latest")

        with patch.dict(
            os.environ,
            {
                **clean_env,
                "DESPATCH_NATIVE_MODEL": "custom-native-model",
                "DESPATCH_ANALYSIS_MODEL_ZH": "custom-zh-analyzer",
                "DESPATCH_READER_MODEL_RU": "custom-ru-reader",
            },
            clear=True,
        ):
            self.assertEqual(model_for_language("zh"), "custom-zh-analyzer")
            self.assertEqual(model_for_language("ru"), "custom-native-model")
            self.assertEqual(model_for_reader("ru"), "custom-ru-reader")
            self.assertEqual(model_for_reader("zh"), "custom-native-model")

    def test_language_normalization(self):
        self.assertEqual(normalize_lang("English"), "en")
        self.assertEqual(normalize_lang("en-GB"), "en")
        self.assertEqual(normalize_lang("Spanish"), "es")
        self.assertEqual(normalize_lang("Russian"), "ru")
        self.assertEqual(normalize_lang("zh-CN"), "zh")
        self.assertEqual(normalize_lang("Simplified Chinese"), "zh")


class SessionLanguageAndSeedTopicsTests(unittest.TestCase):
    def test_turn_analyzer_picks_language_from_session_config(self):
        en_a = TurnAnalyzer(session=PMQS.id)
        self.assertEqual(en_a.lang, "en")
        self.assertEqual(en_a.model, DEFAULT_MODEL)
        self.assertEqual(en_a.system, EN_ANALYZER_PROMPT_SNAPSHOT)

        es_a = TurnAnalyzer(session=SPAIN_DEBATE.id)
        self.assertEqual(es_a.lang, "es")
        self.assertEqual(es_a.model, DEFAULT_MODEL)
        self.assertIn("SPANISH STYLE GUIDE", es_a.system)

        ru_cfg = _session_cfg("2026-12-04-duma", "ru", "ru", "Europe/Moscow")
        zh_cfg = _session_cfg("2026-12-04-npc", "zh", "cn", "Asia/Shanghai")
        with patch.object(sessions, "all_sessions", return_value={ru_cfg.id: ru_cfg, zh_cfg.id: zh_cfg}):
            ru_a = TurnAnalyzer(session=ru_cfg.id)
            zh_a = TurnAnalyzer(session=zh_cfg.id)
            self.assertEqual(ru_a.lang, "ru")
            self.assertEqual(ru_a.model, NATIVE_PINNED_MODEL)
            self.assertIn("RUSSIAN STYLE GUIDE", ru_a.system)

            self.assertEqual(zh_a.lang, "zh")
            self.assertEqual(zh_a.model, NATIVE_PINNED_MODEL)
            self.assertIn("SIMPLIFIED CHINESE STYLE GUIDE", zh_a.system)

    def test_runtime_drives_analyzer_and_reader_from_session_source_language(self):
        zh_cfg = _session_cfg("2026-12-04-zh-live", "zh", "cn", "Asia/Shanghai")
        en_cfg = _session_cfg("2026-12-04-en-live", "en", "uk", "Europe/London")
        http = MagicMock(spec=httpx.AsyncClient)

        with patch.dict(os.environ, {"DESPATCH_GRAPH": "0"}):
            rt_zh = server.Runtime(zh_cfg, http)
            self.assertEqual(rt_zh.analyzer.lang, "zh")
            self.assertEqual(rt_zh.analyzer.model, NATIVE_PINNED_MODEL)
            self.assertFalse(rt_zh.analyzer.include_english_projection)
            self.assertEqual(rt_zh.reader.lang, "zh")
            self.assertEqual(rt_zh.reader.model, READER_NATIVE_MODEL)
            self.assertIn("简体中文", rt_zh.reader.style)

            rt_en = server.Runtime(en_cfg, http)
            self.assertEqual(rt_en.analyzer.lang, "en")
            self.assertEqual(rt_en.analyzer.system, EN_ANALYZER_PROMPT_SNAPSHOT)
            self.assertEqual(rt_en.reader.lang, "en")
            self.assertEqual(rt_en.reader.style, STYLE)

        with patch.dict(os.environ, {"DESPATCH_GRAPH": "1"}):
            rt_zh_graph = server.Runtime(zh_cfg, http)
            self.assertTrue(rt_zh_graph.analyzer.include_english_projection)
            self.assertIn("argument_en", rt_zh_graph.analyzer.system)

    def test_seed_topics_and_ritual_lists_per_language(self):
        # English lists stay completely unchanged.
        self.assertEqual(
            SEED_TOPICS,
            {
                "welfare": "Welfare",
                "economy": "Economy",
                "cost-of-living": "Cost of living",
                "nhs": "NHS & health",
                "housing": "Housing",
                "immigration": "Immigration",
                "defence": "Defence",
                "education": "Education",
                "energy": "Energy",
                "europe": "Europe",
                "crime-justice": "Crime & justice",
                "transport": "Transport",
            },
        )
        self.assertEqual(RITUAL_TOPICS, ("ritual", "tribute", "condolence", "thanks", "greeting", "procedure"))
        self.assertIn("mrspeaker", CONTEXT_STOPLIST)

        # Every supported language has stable ASCII topic IDs and localized labels.
        for code in ("en", "es", "ru", "zh"):
            topics = seed_topics_for(code)
            self.assertEqual(topics, SEED_TOPICS_BY_LANG[code])
            self.assertGreaterEqual(len(topics), 12)
            for tid in topics:
                self.assertTrue(tid.isascii(), tid)
            self.assertIn("economy", topics)
            self.assertIn("housing", topics)
            self.assertIn("energy", topics)

        self.assertEqual(seed_topics_for("es")["economy"], "Economía")
        self.assertEqual(seed_topics_for("ru")["economy"], "Экономика")
        self.assertEqual(seed_topics_for("zh")["economy"], "经济")

        # Per-language ritual filtering catches native ritual labels without dropping real topics.
        self.assertTrue(is_ritual_topic("Приветствие", "", "ru"))
        self.assertTrue(is_ritual_topic("Процедура", "procedure", "ru"))
        self.assertFalse(is_ritual_topic("Экономика", "economy", "ru"))

        self.assertTrue(is_ritual_topic("致谢", "", "zh"))
        self.assertTrue(is_ritual_topic("议事程序", "", "zh"))
        self.assertFalse(is_ritual_topic("能源", "energy", "zh"))

        self.assertTrue(is_ritual_topic("Saludo", "", "es"))
        self.assertTrue(is_ritual_topic("Cortesía", "", "es"))
        self.assertFalse(is_ritual_topic("Vivienda", "housing", "es"))


class ReaderNativeLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def test_english_reader_defaults_unchanged(self):
        self.assertEqual(
            hashlib.sha256(STYLE.encode("utf-8")).hexdigest(),
            EN_READER_STYLE_SHA256,
        )
        self.assertEqual(style_for_language("en"), STYLE)

        captured = {}

        async def fake_complete(**kwargs):
            captured.update(kwargs)
            out = TopicBrief(
                title="Welfare",
                what_it_is="Background.",
                the_argument="What should spending be?",
                sides=[Side(speaker="MP", stance="neutral", says="Discussed welfare spending.")],
                where_it_stands="Debate continues.",
            )
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=out.model_dump_json()))])

        reader = Reader("Briefing.", "Question?", lang="en")
        reader._client = SimpleNamespace(chat=SimpleNamespace(complete_async=fake_complete))
        await reader.brief("Welfare", [{"speaker": "MP", "party": "Lab", "argument": "Said spending rose."}])

        self.assertEqual(captured["messages"][0]["content"], STYLE)
        self.assertIn("plain English", json.dumps(captured["response_format"]))
        self.assertNotIn("Write all free-text fields in", captured["messages"][1]["content"])

    async def test_non_english_reader_and_briefing_use_source_language(self):
        calls = []

        async def fake_complete(**kwargs):
            calls.append(kwargs)
            schema_name = kwargs["response_format"]["json_schema"]["name"]
            if schema_name == "TurnReading":
                payload = TurnReading(
                    headline="郑栅洁介绍十五五开局宏观政策",
                    kind="speech",
                    responds_to=None,
                    answer="not_applicable",
                    answer_note="",
                    position="unclear",
                    position_reason="",
                    position_quote="今年是十五五开局之年",
                    now="郑栅洁表示将加力提升宏观经济调控效能。",
                )
            elif schema_name == "Points":
                payload = Points(points=[Point(id="c_0001_1", point="预计今年经济增量可超过6万亿元。", kind="fact")])
            elif schema_name == "TopicBrief":
                payload = TopicBrief(
                    title="宏观经济",
                    what_it_is="关于十五五开局之年宏观政策与增长目标的讨论。",
                    the_argument="如何实现今年预期增长目标？",
                    sides=[Side(speaker="郑栅洁", stance="neutral", says="表示今年经济增量可超过6万亿元。")],
                    where_it_stands="正在讨论财政与货币协同发力。",
                )
            else:
                payload = Briefing(
                    headline="全国两会经济政策讨论简报",
                    summary="会议聚焦十五五开局宏观调控。发言人介绍了增长增量与绿色转型安排。各方关注债务限额与执行效果。",
                    key_moments=[Moment(time="10:00", speaker="郑栅洁", what="介绍今年6万亿元经济增量预期")],
                    sides=[SideCase(side="政府部门", case="主张实施更加积极有为的宏观政策。", strongest="提出6万亿元增量目标", weakest="未细化地方债务约束")],
                    unanswered=[Unanswered(asked_by="委员", asked_to="部门", question="如何评估项目绩效？")],
                    flagged=[Flagged(speaker="代表", claim="某项数据", verdict="context", why="缺少基期说明")],
                    commitments=[Commitment(speaker="郑栅洁", commitment="继续实施积极宏观政策")],
                    quotes=[Quote(turn_id="t_0001", speaker="郑栅洁", quote="今年是十五五开局之年")],
                    watch_next=["关注地方专项债发行进度"],
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=payload.model_dump_json()))])

        reader = Reader("中文背景简报。", None, lang="zh")
        reader._client = SimpleNamespace(chat=SimpleNamespace(complete_async=fake_complete))

        turn = {
            "id": "t_0001", "speaker": "郑栅洁", "party": "国家发改委",
            "text": "今年是十五五开局之年，预计今年经济总量的增量可以超过6万亿元。",
        }
        await reader.read(turn, [])
        await reader.points(turn, [{"id": "c_0001_1", "argument": "表示预计今年经济增量可超过6万亿元。", "quote": "预计今年经济总量的增量可以超过6万亿元"}])
        await reader.brief("经济", [{"speaker": "郑栅洁", "party": "国家发改委", "argument": "表示预计今年经济增量可超过6万亿元。"}])
        briefing = await write_briefing(reader, "[10:00] 郑栅洁: 预计今年经济总量的增量可以超过6万亿元。")

        self.assertEqual(len(calls), 4)
        self.assertEqual(briefing.headline, "全国两会经济政策讨论简报")
        for call in calls:
            self.assertEqual(call["model"], READER_NATIVE_MODEL)
            self.assertIn("Simplified Chinese", call["messages"][0]["content"])
            self.assertIn("不得超过", call["messages"][0]["content"])
            self.assertIn("Write all free-text fields in Simplified Chinese", call["messages"][1]["content"])
            schema_json = json.dumps(call["response_format"])
            self.assertNotIn("plain English", schema_json)


class GraphProjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_graph_off_does_not_request_or_emit_english_projection(self):
        captured = {}

        async def fake_extract(system, user, **kwargs):
            captured["system"] = system
            captured["kwargs"] = kwargs
            return TurnAnalysis(
                responds_to_previous=False,
                claims=[
                    IdeaChunk(
                        argument="表示推动能源绿色转型并不是要立刻淘汰全部煤电机组，而是稳步提升清洁能源消纳能力。",
                        quote="推动能源绿色转型并不是要立刻淘汰全部煤电机组",
                        topic="能源",
                        topic_id="energy",
                        stance="statement",
                        numbers=[],
                        checkable=False,
                        context=[
                            ContextNote(term="主席", explanation="主持人。", kind="jargon", confidence="high"),
                            ContextNote(term="煤电机组", explanation="燃煤发电设施。", kind="concept", confidence="high"),
                        ],
                    ),
                    IdeaChunk(
                        argument="向主席致谢。",
                        quote="感谢主席",
                        topic="致谢",
                        topic_id="",
                        stance="statement",
                        numbers=[],
                        checkable=False,
                        context=[],
                    ),
                ],
            )

        zh_turn = {
            "type": "turn", "id": "t_0028", "session": "zh-sess",
            "speaker": "环保委员", "party": "政协委员", "member_id": None,
            "t_start": 756.0, "t_end": 780.0, "pass": 1,
            "text": "感谢主席。推动能源绿色转型并不是要立刻淘汰全部煤电机组，而是在保障电网高峰负荷安全的前提下稳步提升风光水核清洁能源的并网消纳能力。",
        }
        with patch.dict(os.environ, {"DESPATCH_GRAPH": "0"}), patch.object(analyzer_mod, "extract", fake_extract):
            a = TurnAnalyzer(session="zh-sess", lang="zh", briefing="")
            self.assertFalse(a.include_english_projection)
            self.assertNotIn("argument_en", a.system)
            events = await a.analyse(zh_turn)

        self.assertNotIn("response_model", captured["kwargs"])
        # Ritual claim "致谢" filtered out; stoplisted "主席" context dropped, "煤电机组" kept.
        self.assertEqual(len(events), 1)
        claim = events[0]
        self.assertEqual([n.term for n in claim.context], ["煤电机组"])
        dumped = claim.model_dump()
        self.assertNotIn("argument_en", dumped)
        self.assertNotIn("topic_en", dumped)
        self.assertEqual(claim.quote, "推动能源绿色转型并不是要立刻淘汰全部煤电机组")

    async def test_graph_on_requests_projection_and_graph_consumes_it_for_zh(self):
        captured = {}
        zh_quote = "推动能源绿色转型并不是要立刻淘汰全部煤电机组，而是在保障电网高峰负荷安全的前提下稳步提升风光水核清洁能源的并网消纳能力"
        zh_turn = {
            "type": "turn", "id": "t_0028", "session": "zh-graph-sess",
            "speaker": "环保委员", "party": "政协委员", "member_id": None,
            "t_start": 756.0, "t_end": 780.0, "pass": 1,
            "text": zh_quote + "。",
        }

        async def fake_extract(system, user, **kwargs):
            captured["system"] = system
            captured["kwargs"] = kwargs
            return ProjectedTurnAnalysis(
                responds_to_previous=False,
                claims=[
                    ProjectedIdeaChunk(
                        argument="表示推动能源绿色转型并不是要立刻淘汰全部煤电机组，而是在保障电网安全前提下稳步提升清洁能源并网消纳能力。",
                        argument_en="Said the green energy transition is not about immediately phasing out all coal power units, but steadily expanding grid integration of clean energy while safeguarding peak grid security.",
                        quote=zh_quote,
                        topic="能源",
                        topic_en="Energy",
                        topic_id="energy",
                        stance="statement",
                        numbers=[],
                        checkable=False,
                        context=[],
                    )
                ],
            )

        with patch.dict(os.environ, {"DESPATCH_GRAPH": "1"}), patch.object(analyzer_mod, "extract", fake_extract):
            a = TurnAnalyzer(session="zh-graph-sess", lang="zh", briefing="")
            self.assertTrue(a.include_english_projection)
            self.assertIn("argument_en", a.system)
            self.assertIn("topic_en", a.system)
            events = await a.analyse(zh_turn)

        self.assertIs(captured["kwargs"].get("response_model"), ProjectedTurnAnalysis)
        self.assertEqual(len(events), 1)
        claim = events[0]
        self.assertEqual(claim.topic, "能源")
        self.assertEqual(claim.topic_en, "Energy")
        self.assertEqual(claim.topic_id, "energy")
        self.assertIn("并不是", claim.argument)
        self.assertIn("not about immediately phasing out", claim.argument_en)
        # Verbatim quote stays in original Chinese, never translated in place.
        self.assertEqual(claim.quote, zh_quote)

        # Feed into LiveGraph and verify it consumes argument_en & topic_en under stable topic_id.
        claim_dict = claim.model_dump()
        original_copy = json.loads(json.dumps(claim_dict, ensure_ascii=False))
        g = LiveGraph(log=lambda _: None)
        await g.ingest(claim_dict)
        # Ingest must not mutate the caller's dict.
        self.assertEqual(claim_dict, original_copy)

        snap = g.snapshot("zh-graph-sess")
        nodes = {n["id"]: n for n in snap["nodes"]}
        self.assertIn("topic:energy", nodes)
        self.assertEqual(nodes["topic:energy"]["label"], "Energy")

        mp_nodes = [n for n in snap["nodes"] if n["kind"] == "mp"]
        self.assertEqual(len(mp_nodes), 1)
        bullets = mp_nodes[0]["bullets"]
        self.assertEqual(len(bullets), 1)
        self.assertIn("not about immediately phasing out all coal power units", bullets[0]["text"])
        self.assertNotIn("煤电机组", bullets[0]["text"])

        # Evidence keeps the untouched verbatim Chinese quote; point uses English projection.
        members = snap["memberships"][mp_nodes[0]["id"]]
        self.assertEqual(members[0]["evidence"], zh_quote)
        self.assertIn("not about immediately phasing out", members[0]["point"])

        # English salience gate filters a Chinese courtesy claim via its English projection.
        courtesy_zh = {
            "type": "claim", "id": "c_0029_1", "turn_id": "t_0029", "session": "zh-graph-sess",
            "speaker": "翁晓玲", "member_id": None, "party": "国民党",
            "topic": "一般讨论", "topic_en": "General discussion", "topic_id": "general",
            "argument": "感谢主席给予发言机会。",
            "argument_en": "Thanked the chair for giving her the floor.",
            "quote": "非常感谢主席给我这个发言的机会",
            "stance": "statement", "numbers": [], "checkable": False, "t_audio": 781.0,
        }
        await g.ingest(courtesy_zh)
        snap2 = g.snapshot("zh-graph-sess")
        ledger = {row["claim_id"]: row for row in snap2["pipeline"]["salience"]["ledger"]}
        self.assertEqual(ledger["c_0029_1"]["state"], "filtered")
        self.assertEqual(ledger["c_0029_1"]["reason"], "courtesy")
        self.assertFalse(ledger["c_0029_1"]["on_map"])

    def test_graph_claim_project_english_is_noop_for_english_claims(self):
        en = GraphClaim(
            id="c_1", session="uk", topic="Welfare", topic_id="welfare",
            argument="Said welfare spending rose by £10bn.", quote="welfare spending rose", t_audio=1.0,
        )
        self.assertIs(en.project_english(), en)


if __name__ == "__main__":
    unittest.main()
