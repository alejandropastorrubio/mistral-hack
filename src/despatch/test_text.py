"""Unit tests for Phase 1 script-safe text handling across en/es/ru/zh.

    uv run --no-sync python -m unittest src/despatch/test_text.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

from despatch.analysis import analyzer as analyzer_mod
from despatch.analysis.analyzer import TurnAnalyzer, _term_key, should_analyse
from despatch.analysis.models import ContextNote, IdeaChunk, TurnAnalysis
from despatch.analysis.postprocess import locate_quote, slugify
from despatch.factcheck.worker import short_conclusion
from despatch.graph.extraction import Chunk, _words, evidence_spans, is_procedural_sentence, sentences_of
from despatch.graph.models import slug as graph_slug
from despatch.live.feeds import FloorEntry, FloorFeed, key as feeds_key
from despatch.live.reader import tidy
from despatch.live.sessions import BREXIT, BUILT_IN, CAMERON, PMQS, SPAIN_DEBATE, SessionConfig
from despatch.live.turns import TurnBuilder
from despatch.text import (
    cjk_char_count,
    ends_sentence,
    is_cjk,
    name_key,
    parse_numbers,
    verify_numbers,
    sentences,
    to_simplified,
    token_count,
    tokens,
    truncate,
)


def _legacy_key(name: str | None) -> str:
    """Exact pre-Phase-1 implementation of despatch.live.feeds.key."""
    if not name:
        return ""
    name = re.sub(r"\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC|Lord|Baroness)\b\.?", " ", name)
    return re.sub(r"[^a-z]", "", name.lower())


class NameKeyTests(unittest.TestCase):
    def test_builtin_uk_and_ascii_keys_unchanged(self):
        uk_names: set[str] = {
            "Rt Hon Sir Edward Leigh MP",
            "Mr Speaker",
            "Madam Deputy Speaker",
            "Andy Burnham",
            "Kemi Badenoch",
            "Jeremy Corbyn",
            "O'Brien",
            "Smith-Jones",
            "Dr. John Smith",
            "Pedro Sanchez",
            "Alberto Nunez Feijoo",
            "Maria Casado",
        }
        for cfg in (BREXIT, CAMERON, PMQS):
            if cfg.chair:
                uk_names.add(cfg.chair)
            uk_names.update(cfg.voice_refs.keys())
            uk_names.update(cfg.participant_parties.keys())
            uk_names.update(name for _, _, name in cfg.speaker_cues)

        for name in sorted(uk_names):
            self.assertEqual(name_key(name), _legacy_key(name), f"ASCII key drifted for {name!r}")
            self.assertEqual(feeds_key(name), _legacy_key(name), f"feeds.key drifted for {name!r}")

    def test_builtin_es_names_preserve_unicode_letters_without_collision(self):
        es_names = list(SPAIN_DEBATE.voice_refs.keys())
        self.assertEqual(
            {n: name_key(n) for n in es_names},
            {
                "María Casado": "maríacasado",
                "Alberto Núñez Feijóo": "albertonúñezfeijóo",
                "Pedro Sánchez": "pedrosánchez",
            },
        )
        # All built-in sessions combined produce non-empty unique keys per distinct person.
        all_names = set()
        for cfg in BUILT_IN.values():
            if cfg.chair:
                all_names.add(cfg.chair)
            all_names.update(cfg.voice_refs.keys())
            all_names.update(cfg.participant_parties.keys())
        keys = [name_key(n) for n in all_names]
        self.assertTrue(all(keys))
        self.assertEqual(len(keys), len(set(keys)))

    def test_no_collisions_across_ru_zh_en(self):
        names = [
            "Theresa May",
            "David Cameron",
            "Sir Edward Leigh",
            "Mr Speaker",
            "Николай Коломейцев",
            "Михаил Матвеев",
            "Вячеслав Володин",
            "Антон Силуанов",
            "翁晓玲",
            "卓荣泰",
            "蓝佛安",
            "郑栅洁",
        ]
        keys = [name_key(n) for n in names]
        self.assertTrue(all(keys), f"empty key in {dict(zip(names, keys))}")
        self.assertEqual(len(keys), len(set(keys)), f"collision in {dict(zip(names, keys))}")
        # Traditional and Simplified variants of the same Chinese name map to the same key.
        self.assertEqual(name_key("翁曉玲"), name_key("翁晓玲"))
        self.assertEqual(name_key("卓榮泰"), name_key("卓荣泰"))
        # NFKC normalises fullwidth characters.
        self.assertEqual(name_key("Ｍｒ　Ｓｐｅａｋｅｒ"), "speaker")
        self.assertEqual(name_key(None), "")
        self.assertEqual(name_key(""), "")

    def test_session_participant_and_floor_feed_non_latin(self):
        cfg = SessionConfig(
            id="test-ru-zh", title="Test", house="Test", date="2026-12-04",
            clip_start_utc="2026-12-04T00:00:00Z", video="", parliamentlive_event=None,
            chair="", government_parties=(), briefing="", mic=True,
            participants=(
                {"name": "Николай Коломейцев", "side": "for"},
                {"name": "翁晓玲", "side": "against"},
            ),
        )
        self.assertEqual(cfg.participant("николай коломейцев")["side"], "for")
        self.assertEqual(cfg.participant("翁曉玲")["side"], "against")

        feed = FloorFeed()
        feed.entries = [
            FloorEntry(t=10.0, utc="2026-12-04T00:00:10Z", kind="member", label="翁晓玲", name="翁晓玲"),
            FloorEntry(
                t=20.0, utc="2026-12-04T00:00:20Z", kind="member", label="Николай Коломейцев", name="Николай Коломейцев"
            ),
        ]
        self.assertTrue(feed.mentioned_near(name_key("翁曉玲"), 12.0, 25.0))
        self.assertTrue(feed.mentioned_near(name_key("Николай Коломейцев"), 22.0, 25.0))
        self.assertFalse(feed.mentioned_near(name_key("卓荣泰"), 12.0, 25.0))


class TextHelpersTests(unittest.TestCase):
    def test_is_cjk_and_to_simplified(self):
        self.assertTrue(is_cjk("住宅"))
        self.assertTrue(is_cjk("今年GDP增长5%"))
        self.assertFalse(is_cjk("Housing policy in 2026"))
        self.assertFalse(is_cjk("Инфляция составила 9,52%"))
        self.assertFalse(is_cjk(""))
        self.assertEqual(
            to_simplified("风险和挑战以上這些超大的規模和體量"),
            "风险和挑战以上这些超大的规模和体量",
        )
        self.assertEqual(to_simplified("Theresa May & Николай"), "Theresa May & Николай")

    def test_token_count_cjk_and_non_cjk(self):
        self.assertEqual(token_count("one two three four"), 4)
        self.assertEqual(token_count("В 2024 году инфляция составила 9,52%"), 6)
        self.assertEqual(token_count("谢谢"), 2)
        self.assertEqual(token_count("谢谢主席。"), 4)
        self.assertEqual(token_count("推动能源绿色转型并不是要立刻淘汰全部煤电机组"), 22)
        self.assertEqual(token_count("今年GDP增长5%"), 6)
        self.assertEqual(cjk_char_count("今年GDP增长5%"), 4)
        self.assertEqual(cjk_char_count("Hello world"), 0)

    def test_tokens_unicode_words_and_cjk_bigrams(self):
        self.assertEqual(tokens("Hello, World! 2026"), ["hello", "world", "2026"])
        self.assertEqual(tokens("Инфляция 9,52% в России"), ["инфляция", "9", "52", "в", "россии"])
        self.assertEqual(tokens("经济发展目标"), ["经济", "济发", "发展", "展目", "目标"])
        self.assertEqual(tokens("經濟發展目標"), tokens("经济发展目标"))
        self.assertEqual(tokens("今年GDP增长5%"), ["今年", "gdp", "增长", "5"])
        self.assertEqual(tokens("税"), ["税"])

    def test_sentences_and_ends_sentence(self):
        self.assertEqual(sentences("First. Second? Third!"), ["First.", "Second?", "Third!"])
        self.assertEqual(sentences("See gov.uk for 3.14 pies. Next!"), ["See gov.uk for 3.14 pies.", "Next!"])
        self.assertEqual(
            sentences("第一句。第二句？第三句！第四句……第五句"),
            ["第一句。", "第二句？", "第三句！", "第四句……", "第五句"],
        )
        self.assertEqual(sentences("真的吗？！是的。"), ["真的吗？！", "是的。"])
        for s in ("Done.", "Why?", "Yes!", "好了。", "为什么？", "不行！", "继续…", 'He said "yes."', "他说「好的。」"):
            self.assertTrue(ends_sentence(s), s)
        for s in ("No ending", "没有标点"):
            self.assertFalse(ends_sentence(s), s)

    def test_truncate_and_call_sites(self):
        en = " ".join(f"word{i}" for i in range(25))
        self.assertEqual(len(short_conclusion(en, words=20).split()), 20)
        self.assertTrue(short_conclusion(en, words=20).endswith("…"))

        zh_long = "官方数据显示今年国内生产总值增速保持在合理区间并且居民收入持续稳步提高财政赤字控制在安全范围内"
        short_zh = short_conclusion(zh_long, words=20)
        self.assertTrue(short_zh.endswith("…"))
        self.assertLessEqual(token_count(short_zh[:-1]), 20)

        zh_short = "官方数据证实了这一增长目标。"
        self.assertEqual(short_conclusion(zh_short, words=20), zh_short)

        # tidy() splits CJK sentences and truncates safely without jumping back to an early space.
        self.assertEqual(tidy("第一句。第二句！第三句？", sentences=2), "第一句。第二句！")
        mixed_long = "GDP " + "一" * 300
        tidied = tidy(mixed_long, sentences=2, chars=50)
        self.assertEqual(len(tidied), 51)  # 50 chars + ellipsis
        self.assertTrue(tidied.startswith("GDP 一"))

        # Numbers/ASCII words are not split mid-token when truncating CJK-mixed text.
        self.assertEqual(truncate("预算达到20260000元", max_chars=8), "预算达到…")


class QuoteAndSlugTests(unittest.TestCase):
    def test_locate_quote_ru_and_guillemets(self):
        text = "В прошлом году инфляция составила девять процентов, но рост доходов отставал."
        res = locate_quote(text, "«инфляция составила девять процентов»")
        self.assertIsNotNone(res)
        self.assertEqual(res[0], "инфляция составила девять процентов")
        self.assertEqual(text[res[1]:res[1] + len(res[0])], res[0])

        # Fuzzy Russian match with minor wording tweak still returns original substring.
        fuzzy = locate_quote(text, "«инфляция составила девять процентов, рост доходов отставал»")
        self.assertIsNotNone(fuzzy)
        self.assertIn(fuzzy[0], text)

    def test_locate_quote_zh_simplified_traditional_preserves_original_substring(self):
        # Traditional source matched to a Simplified quote -> MUST return Traditional substring.
        trad_source = "風險和挑戰以上這些超大的規模和體量是我們最大的底氣"
        res_t = locate_quote(trad_source, "「这些超大的规模和体量」")
        self.assertIsNotNone(res_t)
        self.assertEqual(res_t[0], "這些超大的規模和體量")
        self.assertEqual(trad_source[res_t[1]:res_t[1] + len(res_t[0])], res_t[0])

        # Simplified source matched to a Traditional quote -> MUST return Simplified substring.
        simp_source = "风险和挑战以上这些超大的规模和体量是我们最大的底气"
        res_s = locate_quote(simp_source, "『這些超大的規模和體量』")
        self.assertIsNotNone(res_s)
        self.assertEqual(res_s[0], "这些超大的规模和体量")
        self.assertEqual(simp_source[res_s[1]:res_s[1] + len(res_s[0])], res_s[0])

        # Unpunctuated Traditional source vs punctuated Simplified quote -> returns original unpunctuated Traditional.
        unpunct_trad = "推動能源綠色轉型並不是要立刻淘汰全部煤電機組而是要循序漸進"
        res_p = locate_quote(unpunct_trad, "推动能源绿色转型，并不是要立刻淘汰全部煤电机组")
        self.assertIsNotNone(res_p)
        self.assertEqual(res_p[0], "推動能源綠色轉型並不是要立刻淘汰全部煤電機組")
        self.assertIn(res_p[0], unpunct_trad)

        # Single-char typo in Simplified quote against Traditional source -> fuzzy CJK fallback returns original.
        res_f = locate_quote(unpunct_trad, "推动能源绿色转型并不是要立即淘汰全部煤电机组")
        self.assertIsNotNone(res_f)
        self.assertEqual(res_f[0], "推動能源綠色轉型並不是要立刻淘汰全部煤電機組")

        # Unrelated quote returns None.
        self.assertIsNone(locate_quote(unpunct_trad, "今天下午召开预算会议讨论税收"))

    def test_slugify_stable_and_matches_graph_slug(self):
        self.assertEqual(slugify("Housing"), "housing")
        self.assertEqual(slugify("Cost of living"), "cost-of-living")
        self.assertEqual(slugify("Santé"), "sante")
        self.assertEqual(slugify(""), "other")

        # Existing graph 住宅 slug test and cross-module parity.
        self.assertEqual(len({graph_slug("住宅"), graph_slug("教育"), graph_slug("Santé"), graph_slug("Sante")}), 3)
        self.assertEqual(slugify("住宅"), graph_slug("住宅"))
        self.assertEqual(slugify("教育"), graph_slug("教育"))
        self.assertNotEqual(slugify("住宅"), "other")
        self.assertNotEqual(slugify("住宅"), slugify("教育"))
        self.assertNotEqual(slugify("Экономика"), slugify("Здравоохранение"))
        self.assertEqual(slugify("經濟"), slugify("经济"))


class AnalyzerAndGraphTests(unittest.IsolatedAsyncioTestCase):
    def test_should_analyse_admits_unspaced_zh_without_digits_or_punctuation(self):
        zh_turn = {
            "speaker": "翁晓玲",
            "party": None,
            "text": "推动能源绿色转型并不是要立刻淘汰全部煤电机组而是要循序渐进",
        }
        self.assertTrue(should_analyse(zh_turn))
        self.assertFalse(should_analyse({"speaker": "翁晓玲", "party": None, "text": "谢谢主席"}))
        self.assertFalse(should_analyse({"speaker": "Mr Speaker", "party": "Speaker", "text": zh_turn["text"]}))
        # English baseline unchanged
        self.assertFalse(should_analyse({"speaker": "Jane Doe", "party": "Labour", "text": "Prime Minister."}))
        self.assertTrue(
            should_analyse(
                {"speaker": "Jane Doe", "party": "Labour", "text": "one two three four five six seven eight"}
            )
        )

    async def test_ru_zh_context_notes_are_kept(self):
        self.assertEqual(_term_key("МРОТ"), "мрот")
        self.assertEqual(_term_key("十五五"), "十五五")
        self.assertEqual(_term_key("經濟發展"), _term_key("经济发展"))
        self.assertEqual(_term_key("the House"), "house")

        async def fake_extract(system, user, **kwargs):
            if "МРОТ" in user:
                return TurnAnalysis(
                    responds_to_previous=False,
                    claims=[
                        IdeaChunk(
                            argument="Сказал о повышении МРОТ и действии закона о местном самоуправлении.",
                            quote="повышение МРОТ не компенсирует инфляцию",
                            topic="Экономика",
                            topic_id="",
                            stance="statement",
                            numbers=[],
                            checkable=True,
                            context=[
                                ContextNote(
                                    term="МРОТ",
                                    explanation="Минимальный размер оплаты труда.",
                                    kind="acronym",
                                    confidence="high",
                                ),
                                ContextNote(
                                    term="МРОТ", explanation="Дубликат термина.", kind="acronym", confidence="high"
                                ),
                            ],
                        )
                    ],
                )
            return TurnAnalysis(
                responds_to_previous=False,
                claims=[
                    IdeaChunk(
                        argument="表示十五五期间要继续推进绿色转型。",
                        quote="十五五期间要稳步推进绿色转型",
                        topic="能源转型",
                        topic_id="",
                        stance="statement",
                        numbers=[],
                        checkable=False,
                        context=[
                            ContextNote(
                                term="十五五", explanation="第十五个五年规划。", kind="policy", confidence="high"
                            ),
                            ContextNote(
                                term="綠色轉型", explanation="向低碳能源过渡。", kind="concept", confidence="high"
                            ),
                            ContextNote(term="绿色转型", explanation="重复说明。", kind="concept", confidence="high"),
                        ],
                    )
                ],
            )

        with patch.object(analyzer_mod, "extract", fake_extract):
            ru_analyzer = TurnAnalyzer(session="ru-test", briefing="")
            ru_events = await ru_analyzer.analyse({
                "type": "turn", "id": "t_0001", "session": "ru-test",
                "speaker": "Николай Коломейцев", "party": "КПРФ", "member_id": None,
                "t_start": 0.0, "t_end": 10.0, "pass": 1,
                "text": "Мы считаем что повышение МРОТ не компенсирует инфляцию в регионах страны.",
            })
            self.assertEqual(len(ru_events), 1)
            self.assertEqual([n.term for n in ru_events[0].context], ["МРОТ"])
            self.assertNotEqual(ru_events[0].topic_id, "other")

            zh_analyzer = TurnAnalyzer(session="zh-test", briefing="")
            zh_events = await zh_analyzer.analyse({
                "type": "turn", "id": "t_0001", "session": "zh-test",
                "speaker": "郑栅洁", "party": None, "member_id": None,
                "t_start": 0.0, "t_end": 10.0, "pass": 1,
                "text": "十五五期间要稳步推进绿色转型而不是立刻淘汰全部煤电机组",
            })
            self.assertEqual(len(zh_events), 1)
            # Both zh context notes survive; Traditional/Simplified duplicate of 绿色转型 is deduped.
            self.assertEqual([n.term for n in zh_events[0].context], ["十五五", "绿色转型"])
            self.assertNotEqual(zh_events[0].topic_id, "other")

    def test_graph_extraction_ru_zh_regexes_and_sentences(self):
        self.assertEqual(len(sentences_of("第一句。第二句！第三句？")), 3)
        self.assertFalse(is_procedural_sentence("推动能源绿色转型并不是要立刻淘汰全部煤电机组"))
        self.assertFalse(is_procedural_sentence("Инфляция составила девять процентов за год."))
        self.assertTrue(_words("推动能源绿色转型"))
        self.assertTrue(_words("Инфляция составила"))

        zh_chunk = Chunk(id="t_1", session="zh", speaker="翁晓玲",
                         text="推动能源绿色转型并不是要立刻淘汰全部煤电机组")
        self.assertIsNone(zh_chunk.skip_reason())

        # Evidence spans match Russian, Chinese, and Traditional<->Simplified Chinese.
        ru_text = "В 2024 году инфляция составила 9,52% по официальным данным."
        self.assertTrue(evidence_spans("инфляция составила 9,52%", ru_text))
        zh_text = "推動能源綠色轉型並不是要立刻淘汰全部煤電機組"
        spans = evidence_spans("推动能源绿色转型并不是要立刻淘汰全部煤电机组", zh_text)
        self.assertEqual(spans, [(0, len(zh_text))])


class TurnBuilderCJKTests(unittest.IsolatedAsyncioTestCase):
    def _make_builder(self, closed: list[dict], **kwargs) -> TurnBuilder:
        counter = [0]

        def next_id():
            counter[0] += 1
            return f"t_{counter[0]:04d}"

        async def on_open(turn):
            pass

        async def on_close(event, turn):
            closed.append(event)

        return TurnBuilder(
            session="zh-live",
            feed=None,
            voices={"翁晓玲", "卓荣泰"},
            next_id=next_id,
            side_of=lambda who: "government",
            on_open=on_open,
            on_close=on_close,
            **kwargs,
        )

    async def test_zh_unpunctuated_turn_flushes_on_silence_gap(self):
        closed: list[dict] = []
        b = self._make_builder(closed, cjk_silence_gap=3.0, cjk_flush_chars=180)
        text = "推动能源绿色转型并不是要立刻淘汰全部煤电机组"
        b.add("翁晓玲", text, t=10.0)

        # Placed once settled (12.5 s), not yet silent long enough.
        await b.advance(12.5)
        self.assertEqual(closed, [])
        await b.advance(14.5)
        self.assertEqual(closed, [])

        # Once 3.0 s of silence has elapsed past settle (15.5 - 2.5 - 10.0 = 3.0 s), flushes!
        await b.advance(15.5)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["text"], text)
        self.assertEqual(closed[0]["speaker_key"], name_key("翁晓玲"))
        self.assertEqual(closed[0]["closed_by"], "silence")
        self.assertTrue(should_analyse(closed[0]))

    async def test_zh_unpunctuated_monologue_flushes_on_cjk_char_cap(self):
        closed: list[dict] = []
        b = self._make_builder(closed, cjk_silence_gap=3.0, cjk_flush_chars=40)
        seg1 = "推动能源绿色转型并不是要立刻淘汰全部煤电机组"  # 22 CJK chars
        seg2 = "而是要统筹安全和发展逐步提高清洁能源的比重"    # 20 CJK chars (total 42 >= 40)
        b.add("翁晓玲", seg1, t=10.0)
        b.add("翁晓玲", seg2, t=11.0)
        await b.advance(14.0)

        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["text"], seg1 + seg2)
        self.assertEqual(closed[0]["closed_by"], "cjk_cap")
        self.assertTrue(should_analyse(closed[0]))

    async def test_zh_handover_without_spaces_confirms_with_token_count(self):
        closed: list[dict] = []
        b = self._make_builder(closed, cjk_silence_gap=10.0, cjk_flush_chars=500)
        b.add("翁晓玲", "请问部长如何评估这项方案", t=1.0)
        b.add("卓荣泰", "我们会在下周公布详细报告", t=2.0)  # 11 CJK chars >= MIN_WORDS (4), zero spaces
        await b.advance(5.0)

        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["speaker"], "翁晓玲")
        self.assertEqual(closed[0]["closed_by"], "handover")

    async def test_english_turn_does_not_flush_on_cjk_silence_gap(self):
        closed: list[dict] = []
        b = self._make_builder(closed, cjk_silence_gap=3.0, cjk_flush_chars=40)
        b.voices = {name_key("David Cameron"): "David Cameron"}
        b.add("David Cameron", "We have negotiated a strong settlement for Britain without punctuation", t=10.0)
        await b.advance(30.0)
        # English behaviour must not change: no silence or CJK-cap flush.
        self.assertEqual(closed, [])


class ConfigTests(unittest.TestCase):
    def test_asr_delay_default_and_env_override(self):
        from despatch.live import server
        self.assertEqual(server.ASR_DELAY, 0.5)

        env = {**os.environ, "DESPATCH_ASR_DELAY": "1.2"}
        out = subprocess.check_output(
            [sys.executable, "-c", "from despatch.live import server; print(server.ASR_DELAY)"],
            env=env,
            text=True,
        ).strip()
        self.assertEqual(out, "1.2")


class LegacyKeyTest(unittest.TestCase):
    def test_legacy_key_matches_pre_phase1_behaviour(self):
        from despatch.text import legacy_name_key
        self.assertEqual(legacy_name_key("Rt Hon Sir Edward Leigh MP"), "edwardleigh")
        self.assertEqual(legacy_name_key("María Casado"), "maracasado")
        self.assertEqual(legacy_name_key("Владимир Путин"), "")


class Phase5cNumberParsingTests(unittest.TestCase):
    def test_chinese_compound_thousands_and_hundred_billions(self):
        expressions = {
            "两千亿元": 2e11,
            "2千亿元": 2e11,
            "2千億元": 2e11,
            "一千二百万": 1.2e7,
            "三千五百亿": 3.5e11,
        }
        for source, amount in expressions.items():
            with self.subTest(source=source):
                self.assertEqual([n.value for n in parse_numbers(source)], [amount])
        self.assertTrue(verify_numbers("两千亿元", "200 billion yuan").ok)

    def test_chinese_ranges_and_yuan_without_currency_suffix(self):
        for source in ("五至六万亿元", "5至6万亿元", "五至6万亿元", "5至六万亿元"):
            with self.subTest(source=source):
                self.assertEqual([n.value for n in parse_numbers(source)], [5e12, 6e12])
        for source in ("6万亿元", "6万亿", "6萬億"):
            with self.subTest(source=source):
                self.assertTrue(verify_numbers(source, "6 trillion yuan").ok)
                wrong = verify_numbers(source, "60,000 billion yuan")
                self.assertFalse(wrong.ok)
                self.assertEqual([n.value for n in wrong.unexpected], [60e12])
        self.assertTrue(verify_numbers("第四条", "Article IV").ok)

    def test_decimal_comma_and_signed_numbers_preserve_ranges(self):
        for source, expected in (("1,250%", 1.25), ("-3,5%", -3.5), ("−3,5%", -3.5)):
            with self.subTest(source=source):
                self.assertEqual([(n.kind, n.value) for n in parse_numbers(source)], [("pct", expected)])
        self.assertTrue(verify_numbers("−3,5%", "-3.5%").ok)
        # Signs are compared by magnitude: a minus sign and a negative word are interchangeable.
        for source, translation in (
            ("-3,5%", "fell 3.5%"),
            ("инфляция составила минус 0,5%", "inflation was -0.5%"),
            ("负增长0.5%", "-0.5% growth"),
            ("温度-5度", "minus 5 degrees"),
            ("G-20峰会", "G20 summit"),
            ("самолёт Ту-154", "the Tu-154 aircraft"),
        ):
            with self.subTest(source=source):
                self.assertTrue(verify_numbers(source, translation).ok)
        self.assertEqual([n.value for n in parse_numbers("G-20")], [20])
        self.assertEqual([n.value for n in parse_numbers("5-6")], [5, 6])
        self.assertEqual([n.value for n in parse_numbers("5−6%")], [5, 6])

    def test_parse_numbers_scales_precision_and_bare_m_option(self):
        # Decimal-exact scaling avoids IEEE-754 drift (e.g. 1.1 * 1e8, 4.4 * 1e8).
        self.assertEqual([n.value for n in parse_numbers("1.1亿")], [110_000_000.0])
        self.assertEqual([n.value for n in parse_numbers("4.4亿")], [440_000_000.0])
        self.assertEqual([n.value for n in parse_numbers("6万亿元")], [6e12])
        self.assertEqual([n.value for n in parse_numbers("4.4万亿")], [4.4e12])
        self.assertEqual([n.value for n in parse_numbers("44万亿")], [44e12])
        self.assertNotEqual(parse_numbers("4.4万亿")[0].value, parse_numbers("44万亿")[0].value)

        # Russian space-grouped thousands (ASCII space, NBSP, narrow NBSP) and decimal commas.
        self.assertEqual([n.value for n in parse_numbers("1 000 000")], [1_000_000.0])
        self.assertEqual([n.value for n in parse_numbers("1 000 000,5")], [1_000_000.5])
        self.assertEqual([n.value for n in parse_numbers("1\u00a0000\u00a0000")], [1_000_000.0])
        self.assertEqual([n.value for n in parse_numbers("1\u00a0000\u00a0000,5")], [1_000_000.5])
        self.assertEqual([n.value for n in parse_numbers("1\u202f000\u202f000,5")], [1_000_000.5])
        self.assertEqual([n.value for n in parse_numbers("2,5 млрд")], [2.5e9])

        # Currency-prefixed spaced 'm' scales in default mode; bare 'm' only when requested.
        self.assertEqual([n.value for n in parse_numbers("£180 m")], [180_000_000.0])
        self.assertEqual([n.value for n in parse_numbers("100m")], [100.0])
        self.assertEqual([n.value for n in parse_numbers("100m", bare_m_as_million=True)], [100_000_000.0])
        self.assertEqual([n.value for n in parse_numbers("100 m", bare_m_as_million=True)], [100_000_000.0])
        self.assertEqual(
            [n.value for n in parse_numbers("10-20m", bare_m_as_million=True)], [10_000_000.0, 20_000_000.0]
        )

        # Chinese percentage points with or without 个.
        self.assertEqual([(n.kind, n.value) for n in parse_numbers("2个百分点 0.5百分点")], [("pp", 2.0), ("pp", 0.5)])

    def test_should_analyse_admits_short_zh_character_numerals(self):
        self.assertTrue(should_analyse({"speaker": "郑栅洁", "party": None, "text": "六万亿元"}))
        self.assertTrue(should_analyse({"speaker": "郑栅洁", "party": None, "text": "百分之五"}))
        self.assertFalse(should_analyse({"speaker": "郑栅洁", "party": None, "text": "谢谢主席"}))
        self.assertFalse(should_analyse({"speaker": "Jane Doe", "party": "Labour", "text": "Ten million"}))


if __name__ == "__main__":
    unittest.main()

