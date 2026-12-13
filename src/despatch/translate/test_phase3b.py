"""Phase 3b unit tests: translation layer, revision/hash pinning, numeric verifier, prewarm, and API.

    uv run --no-sync python -m unittest src/despatch/translate/test_phase3b.py
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from starlette.testclient import TestClient

from despatch.factcheck import worker as fc_worker
from despatch.factcheck.prechecked import fingerprint
from despatch.hub.app import create_app as create_hub_app
from despatch.hub.store import Hub
from despatch.live import server
from despatch.live.reader import (
    Briefing,
    Commitment,
    Flagged,
    Moment,
    Quote,
    SideCase,
    Unanswered,
)
from despatch.live.sessions import CAMERON, SPAIN_DEBATE, SessionConfig
from despatch.text import parse_numbers, verify_numbers
from despatch.translate import (
    CONTENT_TYPES,
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_TRANSLATE_MODEL,
    RevisionTracker,
    TRANSLATABLE_TYPES,
    TranslatorService,
    apply_translation_companion,
    build_glossary,
    compute_source_hash,
    translation_matches,
    turn_stamp,
)
from despatch.translate.export import format_transcript
from despatch.translate.schema import numeric_field_pairs
from despatch.translate.service import verify_translation_numbers



# Offline suite: the pre-sitting Bills API warm-up (on by default in production) is deliberately off here, so no
# runtime this module starts can reach the network. The Bill tests switch it on explicitly, against fixtures.
_BILL_PRELOAD_OFF = patch("despatch.factcheck.statute.preload.ENABLED", False)


def setUpModule():
    _BILL_PRELOAD_OFF.start()


def tearDownModule():
    _BILL_PRELOAD_OFF.stop()

def _mock_mistral_response(payload: dict | str) -> SimpleNamespace:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


def _ru_session(sid: str = "2026-12-01-ru-duma") -> SessionConfig:
    return SessionConfig(
        id=sid,
        title="State Duma Budget Debate",
        house="Государственная Дума",
        date="2026-12-01",
        clip_start_utc="2026-12-01T09:00:00Z",
        video="ru.mp4",
        parliamentlive_event=None,
        chair="Вячеслав Володин",
        government_parties=("Единая Россия",),
        briefing="Пленарное заседание по федеральному бюджету и МРОТ.",
        source_language="ru",
        country="ru",
        timezone="Europe/Moscow",
        uk_commons=False,
        participant_parties={"Николай Коломейцев": "КПРФ", "Андрей Макаров": "Единая Россия"},
        participants=(
            {
                "name": "Николай Коломейцев",
                "display_name": "Николай Коломейцев",
                "surname": "Коломейцев",
                "party": "КПРФ",
                "side": "against",
            },
            {
                "name": "Андрей Макаров",
                "display_name": "Андрей Макаров",
                "surname": "Макаров",
                "party": "Единая Россия",
                "side": "for",
            },
        ),
        context_bias=("МРОТ", "НДФЛ", "Банк России", "Росстат"),
        topics=(("budget", "Федеральный бюджет"), ("taxes", "Налоговая реформа")),
    )


def _zh_session(sid: str = "2026-12-01-zh-npc") -> SessionConfig:
    return SessionConfig(
        id=sid,
        title="NPC Economic Press Conference",
        house="十四届全国人大四次会议",
        date="2026-12-01",
        clip_start_utc="2026-12-01T07:00:00Z",
        video="zh.mp4",
        parliamentlive_event=None,
        chair="主持人",
        government_parties=("政府部门",),
        briefing="经济主题记者会，涉及国内生产总值、赤字率与地方政府化债限额。",
        source_language="zh",
        country="cn",
        timezone="Asia/Shanghai",
        uk_commons=False,
        participants=(
            {"name": "郑栅洁", "display_name": "郑栅洁", "surname": "郑", "party": "国家发改委", "side": "for"},
        ),
        context_bias=("专项债", "十五五", "地方政府隐性债务"),
        topics=(("economy", "宏观经济"),),
    )


# ------------------------------------------------------------------------------------ 1. Numeric parser & verifier


class NumericVerifierTests(unittest.TestCase):
    def test_zh_wan_yi_six_trillion_accepted_and_tenx_rejected(self):
        src = "预计今年我们经济总量的增量可以超过6万亿元。"
        good = "This year's GDP increment is expected to exceed 6 trillion yuan."
        good_equiv = "This year's GDP increment is expected to exceed 6,000 billion yuan."
        bad_10x = "This year's GDP increment is expected to exceed 60,000 billion yuan."
        bad_drop = "This year's GDP increment is expected to exceed a large amount."

        self.assertTrue(verify_numbers(src, good).ok)
        self.assertTrue(verify_numbers(src, good_equiv).ok)
        res_bad = verify_numbers(src, bad_10x)
        self.assertFalse(res_bad.ok)
        self.assertEqual([m.value for m in res_bad.missing], [6e12])
        self.assertFalse(verify_numbers(src, bad_drop).ok)

    def test_zh_release_gate_rejects_wrong_yuan_amount_beside_correct_conversion(self):
        result = verify_numbers(
            "拟安排3.9万亿元，不对，更正一下，是4.4万亿元",
            "Planned 39,000 yuan (3.9 trillion yuan), no, corrected to 44,000 yuan (4.4 trillion yuan).",
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.missing, ())
        self.assertEqual([number.value for number in result.unexpected], [39_000, 44_000])

    def test_phase0_zh15_legal_cap_case(self):
        # Exact text of zh_15 from Phase 0 dataset (scripts/lang_spike/turns_dataset.py).
        zh_15 = (
            "依据《中华人民共和国预算法》第三十五条规定，经国务院批准的省自治区直辖市预算中"
            "必需的建设投资部分可以通过发行地方政府债券举借债务，但不得突破全国人大批准的10万亿元化债限额。"
        )
        good = (
            "Under Article 35 of the Budget Law of the PRC, provinces, autonomous regions, and "
            "municipalities may issue local government bonds for necessary construction investment "
            "approved by the State Council, but must not exceed the 10 trillion yuan debt-resolution "
            "limit approved by the NPC."
        )
        dropped_cap = (
            "Under Article 35 of the Budget Law of the PRC, provinces, autonomous regions, and "
            "municipalities may issue local government bonds for necessary construction investment "
            "approved by the State Council."
        )
        wrong_magnitude = (
            "Under Article 35 of the Budget Law of the PRC, local governments may issue bonds "
            "but must not exceed the 10 billion yuan debt limit approved by the NPC."
        )

        self.assertTrue(verify_numbers(zh_15, good).ok)
        res_dropped = verify_numbers(zh_15, dropped_cap)
        self.assertFalse(res_dropped.ok)
        self.assertIn(1e13, [m.value for m in res_dropped.missing])
        res_wrong = verify_numbers(zh_15, wrong_magnitude)
        self.assertFalse(res_wrong.ok)
        self.assertIn(1e13, [m.value for m in res_wrong.missing])

    def test_zh_scales_wan_yi_qian_and_calendar_months(self):
        src = "2024年9月27日公布：产量达到1288.8万辆，覆盖13.3亿人，补助500千元，周期6个月。"
        tx = (
            "Announced on September 27, 2024: output reached 12.888 million vehicles, "
            "covering 1.33 billion people, 500 thousand yuan subsidy over 6 months."
        )
        self.assertTrue(verify_numbers(src, tx).ok, verify_numbers(src, tx))

        # 10x error on 亿 rejected
        bad = (
            "Announced on September 27, 2024: output reached 12.888 million vehicles, "
            "covering 13.3 billion people, 500 thousand yuan subsidy over 6 months."
        )
        self.assertFalse(verify_numbers(src, bad).ok)

    def test_russian_space_grouped_nbsp_narrow_nbsp_decimal_commas_and_scales(self):
        # ASCII space, NBSP (\u00a0), narrow NBSP (\u202f), decimal commas, and тыс./млн/млрд/трлн
        src = (
            "Инфляция составила 9,52%, доходы 40 296 000 000 000 руб. (40,29 трлн руб.), "
            "фонд 1\u00a0000\u00a0000 руб., резерв 2\u202f500\u202f000 руб., "
            "выделено 145,5 млрд руб., 3,2 млн граждан и 42,8 тыс. км."
        )
        good = (
            "Inflation was 9.52%, revenues 40,296,000,000,000 rubles (40.29 trillion rubles), "
            "fund 1,000,000 rubles, reserve 2.5 million rubles, "
            "allocated 145.5 billion rubles, 3.2 million citizens and 42.8 thousand km."
        )
        self.assertTrue(verify_numbers(src, good).ok, verify_numbers(src, good))

        # Space-grouped 1 000 000 mistranslated as 100,000 fails
        self.assertFalse(verify_numbers("Сумма 1\u202f000\u202f000 рублей", "Amount 100,000 rubles").ok)
        # Decimal comma 9,52% mistranslated as 9.52 percentage points or 95.2% fails
        self.assertFalse(verify_numbers("Инфляция 9,52%", "Inflation 9.52 percentage points").ok)
        self.assertFalse(verify_numbers("Инфляция 9,52%", "Inflation 95.2%").ok)

    def test_percentages_and_ranges(self):
        self.assertTrue(verify_numbers("Шкала НДФЛ 13–22%", "Income tax scale of 13% to 22%").ok)
        self.assertTrue(verify_numbers("赤字率达到4%", "The deficit ratio reached 4 percent").ok)
        self.assertTrue(verify_numbers("增长百分之3.5", "Growth of 3.5%").ok)
        parsed = parse_numbers("1 000 000 and 1,000,000 and 1 million")
        self.assertEqual([p.value for p in parsed], [1e6, 1e6, 1e6])

    def test_zh_replay_imf_consultation_matches_roman_ordinals_and_ignores_citation_urls(self):
        url = "https://www.imf.org/zh/news/articles/2026/02/18/pr-26053-china-imf-executive-board-concludes-2025-article-iv-consultation"
        quote = "2022: 123,341 · 2023: 129,427 · 2024: 134,921 · <strong>2025: 140,188</strong> · 2026: 145,473"
        check = {
            "type": "check",
            "claim_id": "c_0003_1",
            "summary": (
                "据IMF公布的2025年第四条磋商数据，2025年中国名义GDP为140.188万亿元，"
                "直接支持“去年（2025年）经济总量已超过140万亿元”的说法。"
            ),
            "conclusion": "据IMF数据，2025年中国GDP为140.188万亿元。",
            "sources": [{"url": url, "id": "report-26053", "quote": quote}],
        }
        summary = ("The IMF's 2025 {} consultation shows China's nominal GDP reached 140.188 trillion yuan "
                   "in 2025, supporting the claim that the economy surpassed 140 trillion yuan in 2025.")
        fields = {
            "conclusion": "According to the IMF, China's GDP was 140.188 trillion yuan in 2025.",
            "sources": [{"url": url, "quote_en": quote}],
        }
        for ordinal in ("Article IV", "4th article", "fourth article"):
            with self.subTest(ordinal=ordinal):
                check_with_link = {**check, "summary": f"{check['summary']}（{url}）"}
                fields["summary"] = summary.format(ordinal)
                self.assertEqual(verify_translation_numbers(check_with_link, fields), [])
                self.assertTrue(all(url not in source and "26053" not in source
                                    for _, source, _ in numeric_field_pairs(check_with_link, fields)))
        self.assertEqual(parse_numbers(url), [])
        self.assertTrue(verify_numbers("Заседание 4-го созыва проходило в 2026 году.",
                                       "The fourth convocation met in 2026.").ok)
        self.assertTrue(verify_numbers("宣布日期为2026年5月14日。",
                                       "It was announced on the 14th of May, 2026.").ok)

    def test_zh_replay_increment_still_requires_six_trillion(self):
        check = {
            "type": "check",
            "claim_id": "c_0006_1",
            "summary": (
                "IMF多份报告预测2026年中国GDP增速为4.5%，但未提供经济总量增量数据。"
                "该说法为预测而非已实现事实，且无独立数据支持6万亿元增量。"
            ),
            "conclusion": "IMF预测2026年中国增速为4.5%。",
            "sources": [
                {
                    "url": "https://www.imf.org/en/news/articles/2025/12/10/pr-25415-china-imf-staff-completes-2025-article-iv-mission-to-the-peoples-republic-of-china",
                    "quote": (
                        "IMF staff projects China’s economy to grow by 5.0 percent in 2025 "
                        "and <strong>4.5 percent in 2026</strong>."
                    ),
                }
            ],
        }
        fields = {
            "summary": "IMF reports forecast 4.5% GDP growth in 2026 but give no figure for the increase. "
                       "It is a forecast and no independent data supports a 6 trillion yuan increase.",
            "conclusion": "The IMF projects 4.5% growth in 2026.",
            "sources": [{"url": check["sources"][0]["url"], "quote_en":
                         "IMF staff projects 5.0% growth in 2025 and 4.5% in 2026."}],
        }
        self.assertEqual(verify_translation_numbers(check, fields), [])
        fields["summary"] = fields["summary"].replace("6 trillion", "60,000 billion")
        failures = verify_translation_numbers(check, fields)
        self.assertEqual(
            [(path, [n.value for n in result.missing]) for path, result in failures], [("summary", [6e12])]
        )

    def test_zh_replay_economy_requires_figures_in_each_field(self):
        topic = {
            "type": "topic", "id": "economy", "label": "经济", "title": "2026年经济增长目标",
            "what_it_is": "2026年政府工作报告设定的经济增长预期目标范围",
            "the_argument": "中国如何实现4.5%至5%的经济增长预期目标？",
            "sides": [{"speaker": "郑栅洁", "says": "2025年目标为4.5%至5%，由党中央国务院综合研判提出"}],
        }
        fields = {
            "label": "Economy",
            "title": "2026 economic growth target",
            "what_it_is": "The range set in the 2026 Government Work Report",
            "the_argument": "How will China meet the economic growth target of 4.5% to 5%?",
            "sides": [
                {
                    "speaker": "郑栅洁",
                    "says": "The Party Central Committee and State Council proposed a 2025 target of 4.5% to 5%.",
                }
            ],
        }
        self.assertEqual(verify_translation_numbers(topic, fields), [])
        self.assertEqual([path for path, _ in verify_translation_numbers(topic, {**fields, "the_argument": ""})],
                         ["the_argument"])

    def test_ru_replay_legal_reference_keeps_year_and_percentage(self):
        check = {
            "type": "check",
            "claim_id": "c_0001_2",
            "summary": (
                "Всемирный банк подтверждает принятие закона № 131-ФЗ в 2003 году и его влияние "
                "на структуру местного самоуправления, но не содержит конкретных данных "
                "о сокращении сельских советов на 25%."
            ),
            "conclusion": (
                "По данным Всемирного банка, закон № 131-ФЗ 2003 года реформировал местное самоуправление, "
                "но точные данные о сокращении сельских советов на…"
            ),
        }
        fields = {
            "summary": (
                "The World Bank confirms the adoption of Law No. 131-FZ in 2003 and its effect on local government, "
                "but provides no specific data on a 25% reduction in village councils."
            ),
            "conclusion": (
                "The World Bank says Law No. 131-FZ of 2003 reformed local government, "
                "but gives no exact figures on the reduction in village councils…"
            ),
        }
        self.assertEqual(verify_translation_numbers(check, fields), [])
        fields["summary"] = fields["summary"].replace("25%", "2.5%")
        self.assertEqual([path for path, _ in verify_translation_numbers(check, fields)], ["summary"])


# 2. Shuffled replay, reset and retraction


class FoldPinningTests(unittest.TestCase):
    def _build_replay_corpus(self) -> list[dict]:
        """Multi-revision claims, 4-stage checks, refreshed topics, points, insights, briefing, retractions."""
        sess = "ru-replay"
        events: list[dict] = []

        # 8 claims across 2 revisions (odd claims omit rev 2 tx; all get a corrupted-hash rev 2 tx!)
        for i in range(1, 9):
            cid = f"c_{i}_1"
            c1 = {
                "type": "claim",
                "session": sess,
                "id": cid,
                "turn_id": f"t_{i}",
                "revision": 1,
                "source_lang": "ru",
                "argument": f"Заявление {i} версия 1",
                "topic": "Бюджет",
                "quote": f"цитата {i} v1",
            }
            c1["source_hash"] = compute_source_hash(c1)
            c2 = {
                "type": "claim",
                "session": sess,
                "id": cid,
                "turn_id": f"t_{i}",
                "revision": 2,
                "source_lang": "ru",
                "argument": f"Заявление {i} версия 2",
                "topic": "Бюджет",
                "quote": f"цитата {i} v2",
            }
            c2["source_hash"] = compute_source_hash(c2)
            events.extend(
                [
                    c1,
                    {
                        "type": "translation",
                        "session": sess,
                        "target_type": "claim",
                        "id": cid,
                        "revision": 1,
                        "source_hash": c1["source_hash"],
                        "lang": "en",
                        "fields": {"argument": f"Claim {i} v1"},
                        "model": DEFAULT_TRANSLATE_MODEL,
                    },
                    c2,
                    {
                        "type": "translation",
                        "session": sess,
                        "target_type": "claim",
                        "id": cid,
                        "revision": 2,
                        "source_hash": "deadbeef00000000",
                        "lang": "en",
                        "fields": {"argument": f"CORRUPT {i}"},
                        "model": DEFAULT_TRANSLATE_MODEL,
                    },
                ]
            )
            if i % 2 == 0:
                events.append(
                    {
                        "type": "translation",
                        "session": sess,
                        "target_type": "claim",
                        "id": cid,
                        "revision": 2,
                        "source_hash": c2["source_hash"],
                        "lang": "en",
                        "fields": {"argument": f"Claim {i} v2"},
                        "model": DEFAULT_TRANSLATE_MODEL,
                    }
                )

        # 4 checks across 4 stages (checking -> reading -> quick -> final)
        for i in range(1, 5):
            cid = f"c_{i}_1"
            for rev, status in enumerate(("checking", "checking", "misleading", "contradicted"), start=1):
                chk = {
                    "type": "check",
                    "session": sess,
                    "id": f"k_{i}_1",
                    "claim_id": cid,
                    "revision": rev,
                    "source_lang": "ru",
                    "status": status,
                    "summary": f"Итог {i}: {status} r{rev}",
                    "conclusion": f"Вывод {rev}",
                }
                chk["source_hash"] = compute_source_hash(chk)
                events.append(chk)
                if rev < 4 or i % 2 == 0:
                    events.append({
                        "type": "translation", "session": sess, "target_type": "check", "id": cid, "revision": rev,
                        "source_hash": chk["source_hash"], "lang": "en",
                        "fields": {"summary": f"Summary {i}: {status} r{rev}", "conclusion": f"Conclusion {rev}"},
                        "model": DEFAULT_TRANSLATE_MODEL,
                    })

        # 3 topics refreshed 3 times
        for i in range(1, 4):
            tid = f"topic_{i}"
            for rev in range(1, 4):
                top = {"type": "topic", "session": sess, "id": tid, "revision": rev, "source_lang": "ru",
                       "label": f"Тема {i}", "title": f"Заголовок {i} r{rev}", "what_it_is": f"Описание {rev}"}
                top["source_hash"] = compute_source_hash(top)
                events.append(top)
                if rev <= 2:
                    events.append({
                        "type": "translation", "session": sess, "target_type": "topic", "id": tid, "revision": rev,
                        "source_hash": top["source_hash"], "lang": "en",
                        "fields": {"title": f"Title {i} r{rev}"}, "model": DEFAULT_TRANSLATE_MODEL,
                    })

        # Insights with metadata-only analyse update racing with read() text update
        ins1 = {"type": "insight", "session": sess, "id": "t_1", "turn_id": "t_1", "revision": 1,
                "source_lang": "ru", "headline": "Заголовок 1", "now": "Сейчас 1"}
        ins1["source_hash"] = compute_source_hash(ins1)
        ins_meta = {"type": "insight", "session": sess, "id": "t_1", "turn_id": "t_1",
                    "source_lang": "ru", "analysis": "done", "claims": 2}
        events.extend([
            ins1,
            ins_meta,
            {"type": "translation", "session": sess, "target_type": "insight", "id": "t_1", "revision": 1,
             "source_hash": ins1["source_hash"], "lang": "en",
             "fields": {"headline": "Headline 1", "now": "Now 1"}, "model": DEFAULT_TRANSLATE_MODEL},
        ])

        # Points across 2 revisions
        pts1 = {"type": "points", "session": sess, "id": "t_1", "turn_id": "t_1", "revision": 1, "source_lang": "ru",
                "points": {"c_1_1": {"point": "Пункт v1", "kind": "fact"}}}
        pts1["source_hash"] = compute_source_hash(pts1)
        pts2 = {"type": "points", "session": sess, "id": "t_1", "turn_id": "t_1", "revision": 2, "source_lang": "ru",
                "points": {"c_1_1": {"point": "Пункт v2", "kind": "fact"}}}
        pts2["source_hash"] = compute_source_hash(pts2)
        events.extend([
            pts1,
            {"type": "translation", "session": sess, "target_type": "points", "id": "t_1", "revision": 1,
             "source_hash": pts1["source_hash"], "lang": "en",
             "fields": {"points": {"c_1_1": {"point": "Point v1"}}}, "model": DEFAULT_TRANSLATE_MODEL},
            pts2,
        ])

        # Retractions for claims 7 & 8 (higher revision 3)
        events.append({"type": "claim.retract", "session": sess, "id": "c_7_1", "turn_id": "t_7", "revision": 3})
        events.append({"type": "claim.retract", "session": sess, "id": "c_8_1", "turn_id": "t_8", "revision": 3})
        return events

    def test_shuffled_replay_250_shuffles_zero_stale_translations(self):
        rng = random.Random(2026)
        corpus = self._build_replay_corpus()
        stale_count = 0

        for _ in range(250):
            shuffled = list(corpus)
            rng.shuffle(shuffled)
            st = server.fold(shuffled)

            # Retracted claims must never be present or carry translations
            self.assertNotIn("c_7_1", st["claims"])
            self.assertNotIn("c_8_1", st["claims"])
            self.assertNotIn("c_7_1", st["translations"].get("claim", {}))
            self.assertNotIn("c_8_1", st["translations"].get("claim", {}))

            # Every attached translation MUST match active content's exact revision & source_hash
            for cid, tx_by_lang in st["translations"].get("claim", {}).items():
                self.assertIn(cid, st["claims"])
                for lang, tx in tx_by_lang.items():
                    if not translation_matches(st["claims"][cid], tx, lang):
                        stale_count += 1
                    self.assertNotIn("CORRUPT", tx["fields"].get("argument", ""))

            for kid, tx_by_lang in st["translations"].get("check", {}).items():
                self.assertIn(kid, st["checks"])
                for lang, tx in tx_by_lang.items():
                    if not translation_matches(st["checks"][kid], tx, lang):
                        stale_count += 1

            for tid, tx_by_lang in st["translations"].get("topic", {}).items():
                self.assertIn(tid, st["topics"])
                for lang, tx in tx_by_lang.items():
                    if not translation_matches(st["topics"][tid], tx, lang):
                        stale_count += 1

            # Topics only had translations for rev 1..2 while current is rev 3 -> zero topic translations!
            self.assertEqual(st["translations"].get("topic", {}), {})

            # Points only had rev 1 translation while current is rev 2 -> zero points translations!
            self.assertEqual(st["translations"].get("points", {}), {})

            # Insight metadata-only update must NOT break the rev 1 text translation regardless of order!
            self.assertIn("en", st["translations"].get("insight", {}).get("t_1", {}))
            self.assertEqual(st["insights"]["t_1"]["analysis"], "done")
            self.assertEqual(st["insights"]["t_1"]["headline"], "Заголовок 1")

            # Even claims (2, 4, 6) MUST have rev 2 translation; odd claims (1, 3, 5) must NOT have stale rev 1!
            for cid in ("c_2_1", "c_4_1", "c_6_1"):
                self.assertEqual(st["translations"]["claim"][cid]["en"]["revision"], 2)
            for cid in ("c_1_1", "c_3_1", "c_5_1"):
                self.assertNotIn(cid, st["translations"].get("claim", {}))

        self.assertEqual(stale_count, 0)

    def test_reset_and_retraction_boundary(self):
        sess = "ru-reset"
        c1 = {
            "type": "claim",
            "session": sess,
            "id": "c_1",
            "revision": 1,
            "source_lang": "ru",
            "argument": "До сброса",
        }
        c1["source_hash"] = compute_source_hash(c1)
        tx1 = {
            "type": "translation",
            "session": sess,
            "target_type": "claim",
            "id": "c_1",
            "revision": 1,
            "source_hash": c1["source_hash"],
            "lang": "en",
            "fields": {"argument": "Before reset"},
            "model": DEFAULT_TRANSLATE_MODEL,
        }

        c_after = {
            "type": "claim",
            "session": sess,
            "id": "c_1",
            "revision": 1,
            "source_lang": "ru",
            "argument": "После сброса",
        }
        c_after["source_hash"] = compute_source_hash(c_after)

        # Stale pre-reset translation arrives AFTER session.reset and new content with different source_hash
        st = server.fold([c1, tx1, {"type": "session.reset", "session": sess}, c_after, tx1])
        self.assertEqual(st["claims"]["c_1"]["argument"], "После сброса")
        self.assertNotIn("c_1", st["translations"].get("claim", {}))

        # Stale pre-reset translation arriving after reset with NO new claim must stay unattached
        st2 = server.fold([c1, tx1, {"type": "session.reset", "session": sess}, tx1])
        self.assertEqual(st2["claims"], {})
        self.assertEqual(st2["translations"], {})

        # Retraction removes claim and any translation even if translation arrives after retract
        retract = {"type": "claim.retract", "session": sess, "id": "c_1", "revision": 2}
        st3 = server.fold([c1, retract, tx1])
        self.assertEqual(st3["claims"], {})
        self.assertEqual(st3["translations"], {})


# 3. Fact-check fingerprint and claim publication


class FactcheckFingerprintAndStampTests(unittest.IsolatedAsyncioTestCase):
    def test_claim_fingerprint_ignores_revision_source_hash_and_source_lang(self):
        base_claim = {
            "type": "claim", "id": "c_0001_1", "turn_id": "t_0001", "session": "ru-1",
            "speaker": "Николай Коломейцев", "argument": "Заявил о росте цен.", "quote": "цены выросли",
            "checkable": True,
        }
        stamped_v1 = {**base_claim, "revision": 1, "source_hash": "abcdef1234567890", "source_lang": "ru"}
        stamped_v2 = {**base_claim, "revision": 2, "source_hash": "0000000000000000", "source_lang": "en"}
        changed = {**stamped_v1, "argument": "Другое заявление."}

        self.assertEqual(fingerprint(base_claim), fingerprint(stamped_v1))
        self.assertEqual(fingerprint(base_claim), fingerprint(stamped_v2))
        self.assertNotEqual(fingerprint(base_claim), fingerprint(changed))

    async def test_factcheck_worker_publish_stamps_monotonic_revision_and_source_hash(self):
        ru_cfg = _ru_session()
        posted: list[dict] = []

        async def mock_post(url, json=None, timeout=None):
            posted.append(json)
            return httpx.Response(200, json={"seq": [len(posted)]}, request=httpx.Request("POST", url))

        client = MagicMock()
        client.post = AsyncMock(side_effect=mock_post)

        with patch.object(fc_worker, "check_revisions", RevisionTracker()), \
             patch("despatch.factcheck.worker.all_sessions", return_value={ru_cfg.id: ru_cfg}):
            claim = {"id": "c_0001_1", "session": ru_cfg.id, "t_audio": 10.0, "source_lang": "ru"}
            chk = fc_worker.initial_check(claim)
            await fc_worker.publish(client, chk.copy())
            chk["summary"] = "Reading sources."
            await fc_worker.publish(client, chk.copy())
            chk["status"] = "supported"
            chk["summary"] = "Подтверждено данными Росстата."
            chk["conclusion"] = "Данные подтверждены."
            chk["final"] = True
            await fc_worker.publish(client, chk.copy())

        self.assertEqual([e["revision"] for e in posted], [1, 2, 3])
        self.assertEqual({e["source_lang"] for e in posted}, {"ru"})
        self.assertEqual(len({e["source_hash"] for e in posted}), 3)

    async def test_translator_never_republishes_claim_event(self):
        ru_cfg = _ru_session()
        hub = Hub()
        published_events: list[dict] = []
        orig_publish = hub.publish

        def spy_publish(events):
            published_events.extend(events)
            return orig_publish(events)

        hub.publish = spy_publish

        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(return_value=_mock_mistral_response({
            "argument": "Stated that minimum wage rose to 22,440 rubles.",
            "topic": "Social policy",
            "quote_en": "the minimum wage rose to 22,440 rubles",
            "context": [{"term": "МРОТ", "explanation": "Minimum wage in Russia."}],
        }))

        tracker = RevisionTracker()
        claim = tracker.stamp(
            {
                "type": "claim",
                "session": ru_cfg.id,
                "id": "c_0001_1",
                "turn_id": "t_0001",
                "argument": "Заявил, что МРОТ вырос до 22 440 рублей.",
                "topic": "Социальная политика",
                "quote": "МРОТ вырос до 22 440 рублей",
                "checkable": True,
                "context": [
                    {
                        "term": "МРОТ",
                        "kind": "acronym",
                        "explanation": "Минимальный размер оплаты труда.",
                        "confidence": "high",
                    }
                ],
            },
            "ru",
        )
        hub.publish([claim])
        published_events.clear()  # only watch what the translator emits

        svc = TranslatorService(
            mistral=mistral,
            sessions_fn=lambda: {ru_cfg.id: ru_cfg},
            publish_fn=lambda ev: hub.publish([ev]),
        )
        tx = await svc.translate_event(claim, "en", publish=True)
        self.assertIsNotNone(tx)
        self.assertEqual([e["type"] for e in published_events], ["translation"])
        self.assertEqual(sum(1 for e in hub.events if e["type"] == "claim"), 1)
        # Quote field never modified in place; only companion quote_en labelled as translation
        self.assertEqual(claim["quote"], "МРОТ вырос до 22 440 рублей")
        self.assertNotIn("quote", tx["fields"])
        self.assertEqual(tx["fields"]["quote_en"], "the minimum wage rose to 22,440 rubles")
        self.assertTrue(tx["fields"]["quote_en_is_translation"])
        self.assertEqual(tx["fields"]["context"][0]["term"], "МРОТ")


# 4. Translator retry, fallback, backfill, glossary and prewarm


class TranslatorServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_numeric_mismatch_retries_with_medium_and_succeeds(self):
        zh_cfg = _zh_session()
        mistral = MagicMock()
        # First call (Small) makes the exact Phase 0 10x error: 6万亿元 -> 60,000 billion yuan
        # Second call (Medium) corrects it to 6 trillion yuan
        mistral.chat.complete_async = AsyncMock(side_effect=[
            _mock_mistral_response({
                "argument": "Stated that this year's GDP increment can exceed 60,000 billion yuan.",
                "topic": "Macroeconomy",
                "quote_en": "GDP increment can exceed 60,000 billion yuan",
                "context": [],
            }),
            _mock_mistral_response({
                "argument": "Stated that this year's GDP increment can exceed 6 trillion yuan.",
                "topic": "Macroeconomy",
                "quote_en": "GDP increment can exceed 6 trillion yuan",
                "context": [],
            }),
        ])

        tracker = RevisionTracker()
        claim = tracker.stamp({
            "type": "claim", "session": zh_cfg.id, "id": "c_zh_10", "turn_id": "t_10",
            "argument": "表示今年经济总量增量可以超过6万亿元。",
            "topic": "宏观经济",
            "quote": "经济总量的增量可以超过6万亿元",
            "context": [],
        }, "zh")

        svc = TranslatorService(mistral=mistral, sessions_fn=lambda: {zh_cfg.id: zh_cfg})
        tx = await svc.translate_event(claim, "en", publish=False)

        self.assertIsNotNone(tx)
        self.assertEqual(mistral.chat.complete_async.await_count, 2)
        self.assertEqual(mistral.chat.complete_async.await_args_list[0].kwargs["model"], DEFAULT_TRANSLATE_MODEL)
        self.assertEqual(mistral.chat.complete_async.await_args_list[1].kwargs["model"], DEFAULT_FALLBACK_MODEL)
        self.assertEqual(tx["model"], DEFAULT_FALLBACK_MODEL)
        self.assertIn("6 trillion yuan", tx["fields"]["argument"])

    async def test_numeric_mismatch_both_models_emit_exact_match_failure_and_new_revision_retries(self):
        zh_cfg = _zh_session()
        published: list[dict] = []
        mistral = MagicMock()
        # Both Small and Medium drop the 10万亿元 legal cap from zh_15!
        bad_payload = {
            "argument": "Under Article 35 of the Budget Law, provinces may issue local government bonds.",
            "topic": "Fiscal law",
            "quote_en": "provinces may issue local government bonds",
            "context": [],
        }
        mistral.chat.complete_async = AsyncMock(side_effect=[
            _mock_mistral_response(bad_payload),
            _mock_mistral_response(bad_payload),
        ])

        tracker = RevisionTracker()
        claim = tracker.stamp({
            "type": "claim", "session": zh_cfg.id, "id": "c_zh_15", "turn_id": "t_15",
            "argument": "依据《预算法》第三十五条，地方可发行债券，但不得突破全国人大批准的10万亿元化债限额。",
            "topic": "财政法",
            "quote": "不得突破全国人大批准的10万亿元化债限额",
            "context": [],
        }, "zh")

        svc = TranslatorService(
            mistral=mistral,
            sessions_fn=lambda: {zh_cfg.id: zh_cfg},
            publish_fn=published.append,
        )
        tx = await svc.translate_event(claim, "en", publish=True)

        self.assertEqual(published, [tx])
        self.assertEqual(tx["status"], "failed")
        self.assertNotIn("fields", tx)
        self.assertTrue(translation_matches(claim, tx, "en"))
        self.assertIsNone(svc.schedule(claim, "en"))
        folded = server.fold([claim, tx])
        result = apply_translation_companion(claim, folded["translations"]["claim"][claim["id"]]["en"], lang="en")
        self.assertTrue(result["translation_failed"])
        self.assertFalse(result["translation_pending"])
        self.assertIsNone(result["translation"])
        self.assertEqual(result["quote"], claim["quote"])
        self.assertEqual(mistral.chat.complete_async.await_count, 2)
        self.assertEqual(len(svc.failed), 1)
        mistral.chat.complete_async.side_effect = None
        mistral.chat.complete_async.return_value = _mock_mistral_response({
            **bad_payload, "argument": "Under Article 35 of the Budget Law, provinces may issue bonds "
                                       "but must not exceed the 10 trillion yuan cap.",
            "quote_en": "Must not exceed the 10 trillion yuan cap.",
        })
        newer = tracker.stamp(dict(claim), "zh")
        self.assertTrue(apply_translation_companion(newer, tx, lang="en")["translation_pending"])
        repaired = await svc.schedule(newer, "en")
        self.assertTrue(translation_matches(newer, repaired, "en"))
        self.assertFalse(apply_translation_companion(newer, repaired, lang="en")["translation_failed"])

    async def test_models_are_env_overridable_and_glossary_included(self):
        ru_cfg = _ru_session()
        gloss = build_glossary(ru_cfg)
        prompt_text = gloss.format_for_prompt("en")
        self.assertIn("Николай Коломейцев", prompt_text)
        self.assertIn("Коломейцев", prompt_text)
        self.assertIn("КПРФ", prompt_text)
        self.assertIn("Государственная Дума", prompt_text)
        self.assertIn("МРОТ", prompt_text)

        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(return_value=_mock_mistral_response({
            "argument": "Stated that inflation reached 9.52%.",
            "topic": "Budget",
            "quote_en": "",
            "context": [],
        }))

        tracker = RevisionTracker()
        claim = tracker.stamp(
            {
                "type": "claim",
                "session": ru_cfg.id,
                "id": "c_1",
                "turn_id": "t_1",
                "argument": "Коломейцев заявил, что инфляция достигла 9,52%.",
                "topic": "Бюджет",
                "quote": "",
                "context": [],
            },
            "ru",
        )

        with patch.dict(os.environ, {
            "DESPATCH_TRANSLATE_MODEL": "custom-small",
            "DESPATCH_TRANSLATE_FALLBACK_MODEL": "custom-medium",
        }):
            svc = TranslatorService(mistral=mistral, sessions_fn=lambda: {ru_cfg.id: ru_cfg})
            self.assertEqual(svc.primary_model, "custom-small")
            self.assertEqual(svc.fallback_model, "custom-medium")
            tx = await svc.translate_event(claim, "en", publish=False)
            self.assertEqual(tx["model"], "custom-small")
            sys_msg = mistral.chat.complete_async.await_args.kwargs["messages"][0]["content"]
            self.assertIn("SESSION GLOSSARY", sys_msg)
            self.assertIn("Коломейцев", sys_msg)
            self.assertNotIn("МРОТ", sys_msg)

    async def test_factcheck_translation_preserves_status_citations_and_verbatim_quote(self):
        ru_cfg = _ru_session()
        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(return_value=_mock_mistral_response({
            "summary": "Official Rosstat data confirms inflation was 9.52% in 2024.",
            "conclusion": "Rosstat confirms 9.52% inflation in 2024.",
            "source_quotes": [
                {"url": "https://rosstat.gov.ru/cpi", "quote_en": "Inflation in 2024 amounted to 9.52%."}
            ],
        }))

        tracker = RevisionTracker()
        check = tracker.stamp({
            "type": "check", "session": ru_cfg.id, "id": "k_1", "claim_id": "c_1",
            "status": "supported",
            "summary": "Официальные данные Росстата подтверждают инфляцию 9,52% в 2024 году.",
            "conclusion": "Росстат подтверждает инфляцию 9,52% в 2024 году.",
            "sources": [{
                "label": "Росстат", "url": "https://rosstat.gov.ru/cpi",
                "quote": "Инфляция в 2024 году составила 9,52%.", "publisher": "Росстат", "date": "2025-01-15",
            }],
            "final": True,
        }, "ru")

        svc = TranslatorService(mistral=mistral, sessions_fn=lambda: {ru_cfg.id: ru_cfg})
        tx = await svc.translate_event(check, "en", publish=False)
        self.assertIsNotNone(tx)
        self.assertNotIn("status", tx["fields"])
        self.assertEqual(tx["fields"]["summary"], "Official Rosstat data confirms inflation was 9.52% in 2024.")
        self.assertEqual(tx["fields"]["conclusion"], "Rosstat confirms 9.52% inflation in 2024.")
        self.assertEqual(tx["fields"]["sources"][0]["url"], "https://rosstat.gov.ru/cpi")
        self.assertEqual(tx["fields"]["sources"][0]["quote_en"], "Inflation in 2024 amounted to 9.52%.")
        self.assertTrue(tx["fields"]["sources"][0]["quote_is_translation"])
        self.assertNotIn("quote", tx["fields"]["sources"][0])
        # Original check evidence quote stays untouched
        self.assertEqual(check["sources"][0]["quote"], "Инфляция в 2024 году составила 9,52%.")

    async def test_required_quote_companions_retry_on_missing_blank_or_wrong_source(self):
        cfg = _ru_session()
        url = "https://rosstat.gov.ru/2025/01"
        cases = (
            (
                {"type": "claim", "argument": "Бюджет утверждён.", "quote": "Бюджет утверждён"},
                {"argument": "The budget was approved.", "topic": ""},
                {"quote_en": "The budget was approved"},
                "quote_en",
            ),
            (
                {
                    "type": "check",
                    "summary": "Аргумент подтверждён.",
                    "sources": [{"url": url, "quote": "Бюджет утверждён"}],
                },
                {
                    "summary": "The claim is supported.",
                    "conclusion": "",
                    "source_quotes": [{"url": f"{url}/other", "quote_en": "An unrelated source"}],
                },
                {"source_quotes": [{"url": url, "quote_en": "The budget was approved"}]},
                "sources",
            ),
            (
                {"type": "insight", "headline": "Бюджет утверждён.", "position_quote": "Бюджет утверждён"},
                {
                    "headline": "The budget was approved.",
                    "now": "",
                    "answer_note": "",
                    "position_reason": "",
                    "position_quote_en": "  ",
                },
                {"position_quote_en": "The budget was approved"},
                "position_quote_en",
            ),
        )
        for source, incomplete, replacement, key in cases:
            with self.subTest(kind=source["type"]):
                mistral = MagicMock()
                mistral.chat.complete_async = AsyncMock(side_effect=[
                    _mock_mistral_response(incomplete), _mock_mistral_response(incomplete | replacement),
                ])
                svc = TranslatorService(mistral=mistral, sessions_fn=lambda: {cfg.id: cfg})
                event = RevisionTracker().stamp({**source, "session": cfg.id, "id": "one"}, "ru")
                result = await svc.translate_event(event, "en", publish=False)
                self.assertEqual(result["model"], DEFAULT_FALLBACK_MODEL)
                self.assertTrue(result["fields"][key])
                self.assertNotIn("quote", result["fields"])
                self.assertNotIn("position_quote", result["fields"])

    async def test_fixed_check_messages_publish_without_a_model(self):
        cfg = _ru_session()
        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock()
        svc = TranslatorService(mistral=mistral, sessions_fn=lambda: {cfg.id: cfg})
        tracker = RevisionTracker()
        for source, expected in [
            ("Проверяем источники.", "Checking sources."),
            ("Reading sources.", "Reading sources."),
            ("Не удалось подтвердить ни одной цитаты из источников в поддержку предложенного вердикта.",
             "No source quotation could be verified for the proposed verdict."),
        ]:
            event = tracker.stamp({"type": "check", "session": cfg.id, "claim_id": "c_0003_4", "summary": source}, "ru")
            result = await svc.translate_event(event, "en", publish=False)
            self.assertEqual(result["fields"]["summary"], expected)
        mistral.chat.complete_async.assert_not_awaited()

    async def test_topic_retries_when_model_copies_native_heading(self):
        cfg = _zh_session()
        event = RevisionTracker().stamp({
            "type": "topic", "id": "economy", "session": cfg.id, "label": "经济", "title": "2026年经济增长目标",
        }, "zh")
        native = {"label": "经济", "title": "2026年经济增长目标", "what_it_is": "", "the_argument": "",
                  "where_it_stands": "", "sides": []}
        english = {**native, "label": "Economy", "title": "2026 economic growth target"}
        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(
            side_effect=[_mock_mistral_response(native), _mock_mistral_response(english)]
        )
        svc = TranslatorService(mistral=mistral, sessions_fn=lambda: {cfg.id: cfg})
        result = await svc.translate_event(event, "en", publish=False)
        self.assertEqual(result["model"], DEFAULT_FALLBACK_MODEL)
        self.assertEqual(result["fields"]["title"], "2026 economic growth target")

    async def test_drain_waits_for_unread_revision_and_allows_newer_work_to_overtake(self):
        cfg = _ru_session()
        tracker = RevisionTracker()
        hub = Hub()
        stream = asyncio.Queue()
        old_started, old_release, new_published = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class EventStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                while True:
                    yield await stream.get()

        def serve(request):
            if request.url.path == "/state":
                return httpx.Response(200, json={"seq": 0, "sessions": {}})
            return httpx.Response(200, stream=EventStream())

        def push(summary):
            event = tracker.stamp(
                {"type": "check", "session": cfg.id, "claim_id": "c_0003_1", "summary": summary}, "ru"
            )
            seq, = hub.publish([event])
            stream.put_nowait(f"id: {seq}\ndata: {json.dumps(event)}\n\n".encode())
            return seq

        async def complete(**kwargs):
            payload = json.loads(kwargs["messages"][1]["content"].split("\n\n", 1)[0])
            if payload["summary"] == "Первый вывод.":
                old_started.set()
                await old_release.wait()
                summary = "First finding."
            else:
                summary = "" if kwargs["model"] == DEFAULT_TRANSLATE_MODEL else "New finding."
            return _mock_mistral_response({"summary": summary, "conclusion": "", "source_quotes": []})

        def publish(event):
            hub.publish([event])
            if event["revision"] == 2:
                new_published.set()

        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(side_effect=complete)
        svc = TranslatorService(hub_url="https://hub.test", mistral=mistral, concurrency=2,
                                sessions_fn=lambda: {cfg.id: cfg}, publish_fn=publish)
        svc.viewer_joined(cfg.id, "en", trigger_backfill=False)
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            async with asyncio.timeout(5):
                runner = asyncio.create_task(svc.run(client))
                drain = asyncio.create_task(svc.drain(through_seq=2))
                try:
                    await asyncio.sleep(0)
                    self.assertFalse(drain.done())
                    push("Первый вывод.")
                    await old_started.wait()
                    self.assertEqual(push("Новый вывод."), 2)
                    await new_published.wait()
                    self.assertFalse(drain.done())
                    old_release.set()
                    await drain
                finally:
                    runner.cancel()
                    drain.cancel()
                    await asyncio.gather(runner, drain, return_exceptions=True)

        self.assertEqual([e["revision"] for e in hub.events if e["type"] == "translation"], [2, 1])
        tx = server.fold(hub.events)["translations"]["check"]["c_0003_1"]["en"]
        self.assertEqual(tx["fields"]["summary"], "New finding.")
        self.assertEqual(tx["model"], DEFAULT_FALLBACK_MODEL)

    async def test_skip_session_when_source_language_equals_target_language(self):
        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock()
        tracker = RevisionTracker()
        en_claim = tracker.stamp({
            "type": "claim", "session": CAMERON.id, "id": "c_en_1", "turn_id": "t_1",
            "argument": "Said the UK secured a special status.", "topic": "EU deal", "quote": "special status",
        }, "en")

        svc = TranslatorService(mistral=mistral, sessions_fn=lambda: {CAMERON.id: CAMERON}, prewarm_all=True)
        self.assertIsNone(await svc.translate_event(en_claim, "en", publish=False))
        self.assertEqual(svc.handle_event(en_claim), [])
        mistral.chat.complete_async.assert_not_awaited()

    async def test_restart_backfill_translates_missing_and_skips_present(self):
        ru_cfg = _ru_session()
        hub = Hub()
        tracker = RevisionTracker()

        c1 = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_1", "turn_id": "t_1",
            "argument": "Первое заявление.", "topic": "Бюджет", "quote": "первое",
        }, "ru")
        c2 = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_2", "turn_id": "t_2",
            "argument": "Второе заявление.", "topic": "Налоги", "quote": "второе",
        }, "ru")
        # c_1 ALREADY has a matching rev 1 translation; c_2 does NOT; c_3 has a STALE rev 1 tx while c_3 is rev 2!
        c3_v1 = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_3", "turn_id": "t_3",
            "argument": "Третье v1.", "topic": "Пенсии", "quote": "третье v1",
        }, "ru")
        c3_v2 = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_3", "turn_id": "t_3",
            "argument": "Третье v2.", "topic": "Пенсии", "quote": "третье v2",
        }, "ru")

        hub.publish([
            c1,
            {"type": "translation", "session": ru_cfg.id, "target_type": "claim", "id": "c_1",
             "revision": c1["revision"], "source_hash": c1["source_hash"], "lang": "en",
             "fields": {"argument": "First claim.", "topic": "Budget"}, "model": DEFAULT_TRANSLATE_MODEL},
            c2,
            c3_v1,
            {"type": "translation", "session": ru_cfg.id, "target_type": "claim", "id": "c_3",
             "revision": c3_v1["revision"], "source_hash": c3_v1["source_hash"], "lang": "en",
             "fields": {"argument": "Third v1.", "topic": "Pensions"}, "model": DEFAULT_TRANSLATE_MODEL},
            c3_v2,
        ])

        translated_inputs: list[str] = []

        async def fake_complete(**kwargs):
            payload = json.loads(kwargs["messages"][1]["content"])
            translated_inputs.append(payload["argument"])
            return _mock_mistral_response({
                "argument": f"EN: {payload['argument']}",
                "topic": f"EN: {payload['topic']}",
                "quote_en": f"EN: {payload['quote']}",
                "context": [],
            })

        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(side_effect=fake_complete)

        hub_app = create_hub_app(hub)
        transport = httpx.ASGITransport(app=hub_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://hub.test") as client:
            svc = TranslatorService(
                hub_url="http://hub.test",
                mistral=mistral,
                sessions_fn=lambda: {ru_cfg.id: ru_cfg},
                prewarm_all=True,
            )
            seq = await svc.backfill(client)
            self.assertEqual(seq, 6)

        # c_1 was skipped; c_2 and c_3 (v2) were translated!
        self.assertEqual(sorted(translated_inputs), ["Второе заявление.", "Третье v2."])
        st = server.fold([e for e in hub.events if e.get("session") == ru_cfg.id])
        self.assertEqual(st["translations"]["claim"]["c_1"]["en"]["fields"]["argument"], "First claim.")
        self.assertEqual(st["translations"]["claim"]["c_2"]["en"]["fields"]["argument"], "EN: Второе заявление.")
        self.assertEqual(st["translations"]["claim"]["c_3"]["en"]["revision"], 2)
        self.assertEqual(st["translations"]["claim"]["c_3"]["en"]["fields"]["argument"], "EN: Третье v2.")

    async def test_prewarm_trigger_eager_only_when_english_viewer_subscribed(self):
        ru_cfg = _ru_session()
        hub = Hub()
        tracker = RevisionTracker()

        mistral = MagicMock()
        mistral.chat.complete_async = AsyncMock(return_value=_mock_mistral_response({
            "argument": "Translated claim.", "topic": "Budget", "quote_en": "translated quote", "context": [],
        }))

        svc = TranslatorService(
            mistral=mistral,
            sessions_fn=lambda: {ru_cfg.id: ru_cfg},
            publish_fn=lambda ev: hub.publish([ev]),
            prewarm_all=False,
        )

        # 1. No English viewer subscribed -> incoming Russian claim is NOT eagerly translated
        c1 = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_1", "turn_id": "t_1",
            "argument": "Заявление без зрителей.", "topic": "Бюджет", "quote": "цитата без зрителей",
        }, "ru")
        hub.publish([c1])
        tasks = svc.handle_event(c1)
        self.assertEqual(tasks, [])
        mistral.chat.complete_async.assert_not_awaited()

        # 2. English viewer subscribes -> prewarm turns ON, new claims ARE eagerly translated
        svc.viewer_joined(ru_cfg.id, "en", trigger_backfill=False)
        self.assertTrue(svc.is_prewarmed(ru_cfg.id, "en"))
        c2 = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_2", "turn_id": "t_2",
            "argument": "Заявление при английском зрителе.", "topic": "Бюджет", "quote": "цитата при зрителе",
        }, "ru")
        hub.publish([c2])
        tasks2 = svc.handle_event(c2)
        self.assertEqual(len(tasks2), 1)
        await asyncio.gather(*tasks2)
        self.assertEqual(mistral.chat.complete_async.await_count, 1)

        # 3. English viewer disconnects -> prewarm turns OFF again
        svc.viewer_left(ru_cfg.id, "en")
        self.assertFalse(svc.is_prewarmed(ru_cfg.id, "en"))
        c3 = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_3", "turn_id": "t_3",
            "argument": "После отключения зрителя.", "topic": "Бюджет", "quote": "цитата после отключения",
        }, "ru")
        hub.publish([c3])
        self.assertEqual(svc.handle_event(c3), [])
        self.assertEqual(mistral.chat.complete_async.await_count, 1)


# ------------------------------------------------------------------------------------ 5. Live API endpoints


class LiveApiTranslationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ru_cfg = _ru_session()
        self.test_hub = Hub()
        self.test_revisions = RevisionTracker()
        self.mock_mistral = MagicMock()
        self.test_translator = TranslatorService(
            mistral=self.mock_mistral,
            sessions_fn=lambda: {self.ru_cfg.id: self.ru_cfg, CAMERON.id: CAMERON, SPAIN_DEBATE.id: SPAIN_DEBATE},
            publish_fn=lambda ev: self.test_hub.publish([ev]),
        )

    def _patch_server(self, *, translate="0"):
        sessions_map = {self.ru_cfg.id: self.ru_cfg, CAMERON.id: CAMERON, SPAIN_DEBATE.id: SPAIN_DEBATE}
        return (
            patch.object(server, "hub", self.test_hub),
            patch.object(server, "revisions", self.test_revisions),
            patch.object(server, "translator", self.test_translator),
            patch.object(server, "runtimes", {}),
            patch("despatch.live.server.all_sessions", return_value=sessions_map),
            patch.dict(os.environ, {"DESPATCH_FACTCHECK": "0", "DESPATCH_TRANSLATE": translate}),
        )

    def test_state_without_lang_is_byte_identical_to_legacy_shape(self):
        # Populate legacy-style UK session events + a Russian session with translations
        self.test_hub.publish([
            {"type": "turn", "session": CAMERON.id, "id": "t_0001", "speaker": "David Cameron",
             "party": "Conservative", "side": "government", "t_start": 10.0, "t_end": 25.0, "text": "Hello."},
            {"type": "claim", "session": CAMERON.id, "id": "c_0001_1", "turn_id": "t_0001",
             "argument": "Said hello.", "topic": "Opening", "topic_id": "opening", "quote": "Hello.", "t_audio": 12.0},
            {"type": "points", "session": CAMERON.id, "id": "t_0001", "turn_id": "t_0001",
             "points": {"c_0001_1": {"point": "Greets the House.", "kind": "procedure"}}},
        ])

        p1, p2, p3, p4, p5, p6 = self._patch_server()
        with p1, p2, p3, p4, p5, p6:
            client = TestClient(server.api)
            res = client.get("/live/state", params={"session": CAMERON.id})
            self.assertEqual(res.status_code, 200)
            # Exact legacy key set (no 'lang', no 'translations', no 'translation_pending')
            expected = {
                "session": CAMERON.id,
                "turns": [self.test_hub.events[0]],
                "claims": [self.test_hub.events[1]],
                "checks": [],
                "speakers": [],
                "insights": [],
                "points": {"t_0001": {"c_0001_1": {"point": "Greets the House.", "kind": "procedure"}}},
                "topics": [],
                "divisions": [],
                "floor": [],
                "graph": {"nodes": [], "edges": []},
                "briefing": None,
                "coverage": [[10.0, 25.0]],  # the exact legacy turn, without padding
                "status": None,
            }
            self.assertEqual(res.content, json.dumps(expected, separators=(",", ":")).encode("utf-8"))

    def test_state_with_lang_attaches_companion_data_and_pending_without_overwriting_native(self):
        c1 = self.test_revisions.stamp({
            "type": "claim", "session": self.ru_cfg.id, "id": "c_1", "turn_id": "t_1",
            "argument": "Заявил о ставке 21%.", "topic": "Экономика", "topic_id": "economy",
            "quote": "ставка 21%", "t_audio": 10.0,
        }, "ru")
        c2 = self.test_revisions.stamp({
            "type": "claim", "session": self.ru_cfg.id, "id": "c_2", "turn_id": "t_1",
            "argument": "Заявил о дефиците.", "topic": "Бюджет", "topic_id": "budget",
            "quote": "дефицит бюджета", "t_audio": 12.0,
        }, "ru")
        pts = self.test_revisions.stamp({
            "type": "points", "session": self.ru_cfg.id, "id": "t_1", "turn_id": "t_1",
            "points": {"c_1": {"point": "Ставка 21%.", "kind": "fact"}},
        }, "ru")
        ins = self.test_revisions.stamp({
            "type": "insight", "session": self.ru_cfg.id, "id": "t_1", "turn_id": "t_1",
            "headline": "Макаров о ставке", "now": "Обсуждают ставку.", "position_quote": "ставка 21%",
        }, "ru")

        self.test_hub.publish(
            [
                c1,
                c2,
                pts,
                ins,
                {
                    "type": "translation",
                    "session": self.ru_cfg.id,
                    "target_type": "claim",
                    "id": "c_1",
                    "revision": c1["revision"],
                    "source_hash": c1["source_hash"],
                    "lang": "en",
                    "fields": {
                        "argument": "Stated the rate is 21%.",
                        "topic": "Economy",
                        "quote_en": "rate is 21%",
                        "quote_en_is_translation": True,
                    },
                    "model": DEFAULT_TRANSLATE_MODEL,
                },
                {
                    "type": "translation",
                    "session": self.ru_cfg.id,
                    "target_type": "points",
                    "id": "t_1",
                    "revision": pts["revision"],
                    "source_hash": pts["source_hash"],
                    "lang": "en",
                    "fields": {"points": {"c_1": {"point": "Rate is 21%."}}},
                    "model": DEFAULT_TRANSLATE_MODEL,
                },
            ]
        )

        # Disable lazy background task inside sync TestClient by setting _mistral=None
        self.test_translator._mistral = None
        p1, p2, p3, p4, p5, p6 = self._patch_server()
        with p1, p2, p3, p4, p5, p6, patch.dict(os.environ, {"MISTRAL_API_KEY": ""}):
            client = TestClient(server.api)
            res = client.get("/live/state", params={"session": self.ru_cfg.id, "lang": "en"})
            self.assertEqual(res.status_code, 200)
            body = res.json()

            self.assertEqual(body["lang"], "en")
            claims_by_id = {c["id"]: c for c in body["claims"]}
            # c_1 has matching translation; native fields untouched!
            self.assertEqual(claims_by_id["c_1"]["argument"], "Заявил о ставке 21%.")
            self.assertEqual(claims_by_id["c_1"]["quote"], "ставка 21%")
            self.assertFalse(claims_by_id["c_1"]["translation_pending"])
            self.assertEqual(claims_by_id["c_1"]["translation"]["fields"]["argument"], "Stated the rate is 21%.")
            self.assertEqual(claims_by_id["c_1"]["translation"]["fields"]["quote_en"], "rate is 21%")

            # c_2 missing translation -> pending marker!
            self.assertEqual(claims_by_id["c_2"]["argument"], "Заявил о дефиците.")
            self.assertIsNone(claims_by_id["c_2"]["translation"])
            self.assertTrue(claims_by_id["c_2"]["translation_pending"])

            # points translated as companion without touching native point or kind
            p_c1 = body["points"]["t_1"]["c_1"]
            self.assertEqual(p_c1["point"], "Ставка 21%.")
            self.assertEqual(p_c1["kind"], "fact")
            self.assertFalse(p_c1["translation_pending"])
            self.assertEqual(p_c1["translation"]["fields"]["point"], "Rate is 21%.")

            # insight missing translation -> pending marker, native untouched
            self.assertEqual(body["insights"][0]["position_quote"], "ставка 21%")
            self.assertTrue(body["insights"][0]["translation_pending"])

            # Requesting native language (?lang=ru) -> NEVER pending
            res_ru = client.get("/live/state", params={"session": self.ru_cfg.id, "lang": "ru"})
            body_ru = res_ru.json()
            for c in body_ru["claims"]:
                self.assertFalse(c["translation_pending"])
                self.assertIsNone(c["translation"])

    async def test_stream_with_lang_registers_prewarm_and_decorates_events(self):
        self.test_translator._mistral = None
        p1, p2, p3, p4, p5, p6 = self._patch_server()
        with p1, p2, p3, p4, p5, p6, patch.dict(os.environ, {"MISTRAL_API_KEY": ""}):
            resp = await server.stream(session=self.ru_cfg.id, lang="en")
            self.assertTrue(self.test_translator.is_prewarmed(self.ru_cfg.id, "en"))
            it = resp.body_iterator
            received: list[dict] = []
            try:
                first = await asyncio.wait_for(anext(it), timeout=2.0)
                self.assertIn(": connected", first)

                c = self.test_revisions.stamp({
                    "type": "claim", "session": self.ru_cfg.id, "id": "c_stream_1", "turn_id": "t_1",
                    "argument": "Заявил о налогах.", "topic": "Налоги", "quote": "налоги",
                }, "ru")
                self.test_hub.publish([c])
                chunk1 = await asyncio.wait_for(anext(it), timeout=2.0)
                for line in chunk1.splitlines():
                    if line.startswith("data:"):
                        received.append(json.loads(line[5:].strip()))

                tx_other = {
                    "type": "translation", "session": self.ru_cfg.id, "target_type": "claim",
                    "id": "c_stream_1", "revision": c["revision"], "source_hash": c["source_hash"],
                    "lang": "es", "fields": {"argument": "Dijo sobre impuestos."}, "model": DEFAULT_TRANSLATE_MODEL,
                }
                tx_en = {
                    "type": "translation", "session": self.ru_cfg.id, "target_type": "claim",
                    "id": "c_stream_1", "revision": c["revision"], "source_hash": c["source_hash"],
                    "lang": "en", "fields": {"argument": "Spoke about taxes."}, "model": DEFAULT_TRANSLATE_MODEL,
                }
                self.test_hub.publish([tx_other, tx_en])

                while len(received) < 2:
                    chunk = await asyncio.wait_for(anext(it), timeout=2.0)
                    for line in chunk.splitlines():
                        if line.startswith("data:"):
                            received.append(json.loads(line[5:].strip()))
            finally:
                await it.aclose()

            # Viewer disconnected -> prewarm must turn OFF!
            self.assertFalse(self.test_translator.is_prewarmed(self.ru_cfg.id, "en"))
            self.assertEqual(len(received), 2)
            # First event is the claim with native fields intact and pending=True
            self.assertEqual(received[0]["type"], "claim")
            self.assertEqual(received[0]["argument"], "Заявил о налогах.")
            self.assertTrue(received[0]["translation_pending"])
            # Second event is the English translation (Spanish translation was filtered out)
            self.assertEqual(received[1]["type"], "translation")
            self.assertEqual(received[1]["lang"], "en")

    def test_runtime_publish_stamps_all_content_event_types_and_increments_revisions(self):
        p1, p2, p3, p4, p5, p6 = self._patch_server()
        with p1, p2, p3, p4, p5, p6:
            rt = server.Runtime(self.ru_cfg, AsyncMock())
            rt.publish({"type": "claim", "id": "c_1", "turn_id": "t_1", "argument": "V1", "topic": "T", "quote": "q"})
            rt.publish({"type": "claim", "id": "c_1", "turn_id": "t_1", "argument": "V2", "topic": "T", "quote": "q"})
            rt.publish(
                {"type": "topic", "id": "budget", "label": "Бюджет", "title": "Бюджет", "what_it_is": "Описание"}
            )
            rt.publish(
                {"type": "points", "id": "t_1", "turn_id": "t_1", "points": {"c_1": {"point": "Пункт", "kind": "fact"}}}
            )
            rt.publish({"type": "insight", "id": "t_1", "turn_id": "t_1", "headline": "Заголовок", "now": "Сейчас"})
            rt.publish({"type": "insight", "id": "t_1", "turn_id": "t_1", "analysis": "done", "claims": 1})
            rt.publish({"type": "briefing", "id": "briefing", "headline": "Брифинг", "summary": "Итог"})

            by_type = {}
            for ev in self.test_hub.events:
                by_type.setdefault(ev["type"], []).append(ev)

            self.assertEqual([e["revision"] for e in by_type["claim"]], [1, 2])
            self.assertNotEqual(by_type["claim"][0]["source_hash"], by_type["claim"][1]["source_hash"])
            self.assertEqual(by_type["claim"][0]["source_lang"], "ru")
            self.assertEqual(by_type["topic"][0]["revision"], 1)
            self.assertTrue(by_type["topic"][0]["source_hash"])
            self.assertEqual(by_type["points"][0]["revision"], 1)
            self.assertTrue(by_type["points"][0]["source_hash"])
            # Text-bearing insight gets rev 1 + hash; metadata-only insight does NOT clobber revision/hash
            self.assertEqual(by_type["insight"][0]["revision"], 1)
            self.assertTrue(by_type["insight"][0]["source_hash"])
            self.assertNotIn("revision", by_type["insight"][1])
            self.assertEqual(by_type["briefing"][0]["revision"], 1)
            self.assertTrue(by_type["briefing"][0]["source_hash"])

    async def test_disabled_translation_skips_live_backfill_and_briefing_translation(self):
        session = self.ru_cfg.id
        self.test_hub.publish([{
            "type": "turn", "session": session, "id": f"t_{i}", "speaker": "Депутат",
            "side": "government", "t_start": 10 * i, "t_end": 10 * i + 5, "text": "Бюджет.",
        } for i in (1, 2)])
        briefing = self.test_revisions.stamp({
            "type": "briefing", "id": "briefing", "session": session,
            "turns": 2, "until": 25, "headline": "Бюджет",
            **server.briefing_freshness.snapshot(server.fold(self.test_hub.events), self.ru_cfg),
        }, "ru")
        self.test_hub.publish([briefing])
        p1, p2, p3, p4, p5, p6 = self._patch_server()
        with (
            p1, p2, p3, p4, p5, p6,
            patch.object(server, "runtime", AsyncMock(return_value=server.Runtime(self.ru_cfg, AsyncMock()))),
            patch.object(self.test_translator, "schedule") as schedule,
            patch.object(self.test_translator, "translate_event", AsyncMock()) as translate,
        ):
            transport = httpx.ASGITransport(app=server.api)
            async with httpx.AsyncClient(transport=transport, base_url="http://live.test") as client:
                params = {"session": session, "lang": "en"}
                self.assertEqual((await client.get("/live/state", params=params)).status_code, 200)
                response = await client.post("/live/briefing", params=params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["headline"], "Бюджет")
        self.assertIsNone(response.json()["translation"])
        schedule.assert_not_called()
        translate.assert_not_awaited()

    async def test_post_briefing_native_generation_and_cached_per_lang_and_revision(self):
        # Seed 2 Russian turns in the hub
        self.test_hub.publish(
            [
                {
                    "type": "turn",
                    "session": self.ru_cfg.id,
                    "id": "t_0001",
                    "speaker": "Николай Коломейцев",
                    "party": "КПРФ",
                    "side": "opposition",
                    "t_start": 10.0,
                    "t_end": 20.0,
                    "text": "Инфляция составила 9,52%.",
                },
                {
                    "type": "turn",
                    "session": self.ru_cfg.id,
                    "id": "t_0002",
                    "speaker": "Андрей Макаров",
                    "party": "Единая Россия",
                    "side": "government",
                    "t_start": 25.0,
                    "t_end": 40.0,
                    "text": "Бюджет 40,29 трлн рублей.",
                },
            ]
        )

        native_briefing_v1 = Briefing(
            headline="Дебаты о бюджете на 40,29 трлн рублей",
            summary="Обсудили инфляцию 9,52% и бюджет 40,29 трлн рублей.",
            key_moments=[Moment(time="12:00", speaker="Николай Коломейцев", what="Указал на инфляцию 9,52%.")],
            sides=[
                SideCase(
                    side="Правительство",
                    case="Бюджет 40,29 трлн.",
                    strongest="Рост доходов.",
                    weakest="Инфляция 9,52%.",
                )
            ],
            unanswered=[
                Unanswered(asked_by="Николай Коломейцев", asked_to="Андрей Макаров", question="Как снизить инфляцию?")
            ],
            flagged=[
                Flagged(
                    speaker="Николай Коломейцев",
                    claim="Ставка 21%",
                    verdict="context",
                    why="Ставка действовала в 2024 году.",
                )
            ],
            commitments=[Commitment(speaker="Андрей Макаров", commitment="Сохранить МРОТ.")],
            quotes=[Quote(turn_id="t_0001", speaker="Николай Коломейцев", quote="Инфляция составила 9,52%.")],
            watch_next=["Проверить исполнение бюджета."],
        )

        tx_payload_v1 = {
            "headline": "Debate on the 40.29 trillion ruble budget",
            "summary": "Discussed 9.52% inflation and the 40.29 trillion ruble budget.",
            "key_moments": [{"index": 0, "what": "Pointed to 9.52% inflation."}],
            "sides": [
                {
                    "index": 0,
                    "side": "Government",
                    "case": "40.29 trillion budget.",
                    "strongest": "Revenue growth.",
                    "weakest": "9.52% inflation.",
                }
            ],
            "unanswered": [{"index": 0, "question": "How to lower inflation?"}],
            "flagged": [{"index": 0, "claim": "21% rate", "why": "Rate was in effect in 2024."}],
            "commitments": [{"index": 0, "commitment": "Maintain MROT."}],
            "quotes": [{"index": 0, "quote_en": "Inflation was 9.52%."}],
            "watch_next": ["Track budget execution."],
        }

        self.mock_mistral.chat.complete_async = AsyncMock(return_value=_mock_mistral_response(tx_payload_v1))

        p1, p2, p3, p4, p5, p6 = self._patch_server(translate="1")
        with (
            p1,
            p2,
            p3,
            p4,
            p5,
            p6,
            patch(
                "despatch.live.reader.write_briefing", new_callable=AsyncMock, return_value=native_briefing_v1
            ) as mock_write,
        ):
            transport = httpx.ASGITransport(app=server.api)
            async with httpx.AsyncClient(transport=transport, base_url="http://live.test") as client:
                existing_only = {"session": self.ru_cfg.id, "lang": "en", "existing_only": "true"}
                self.assertEqual((await client.post("/live/briefing", params=existing_only)).status_code, 204)
                mock_write.assert_not_awaited()

                # 1. First POST /live/briefing?lang=en -> generates native rev 1 + translates + caches
                r1 = await client.post("/live/briefing", params={"session": self.ru_cfg.id, "lang": "en"})
                self.assertEqual(r1.status_code, 200, r1.text)
                b1 = r1.json()
                self.assertEqual(b1["revision"], 1)
                self.assertEqual(b1["source_lang"], "ru")
                self.assertEqual(b1["headline"], "Дебаты о бюджете на 40,29 трлн рублей")
                self.assertEqual(b1["quotes"][0]["quote"], "Инфляция составила 9,52%.")  # verbatim preserved!
                self.assertFalse(b1["translation_pending"])
                self.assertEqual(b1["translation"]["fields"]["headline"], "Debate on the 40.29 trillion ruble budget")
                self.assertEqual(b1["translation"]["fields"]["quotes"][0]["quote_en"], "Inflation was 9.52%.")
                self.assertTrue(b1["translation"]["fields"]["quotes"][0]["quote_is_translation"])
                self.assertEqual(mock_write.await_count, 1)
                self.assertEqual(self.mock_mistral.chat.complete_async.await_count, 1)

                # 2. Second POST /live/briefing?lang=en (same turns) -> CACHED! Zero extra model calls!
                r2 = await client.post("/live/briefing", params={"session": self.ru_cfg.id, "lang": "en"})
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.json()["revision"], 1)
                self.assertEqual(mock_write.await_count, 1)
                self.assertEqual(self.mock_mistral.chat.complete_async.await_count, 1)

                # 3. Third turn arrives -> new briefing revision 2 generated and translated independently!
                self.test_hub.publish([
                    {"type": "turn", "session": self.ru_cfg.id, "id": "t_0003", "speaker": "Николай Коломейцев",
                     "party": "КПРФ", "side": "opposition", "t_start": 45.0, "t_end": 60.0, "text": "Новый вопрос."}
                ])
                saved = await client.post("/live/briefing", params=existing_only)
                self.assertEqual(saved.status_code, 200)
                self.assertEqual(saved.json()["revision"], 1)
                self.assertEqual(mock_write.await_count, 1)

                r3 = await client.post("/live/briefing", params={"session": self.ru_cfg.id, "lang": "en"})
                self.assertEqual(r3.status_code, 200)
                b3 = r3.json()
                self.assertEqual(b3["revision"], 2)
                self.assertEqual(b3["translation"]["revision"], 2)
                self.assertEqual(mock_write.await_count, 2)
                self.assertEqual(self.mock_mistral.chat.complete_async.await_count, 2)


# ------------------------------------------------------------------------------------ 6. Transcript turns: stamping,
# on-demand / live side-by-side translation, and export


def _zakharova_session(sid: str = "2026-12-02-zakharova-test") -> SessionConfig:
    return SessionConfig(
        id=sid, title="Брифинг Марии Захаровой", house="МИД России", date="2026-12-02",
        clip_start_utc="2026-12-02T09:00:00Z", video="z.mp4", parliamentlive_event=None, chair="",
        government_parties=("МИД России",), briefing="Брифинг официального представителя МИД.",
        source_language="ru", output_languages=("en", "ru"), country="ru", timezone="Europe/Moscow",
        uk_commons=False, voice_policy="open",
    )


RU_TURN_TEXT = {
    "t_0001": "Инфляция составила 9,52% в прошлом году.",
    "t_0002": "Бюджет составит 40,29 трлн рублей.",
    "t_0003": "Мы не будем повышать НДФЛ.",
    "t_0004": "Выделено 145,5 млрд рублей на дороги.",
    "t_0005": "Спасибо, следующий вопрос.",
    "t_0006": "МРОТ вырастет до 27 093 рублей.",
}
EN_TURN_TEXT = {
    "t_0001": "Inflation was 9.52% last year.",
    "t_0002": "The budget will be 40.29 trillion rubles.",
    "t_0003": "We will not raise personal income tax.",
    "t_0004": "145.5 billion rubles have been allocated to roads.",
    "t_0005": "Thank you, next question.",
    "t_0006": "The minimum wage will rise to 27,093 rubles.",
}
EN_BY_RU = {RU_TURN_TEXT[k]: v for k, v in EN_TURN_TEXT.items()}


def _ru_turn(session: str, tid: str, t: float, **extra) -> dict:
    return {"type": "turn", "session": session, "id": tid, "speaker": "Мария Захарова", "party": "МИД России",
            "speaker_key": "мариязахарова", "side": "government", "t_start": t, "t_end": t + 8,
            "text": RU_TURN_TEXT[tid], **extra}


def _payload_of(call) -> dict:
    user = call.kwargs["messages"][1]["content"]
    return json.loads(user.split("\n\n", 1)[0])


class TranscriptTurnStampingTests(unittest.TestCase):
    def test_revision_tracker_stamps_turns_and_legacy_turns_match_without_mutation(self):
        tracker = RevisionTracker()
        turn = tracker.stamp(_ru_turn("s", "t_0001", 0.0), "ru")
        self.assertEqual((turn["revision"], turn["source_lang"]), (1, "ru"))
        self.assertEqual(turn["source_hash"], compute_source_hash(turn))
        again = tracker.stamp(_ru_turn("s", "t_0001", 0.0), "ru")
        self.assertEqual(again["revision"], 2)
        self.assertEqual(again["source_hash"], turn["source_hash"])
        self.assertIn("turn", TRANSLATABLE_TYPES)
        self.assertNotIn("turn", CONTENT_TYPES)

        legacy = _ru_turn("s", "t_0002", 10.0)
        before = dict(legacy)
        rev, shash, src = turn_stamp(legacy, "ru")
        self.assertEqual((rev, src), (1, "ru"))
        self.assertEqual(shash, compute_source_hash(legacy))
        self.assertEqual(legacy, before, "turn_stamp never mutates the turn")
        self.assertEqual(turn_stamp(turn, "en"), (1, turn["source_hash"], "ru"), "stamped values win")

        # seeding from a log with legacy turns bumps the next stamp above them
        seeded = RevisionTracker()
        seeded.seed_from_events([legacy])
        self.assertEqual(seeded.stamp(dict(legacy), "ru")["revision"], 2)

    def test_fold_matches_stamped_and_legacy_turn_translations_exactly(self):
        stamped = RevisionTracker().stamp(_ru_turn("s", "t_0001", 0.0), "ru")
        legacy = _ru_turn("s", "t_0002", 10.0)
        legacy_snapshot = json.dumps(legacy, sort_keys=True)
        tx = lambda tid, rev, shash, lang="en": {  # noqa: E731
            "type": "translation", "session": "s", "target_type": "turn", "id": tid, "revision": rev,
            "source_hash": shash, "lang": lang, "fields": {"text": EN_TURN_TEXT[tid]},
        }
        good_1 = tx("t_0001", 1, stamped["source_hash"])
        good_2 = tx("t_0002", 1, compute_source_hash(legacy))
        stale = tx("t_0002", 1, "0000000000000000", "es")
        st = server.fold([stamped, legacy, good_1, good_2, stale])
        self.assertIs(st["translations"]["turn"]["t_0001"]["en"], good_1)
        self.assertIs(st["translations"]["turn"]["t_0002"]["en"], good_2)
        self.assertNotIn("es", st["translations"]["turn"]["t_0002"])
        self.assertEqual(json.dumps(st["turns"]["t_0002"], sort_keys=True), legacy_snapshot)
        self.assertNotIn("revision", st["turns"]["t_0002"])

        # an older revision of a turn never replaces a newer one (fold and hub)
        newer = {**stamped, "revision": 3, "text": "Новый текст."}
        older = {**stamped, "revision": 2}
        self.assertEqual(server.fold([newer, older])["turns"]["t_0001"]["revision"], 3)
        hub = Hub()
        hub.publish([newer, older, good_1])
        self.assertEqual(hub.state("s")["turns"][0]["revision"], 3)
        stored = hub.state("s")["translations"]["turn"]["t_0001"]["en"]
        self.assertEqual(stored["fields"]["text"], EN_TURN_TEXT["t_0001"])
        hub.publish([{"type": "session.reset", "session": "s"}])
        self.assertEqual(hub.state("s")["translations"], {})


class TranscriptTranslatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = _zakharova_session()
        self.published: list[dict] = []
        self.mistral = MagicMock()
        self.svc = TranslatorService(mistral=self.mistral, sessions_fn=lambda: {self.cfg.id: self.cfg},
                                     publish_fn=self.published.append)
        self.tracker = RevisionTracker()

    def _turn(self, tid: str, t: float = 0.0) -> dict:
        return self.tracker.stamp(_ru_turn(self.cfg.id, tid, t), "ru")

    async def test_turns_translate_live_only_for_side_by_side_viewers(self):
        self.mistral.chat.complete_async = AsyncMock(
            return_value=_mock_mistral_response({"text": EN_TURN_TEXT["t_0001"]}))
        # A card viewer in English: cards prewarm, turns never do.
        self.svc.viewer_joined(self.cfg.id, "en", trigger_backfill=False)
        self.assertEqual(self.svc.handle_event(self._turn("t_0001")), [])
        self.mistral.chat.complete_async.assert_not_awaited()

        self.assertEqual(self.svc.turn_viewer_joined(self.cfg.id, "es"), 1)
        self.assertEqual(self.svc.active_turn_target_langs(self.cfg.id, "ru"), ["es"])
        self.assertEqual(self.svc.active_target_langs(self.cfg.id, "ru"), ["en"], "card viewers unaffected")
        self.assertFalse(self.svc.is_prewarmed(self.cfg.id, "es"))
        turn = self._turn("t_0001")
        tasks = self.svc.handle_event(turn)
        self.assertEqual(len(tasks), 1)
        tx = await tasks[0]
        call = self.mistral.chat.complete_async.await_args
        self.assertEqual(call.kwargs["model"], DEFAULT_TRANSLATE_MODEL)
        self.assertIn("verbatim transcript", call.kwargs["messages"][0]["content"])
        self.assertEqual(_payload_of(call), {"type": "turn", "text": RU_TURN_TEXT["t_0001"]})
        self.assertEqual(self.published, [tx])
        self.assertEqual((tx["target_type"], tx["id"], tx["lang"], tx["revision"], tx["source_hash"]),
                         ("turn", "t_0001", "es", turn["revision"], turn["source_hash"]))
        self.assertEqual(tx["fields"], {"text": EN_TURN_TEXT["t_0001"]})
        self.assertEqual(self.svc.handle_event(turn), [], "deduped once done")

        self.assertEqual(self.svc.turn_viewer_left(self.cfg.id, "es"), 0)
        self.assertEqual(self.svc.handle_event(self._turn("t_0002")), [])
        self.assertEqual(self.mistral.chat.complete_async.await_count, 1)

    async def test_translate_turns_batches_reuses_cache_and_retries_only_bad_turns(self):
        turns = [self._turn(tid, 10.0 * i) for i, tid in enumerate(RU_TURN_TEXT)]
        t1 = turns[0]
        cached_ok = {"type": "translation", "session": self.cfg.id, "target_type": "turn", "id": "t_0001",
                     "revision": t1["revision"], "source_hash": t1["source_hash"], "lang": "en",
                     "fields": {"text": EN_TURN_TEXT["t_0001"]}}
        stale = {**cached_ok, "id": "t_0002", "revision": turns[1]["revision"], "source_hash": "deadbeefdeadbeef",
                 "fields": {"text": "old"}}

        async def fake(**kwargs):
            payload = json.loads(kwargs["messages"][1]["content"].split("\n\n", 1)[0])
            if payload["type"] == "transcript_turns":
                items = []
                for item in payload["turns"]:
                    if item["id"] == "t_0005":
                        continue                       # dropped from the batch output
                    text = EN_BY_RU[item["text"]]
                    if item["id"] == "t_0004":
                        text = "1,455 billion rubles have been allocated to roads."   # 10x error
                    items.append({"id": item["id"], "text": text})
                return _mock_mistral_response({"turns": items})
            text = EN_BY_RU[payload["text"]]
            if "145,5" in payload["text"] and kwargs["model"] == DEFAULT_TRANSLATE_MODEL:
                text = "1,455 billion rubles have been allocated to roads."
            return _mock_mistral_response({"text": text})

        self.mistral.chat.complete_async = AsyncMock(side_effect=fake)
        result = await self.svc.translate_turns(self.cfg.id, turns, "en", chunk_size=3,
                                                existing_translations={"t_0001": cached_ok, "t_0002": stale})
        calls = self.mistral.chat.complete_async.await_args_list
        batches = [c for c in calls if _payload_of(c)["type"] == "transcript_turns"]
        singles = [c for c in calls if _payload_of(c)["type"] == "turn"]
        self.assertEqual([[t["id"] for t in _payload_of(c)["turns"]] for c in batches],
                         [["t_0002", "t_0003", "t_0004"], ["t_0005", "t_0006"]])
        for c in batches:
            self.assertEqual((c.kwargs["model"], c.kwargs["temperature"], c.kwargs["max_tokens"]),
                             (DEFAULT_TRANSLATE_MODEL, 0.0, 4096))
        # t_0004 failed the numeric check twice (batch + Small) and was fixed by Medium; t_0005 retried once.
        self.assertEqual(sorted((_payload_of(c)["text"], c.kwargs["model"]) for c in singles), sorted([
            (RU_TURN_TEXT["t_0004"], DEFAULT_TRANSLATE_MODEL),
            (RU_TURN_TEXT["t_0004"], DEFAULT_FALLBACK_MODEL),
            (RU_TURN_TEXT["t_0005"], DEFAULT_TRANSLATE_MODEL),
        ]))
        hints = "".join(c.kwargs["messages"][1]["content"] for c in singles[:2])
        self.assertIn("145,5", hints)
        self.assertEqual((result["translated"], result["cached"], result["failed"]), (5, 1, []))
        self.assertIs(result["translations"]["t_0001"], cached_ok)
        self.assertEqual(result["translations"]["t_0004"]["model"], DEFAULT_FALLBACK_MODEL)
        self.assertEqual(result["translations"]["t_0002"]["fields"]["text"], EN_TURN_TEXT["t_0002"])
        for tid, tx in result["translations"].items():
            self.assertTrue(translation_matches(next(t for t in turns if t["id"] == tid), tx, "en"), tid)
        self.assertEqual(sorted(tx["id"] for tx in self.published), ["t_0002", "t_0003", "t_0004", "t_0005", "t_0006"])

        # Everything is cached now: a second pass costs nothing.
        cache = {tx["id"]: tx for tx in self.published} | {"t_0001": cached_ok}
        again = await TranslatorService(mistral=self.mistral, sessions_fn=lambda: {self.cfg.id: self.cfg},
                                        publish_fn=self.published.append).translate_turns(
            self.cfg.id, turns, "en", existing_translations=cache)
        self.assertEqual((again["translated"], again["cached"]), (0, 6))
        self.assertEqual(len(calls), 5)

        # A new revision of one turn re-translates only that turn.
        revised = self.tracker.stamp(dict(turns[2]), "ru")
        third = await TranslatorService(mistral=self.mistral, sessions_fn=lambda: {self.cfg.id: self.cfg},
                                        publish_fn=self.published.append).translate_turns(
            self.cfg.id, [*turns[:2], revised, *turns[3:]], "en", existing_translations=cache)
        self.assertEqual((third["translated"], third["cached"]), (1, 5))
        self.assertEqual(_payload_of(self.mistral.chat.complete_async.await_args)["turns"], [
            {"id": "t_0003", "text": RU_TURN_TEXT["t_0003"]}])

    async def test_translate_turns_bounds_chunk_size_and_falls_back_when_a_batch_call_fails(self):
        long = {**self._turn("t_0002", 10.0), "text": RU_TURN_TEXT["t_0002"] + " " + "Да. " * 40}
        turns = [self._turn("t_0001"), long, self._turn("t_0003", 20.0)]

        async def fake(**kwargs):
            payload = _payload_of(SimpleNamespace(kwargs=kwargs))
            if payload["type"] == "transcript_turns":
                if any(t["id"] == "t_0003" for t in payload["turns"]):
                    raise RuntimeError("upstream 500")
                return _mock_mistral_response({"turns": [
                    {"id": t["id"], "text": EN_BY_RU.get(t["text"], "The budget will be 40.29 trillion rubles. Yes.")}
                    for t in payload["turns"]]})
            return _mock_mistral_response({"text": EN_BY_RU[payload["text"]]})

        self.mistral.chat.complete_async = AsyncMock(side_effect=fake)
        result = await self.svc.translate_turns(self.cfg.id, turns, "en", max_chunk_chars=120)
        batches = [_payload_of(c) for c in self.mistral.chat.complete_async.await_args_list]
        self.assertEqual([[t["id"] for t in b["turns"]] for b in batches if b["type"] == "transcript_turns"],
                         [["t_0001"], ["t_0002"], ["t_0003"]])
        self.assertEqual([b["text"] for b in batches if b["type"] == "turn"], [RU_TURN_TEXT["t_0003"]])
        self.assertEqual((result["translated"], result["failed"]), (3, []))
        # source == target or empty turns are skipped
        empty = await self.svc.translate_turns(self.cfg.id, [{**turns[0], "text": " "}], "ru")
        self.assertEqual(empty, {"translations": {}, "translated": 0, "cached": 0, "failed": []})


class TranscriptApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = _zakharova_session()
        self.test_hub = Hub()
        self.test_revisions = RevisionTracker()
        self.mistral = MagicMock()
        self.mistral.chat.complete_async = AsyncMock(side_effect=self._fake)
        self.sessions = {self.cfg.id: self.cfg, CAMERON.id: CAMERON}
        self.test_translator = TranslatorService(mistral=self.mistral, sessions_fn=lambda: self.sessions,
                                                 publish_fn=lambda ev: self.test_hub.publish([ev]))

    @staticmethod
    async def _fake(**kwargs):
        payload = _payload_of(SimpleNamespace(kwargs=kwargs))
        if payload["type"] == "transcript_turns":
            return _mock_mistral_response({"turns": [{"id": t["id"], "text": EN_BY_RU[t["text"]]}
                                                     for t in payload["turns"]]})
        return _mock_mistral_response({"text": EN_BY_RU[payload["text"]]})

    def _patch(self, translate: str):
        return (
            patch.object(server, "hub", self.test_hub),
            patch.object(server, "revisions", self.test_revisions),
            patch.object(server, "translator", self.test_translator),
            patch.object(server, "runtimes", {}),
            patch("despatch.live.server.all_sessions", return_value=self.sessions),
            patch.dict(os.environ, {"DESPATCH_FACTCHECK": "0", "DESPATCH_TRANSLATE": translate}),
        )

    def _seed(self, tids=("t_0001", "t_0002", "t_0003")) -> list[dict]:
        turns = [self.test_revisions.stamp(_ru_turn(self.cfg.id, tid, 10.0 * i), "ru") for i, tid in enumerate(tids)]
        intro = {**self.test_revisions.stamp(_ru_turn(self.cfg.id, "t_0005", 75.0), "ru"),
                 "speaker": "Unidentified speaker", "speaker_key": "cluster:speaker_1", "side": "unknown",
                 "party": None}
        self.test_hub.publish([*turns, intro, {"type": "speaker", "session": self.cfg.id, "id": "cluster:speaker_1",
                                               "name": "Иван Петров", "kind": "member", "source": "self_intro",
                                               "party": "РИА Новости"}])
        return [*turns, intro]

    async def _client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.api), base_url="http://live.test")

    async def test_translations_and_translate_endpoints(self):
        turns = self._seed()
        p = self._patch("0")
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            async with await self._client() as client:
                self.assertEqual((await client.get("/live/transcript/translations",
                                                   params={"session": "nope", "lang": "en"})).status_code, 404)
                self.assertEqual((await client.get("/live/transcript/translations",
                                                   params={"session": self.cfg.id, "lang": "fr"})).status_code, 400)
                self.assertEqual((await client.post("/live/transcript/translate",
                                                    params={"session": "nope", "lang": "en"})).status_code, 404)
                self.assertEqual((await client.post("/live/transcript/translate",
                                                    params={"session": self.cfg.id, "lang": "xx"})).status_code, 400)
                listed = (await client.get("/live/transcript/translations",
                                           params={"session": self.cfg.id, "lang": "en"})).json()
                self.assertEqual(listed, {"session": self.cfg.id, "source_lang": "ru", "lang": "en",
                                          "translations": {}, "missing": [t["id"] for t in turns]})
                same = await client.post("/live/transcript/translate", params={"session": self.cfg.id, "lang": "ru"})
                self.assertEqual(same.json(), {"session": self.cfg.id, "source_lang": "ru", "lang": "ru",
                                               "translations": {}, "translated": 0, "cached": 0, "failed": []})
                disabled = await client.post("/live/transcript/translate",
                                             params={"session": self.cfg.id, "lang": "en"})
                self.assertEqual(disabled.status_code, 503)
                self.assertEqual(disabled.json(), {"error": "Translation service is not available."})
        self.mistral.chat.complete_async.assert_not_awaited()

        p = self._patch("1")
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            async with await self._client() as client:
                first = await client.post("/live/transcript/translate", params={"session": self.cfg.id, "lang": "en"},
                                          json={"turn_ids": ["t_0001", "t_0002"]})
                self.assertEqual(first.status_code, 200, first.text)
                body = first.json()
                self.assertEqual((body["translated"], body["cached"], body["failed"]), (2, 0, []))
                self.assertEqual(sorted(body["translations"]), ["t_0001", "t_0002"])
                self.assertEqual(self.mistral.chat.complete_async.await_count, 1)

        # translation off again: the turns that are cached still come back, at no cost
        p = self._patch("0")
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            async with await self._client() as client:
                cached = await client.post("/live/transcript/translate", params={"session": self.cfg.id, "lang": "en"},
                                           json={"turn_ids": ["t_0001", "t_0002"]})
                self.assertEqual(cached.status_code, 200)
                self.assertEqual((cached.json()["translated"], cached.json()["cached"]), (0, 2))
                listed = (await client.get("/live/transcript/translations",
                                           params={"session": self.cfg.id, "lang": "en"})).json()
                self.assertEqual(sorted(listed["translations"]), ["t_0001", "t_0002"])
                self.assertEqual(listed["missing"], ["t_0003", "t_0005"])
                self.assertEqual(listed["translations"]["t_0001"]["fields"]["text"], EN_TURN_TEXT["t_0001"])
        self.assertEqual(self.mistral.chat.complete_async.await_count, 1)

    async def test_stream_turn_lang_forwards_turn_translations_in_that_language(self):
        p = self._patch("0")
        with p[0], p[1], p[2], p[3], p[4], p[5], patch.dict(os.environ, {"MISTRAL_API_KEY": ""}):
            self.test_translator._mistral = None
            resp = await server.stream(session=self.cfg.id, lang="en", turn_lang="es")
            self.assertEqual(self.test_translator.active_turn_target_langs(self.cfg.id, "ru"), ["es"])
            self.assertEqual(self.test_translator.active_target_langs(self.cfg.id, "ru"), ["en"])
            it = resp.body_iterator
            received: list[dict] = []
            try:
                self.assertIn(": connected", await asyncio.wait_for(anext(it), timeout=2.0))
                turn = self.test_revisions.stamp(_ru_turn(self.cfg.id, "t_0001", 0.0), "ru")
                base = {"type": "translation", "session": self.cfg.id, "id": "t_0001", "revision": turn["revision"],
                        "source_hash": turn["source_hash"], "model": DEFAULT_TRANSLATE_MODEL}
                self.test_hub.publish([turn])
                chunk = await asyncio.wait_for(anext(it), timeout=2.0)
                received += [json.loads(line[5:]) for line in chunk.splitlines() if line.startswith("data:")]
                self.test_hub.publish([
                    {**base, "target_type": "turn", "lang": "en", "fields": {"text": "Inflation..."}},
                    {**base, "target_type": "claim", "lang": "es", "fields": {"argument": "x"}},
                    {**base, "target_type": "turn", "lang": "es", "fields": {"text": "La inflación fue del 9,52%."}},
                ])
                while len(received) < 2:
                    chunk = await asyncio.wait_for(anext(it), timeout=2.0)
                    received += [json.loads(line[5:]) for line in chunk.splitlines() if line.startswith("data:")]
            finally:
                await it.aclose()
            self.assertEqual(self.test_translator.active_turn_target_langs(self.cfg.id, "ru"), [])
            self.assertEqual(received[0]["type"], "turn")
            self.assertTrue(received[0]["translation_pending"])
            self.assertEqual(received[0]["text"], RU_TURN_TEXT["t_0001"])
            self.assertEqual((received[1]["target_type"], received[1]["lang"]), ("turn", "es"))
            self.assertEqual(len(received), 2)

            # Without turn_lang the stream is unchanged: no pending marker, no turn viewer.
            resp = await server.stream(session=self.cfg.id, lang="en")
            self.assertEqual(self.test_translator.active_turn_target_langs(self.cfg.id, "ru"), [])
            it = resp.body_iterator
            try:
                await asyncio.wait_for(anext(it), timeout=2.0)
                self.test_hub.publish([self.test_revisions.stamp(_ru_turn(self.cfg.id, "t_0002", 10.0), "ru")])
                chunk = await asyncio.wait_for(anext(it), timeout=2.0)
            finally:
                await it.aclose()
            plain = [json.loads(line[5:]) for line in chunk.splitlines() if line.startswith("data:")][0]
            self.assertNotIn("translation_pending", plain)

    def test_runtime_stamps_turns_and_schedules_live_translation_for_turn_viewers(self):
        p = self._patch("1")
        with p[0], p[1], p[2], p[3], p[4], p[5], \
                patch.object(server.Runtime, "spawn", lambda self, coro: coro.close()), \
                patch.object(self.test_translator, "schedule") as schedule:
            rt = server.Runtime(self.cfg, AsyncMock())
            rt.analyzer.observe = MagicMock()
            event = {k: v for k, v in _ru_turn(self.cfg.id, "t_0001", 0.0).items() if k != "session"}
            asyncio.run(rt.on_close(dict(event), SimpleNamespace(who=None)))
            schedule.assert_not_called()
            published = self.test_hub.events[-1]
            self.assertEqual((published["revision"], published["source_lang"]), (1, "ru"))
            self.assertEqual(published["source_hash"], compute_source_hash(published))

            self.test_translator.turn_viewer_joined(self.cfg.id, "es")
            asyncio.run(rt.on_close({**event, "id": "t_0002"}, SimpleNamespace(who=None)))
            schedule.assert_called_once()
            self.assertEqual(schedule.call_args.args[0]["id"], "t_0002")
            self.assertEqual(schedule.call_args.args[1], "es")

    async def test_export_endpoint_original_translated_and_bilingual(self):
        self._seed()
        p = self._patch("0")
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            async with await self._client() as client:
                get = lambda **q: client.get("/live/transcript/export", params={"session": self.cfg.id, **q})  # noqa: E731
                unknown = await client.get("/live/transcript/export", params={"session": "x"})
                self.assertEqual(unknown.status_code, 404)
                self.assertEqual((await get(format="pdf")).status_code, 400)
                self.assertEqual((await get(mode="summary")).status_code, 400)
                self.assertEqual((await get(mode="translated", lang="fr")).status_code, 400)

                txt = await get(format="txt", mode="original")
                self.assertEqual(txt.status_code, 200)
                self.assertEqual(txt.headers["content-type"], "text/plain; charset=utf-8")
                self.assertEqual(txt.headers["content-disposition"],
                                 f'attachment; filename="{self.cfg.id}-transcript-ru.txt"')
                self.assertIn("[00:00:10] Мария Захарова (МИД России)\n" + RU_TURN_TEXT["t_0002"], txt.text)
                self.assertIn("[00:01:15] Иван Петров (РИА Новости)", txt.text)
                self.assertNotIn("Unidentified", txt.text)

                srt = await get(format="srt", mode="original")
                self.assertEqual(srt.headers["content-type"], "application/x-subtitles+srt; charset=utf-8")
                self.assertTrue(srt.text.startswith("1\n00:00:00,000 --> 00:00:08,000\nМария Захарова (МИД России): "))
                # uncached translations cannot be produced while translation is off
                self.assertEqual((await get(format="md", mode="bilingual", lang="en")).status_code, 503)
        self.mistral.chat.complete_async.assert_not_awaited()

        p = self._patch("1")
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            async with await self._client() as client:
                md = await client.get("/live/transcript/export", params={
                    "session": self.cfg.id, "format": "md", "mode": "bilingual", "lang": "en"})
                self.assertEqual(md.status_code, 200, md.text)
                self.assertEqual(md.headers["content-type"], "text/markdown; charset=utf-8")
                self.assertIn(f'filename="{self.cfg.id}-transcript-ru-en-bilingual.md"',
                              md.headers["content-disposition"])
                self.assertIn(RU_TURN_TEXT["t_0001"] + "\n\n> **[EN]** " + EN_TURN_TEXT["t_0001"], md.text)
                self.assertEqual(self.mistral.chat.complete_async.await_count, 1)

        p = self._patch("0")
        with p[0], p[1], p[2], p[3], p[4], p[5]:
            async with await self._client() as client:
                srt = await client.get("/live/transcript/export", params={
                    "session": self.cfg.id, "format": "srt", "mode": "translated", "lang": "en"})
                self.assertEqual(srt.status_code, 200, "fully cached exports work with translation off")
                self.assertIn(f'filename="{self.cfg.id}-transcript-en.srt"', srt.headers["content-disposition"])
                self.assertIn("Мария Захарова (МИД России): " + EN_TURN_TEXT["t_0001"], srt.text)
        self.assertEqual(self.mistral.chat.complete_async.await_count, 1)


class TranscriptExportFormatTests(unittest.TestCase):
    def test_srt_cues_are_valid_monotonic_and_bilingual_aligned(self):
        cfg = _zakharova_session()
        turns = [
            {"id": "t_0002", "t_start": 9.0, "t_end": 9.0, "speaker": "Мария Захарова", "party": "МИД России",
             "speaker_key": "мариязахарова", "text": RU_TURN_TEXT["t_0002"]},
            {"id": "t_0001", "t_start": -1.0, "t_end": 12.25, "speaker": "Мария Захарова", "party": "МИД России",
             "speaker_key": "мариязахарова", "text": RU_TURN_TEXT["t_0001"] + "\n\nВторой абзац."},
            {"id": "t_0003", "t_start": 20.0, "t_end": 26.5, "speaker": "Unidentified speaker",
             "speaker_key": "cluster:speaker_1", "text": RU_TURN_TEXT["t_0003"]},
            {"id": "t_0004", "t_start": 30.0, "t_end": 31.0, "speaker": "x", "speaker_key": "x", "text": "  "},
        ]
        speakers = {"cluster:speaker_1": {"id": "cluster:speaker_1", "name": "Иван Петров", "party": "РИА Новости",
                                          "source": "self_intro"}}
        translations = {"t_0001": {"lang": "en", "fields": {"text": EN_TURN_TEXT["t_0001"]}},
                        "t_0003": {"lang": "en", "status": "failed"}}
        body, media, name = format_transcript(cfg, turns, speakers, translations, fmt="srt", mode="bilingual",
                                              target_lang="en")
        self.assertEqual((media, name), ("application/x-subtitles+srt; charset=utf-8",
                                         f"{cfg.id}-transcript-ru-en-bilingual.srt"))
        cues = body.strip().split("\n\n")
        self.assertEqual(len(cues), 3)
        spans = []
        for i, cue in enumerate(cues, start=1):
            lines = cue.split("\n")
            self.assertEqual(lines[0], str(i))
            m = re.fullmatch(r"(\d\d):(\d\d):(\d\d),(\d{3}) --> (\d\d):(\d\d):(\d\d),(\d{3})", lines[1])
            self.assertIsNotNone(m, lines[1])
            g = [int(x) for x in m.groups()]
            ms = lambda h, m_, s_, f: ((h * 60 + m_) * 60 + s_) * 1000 + f  # noqa: E731
            spans.append((ms(*g[:4]), ms(*g[4:])))
            self.assertEqual(len(lines), 4, "bilingual: one original and one translated line per cue")
        self.assertEqual(spans, [(0, 12250), (12250, 12750), (20000, 26500)])
        self.assertEqual(cues[0].split("\n")[2], f"Мария Захарова (МИД России): {RU_TURN_TEXT['t_0001']} Второй абзац.")
        self.assertEqual(cues[0].split("\n")[3], f"[EN] {EN_TURN_TEXT['t_0001']}")
        self.assertEqual(cues[2].split("\n")[2], f"Иван Петров (РИА Новости): {RU_TURN_TEXT['t_0003']}")
        self.assertEqual(cues[2].split("\n")[3], "[EN] [translation unavailable; original text]")

        translated, media, name = format_transcript(cfg, turns, speakers, translations, fmt="txt", mode="translated",
                                                    target_lang="en")
        self.assertEqual((media, name), ("text/plain; charset=utf-8", f"{cfg.id}-transcript-en.txt"))
        self.assertIn(f"[00:00:00] Мария Захарова (МИД России)\n{EN_TURN_TEXT['t_0001']}\n", translated)
        self.assertIn(f"{RU_TURN_TEXT['t_0002']} [translation unavailable; original text]", translated)

    def test_commons_times_use_the_session_clock_and_unknown_members(self):
        turns = [{"id": "t_0001", "t_start": 10.0, "t_end": 20.0, "speaker": "David Cameron", "party": "Conservative",
                  "speaker_key": "davidcameron", "text": "Hello."},
                 {"id": "t_0002", "t_start": 25.0, "t_end": 30.0, "speaker": "Unidentified member",
                  "speaker_key": "unknown", "text": "Hear, hear."}]
        body, media, name = format_transcript(CAMERON, turns, {"unknown": {"name": "Ghost"}}, {}, fmt="md",
                                              mode="translated", target_lang="en")
        self.assertEqual((media, name), ("text/markdown; charset=utf-8", f"{CAMERON.id}-transcript-en.md"))
        self.assertIn("**[16:03:50] David Cameron (Conservative)**\n\nHello.", body)
        self.assertIn("**[16:04:05] Unidentified member**", body)
        self.assertNotIn("Ghost", body)


if __name__ == "__main__":
    unittest.main()
