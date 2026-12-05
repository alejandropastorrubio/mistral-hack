"""Phase 3b unit tests: translation layer, revision/hash pinning, numeric verifier, prewarm, and API.

    uv run --no-sync python -m unittest src/despatch/translate/test_phase3b.py
"""

from __future__ import annotations

import asyncio
import json
import os
import random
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
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_TRANSLATE_MODEL,
    RevisionTracker,
    TranslatorService,
    build_glossary,
    compute_source_hash,
    translation_matches,
)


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
            {"name": "Николай Коломейцев", "display_name": "Николай Коломейцев", "surname": "Коломейцев", "party": "КПРФ", "side": "against"},
            {"name": "Андрей Макаров", "display_name": "Андрей Макаров", "surname": "Макаров", "party": "Единая Россия", "side": "for"},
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
        tx = "Announced on September 27, 2024: output reached 12.888 million vehicles, covering 1.33 billion people, 500 thousand yuan subsidy over 6 months."
        self.assertTrue(verify_numbers(src, tx).ok, verify_numbers(src, tx))

        # 10x error on 亿 rejected
        bad = "Announced on September 27, 2024: output reached 12.888 million vehicles, covering 13.3 billion people, 500 thousand yuan subsidy over 6 months."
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


# ------------------------------------------------------------------------------------ 2. Shuffled replay, reset & retraction


class FoldPinningTests(unittest.TestCase):
    def _build_replay_corpus(self) -> list[dict]:
        """Multi-revision claims, 4-stage checks, refreshed topics, points, insights, briefing, retractions."""
        sess = "ru-replay"
        events: list[dict] = []

        # 8 claims across 2 revisions (odd claims omit rev 2 tx; all get a corrupted-hash rev 2 tx!)
        for i in range(1, 9):
            cid = f"c_{i}_1"
            c1 = {"type": "claim", "session": sess, "id": cid, "turn_id": f"t_{i}", "revision": 1,
                  "source_lang": "ru", "argument": f"Заявление {i} версия 1", "topic": "Бюджет", "quote": f"цитата {i} v1"}
            c1["source_hash"] = compute_source_hash(c1)
            c2 = {"type": "claim", "session": sess, "id": cid, "turn_id": f"t_{i}", "revision": 2,
                  "source_lang": "ru", "argument": f"Заявление {i} версия 2", "topic": "Бюджет", "quote": f"цитата {i} v2"}
            c2["source_hash"] = compute_source_hash(c2)
            events.extend([
                c1,
                {"type": "translation", "session": sess, "target_type": "claim", "id": cid, "revision": 1,
                 "source_hash": c1["source_hash"], "lang": "en", "fields": {"argument": f"Claim {i} v1"}, "model": DEFAULT_TRANSLATE_MODEL},
                c2,
                {"type": "translation", "session": sess, "target_type": "claim", "id": cid, "revision": 2,
                 "source_hash": "deadbeef00000000", "lang": "en", "fields": {"argument": f"CORRUPT {i}"}, "model": DEFAULT_TRANSLATE_MODEL},
            ])
            if i % 2 == 0:
                events.append({
                    "type": "translation", "session": sess, "target_type": "claim", "id": cid, "revision": 2,
                    "source_hash": c2["source_hash"], "lang": "en", "fields": {"argument": f"Claim {i} v2"}, "model": DEFAULT_TRANSLATE_MODEL,
                })

        # 4 checks across 4 stages (checking -> reading -> quick -> final)
        for i in range(1, 5):
            cid = f"c_{i}_1"
            for rev, status in enumerate(("checking", "checking", "misleading", "contradicted"), start=1):
                chk = {"type": "check", "session": sess, "id": f"k_{i}_1", "claim_id": cid, "revision": rev,
                       "source_lang": "ru", "status": status, "summary": f"Итог {i}: {status} r{rev}", "conclusion": f"Вывод {rev}"}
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
        c1 = {"type": "claim", "session": sess, "id": "c_1", "revision": 1, "source_lang": "ru", "argument": "До сброса"}
        c1["source_hash"] = compute_source_hash(c1)
        tx1 = {"type": "translation", "session": sess, "target_type": "claim", "id": "c_1", "revision": 1,
               "source_hash": c1["source_hash"], "lang": "en", "fields": {"argument": "Before reset"}, "model": DEFAULT_TRANSLATE_MODEL}

        c_after = {"type": "claim", "session": sess, "id": "c_1", "revision": 1, "source_lang": "ru", "argument": "После сброса"}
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


# ------------------------------------------------------------------------------------ 3. Fact-check fingerprint & never republish claim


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
        claim = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_0001_1", "turn_id": "t_0001",
            "argument": "Заявил, что МРОТ вырос до 22 440 рублей.",
            "topic": "Социальная политика",
            "quote": "МРОТ вырос до 22 440 рублей",
            "checkable": True,
            "context": [{"term": "МРОТ", "kind": "acronym", "explanation": "Минимальный размер оплаты труда.", "confidence": "high"}],
        }, "ru")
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


# ------------------------------------------------------------------------------------ 4. Translator service: retry, fallback, backfill, glossary, prewarm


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

    async def test_numeric_mismatch_both_models_emits_no_event_and_marks_failed(self):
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

        self.assertIsNone(tx)
        self.assertEqual(published, [])
        self.assertEqual(mistral.chat.complete_async.await_count, 2)
        self.assertEqual(len(svc.failed), 1)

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
        claim = tracker.stamp({
            "type": "claim", "session": ru_cfg.id, "id": "c_1", "turn_id": "t_1",
            "argument": "Заявил, что инфляция достигла 9,52%.", "topic": "Бюджет", "quote": "", "context": [],
        }, "ru")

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
            self.assertIn("МРОТ", sys_msg)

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

    def _patch_server(self):
        sessions_map = {self.ru_cfg.id: self.ru_cfg, CAMERON.id: CAMERON, SPAIN_DEBATE.id: SPAIN_DEBATE}
        return (
            patch.object(server, "hub", self.test_hub),
            patch.object(server, "revisions", self.test_revisions),
            patch.object(server, "translator", self.test_translator),
            patch.object(server, "runtimes", {}),
            patch("despatch.live.server.all_sessions", return_value=sessions_map),
            patch.dict(os.environ, {"DESPATCH_FACTCHECK": "0", "DESPATCH_TRANSLATE": "0"}),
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
            body = res.json()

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
                "coverage": [[8.0, 27.0]],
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

        self.test_hub.publish([
            c1, c2, pts, ins,
            {"type": "translation", "session": self.ru_cfg.id, "target_type": "claim", "id": "c_1",
             "revision": c1["revision"], "source_hash": c1["source_hash"], "lang": "en",
             "fields": {"argument": "Stated the rate is 21%.", "topic": "Economy", "quote_en": "rate is 21%", "quote_en_is_translation": True},
             "model": DEFAULT_TRANSLATE_MODEL},
            {"type": "translation", "session": self.ru_cfg.id, "target_type": "points", "id": "t_1",
             "revision": pts["revision"], "source_hash": pts["source_hash"], "lang": "en",
             "fields": {"points": {"c_1": {"point": "Rate is 21%."}}},
             "model": DEFAULT_TRANSLATE_MODEL},
        ])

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
            rt.publish({"type": "topic", "id": "budget", "label": "Бюджет", "title": "Бюджет", "what_it_is": "Описание"})
            rt.publish({"type": "points", "id": "t_1", "turn_id": "t_1", "points": {"c_1": {"point": "Пункт", "kind": "fact"}}})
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

    async def test_post_briefing_native_generation_and_cached_per_lang_and_revision(self):
        # Seed 2 Russian turns in the hub
        self.test_hub.publish([
            {"type": "turn", "session": self.ru_cfg.id, "id": "t_0001", "speaker": "Николай Коломейцев",
             "party": "КПРФ", "side": "opposition", "t_start": 10.0, "t_end": 20.0, "text": "Инфляция составила 9,52%."},
            {"type": "turn", "session": self.ru_cfg.id, "id": "t_0002", "speaker": "Андрей Макаров",
             "party": "Единая Россия", "side": "government", "t_start": 25.0, "t_end": 40.0, "text": "Бюджет 40,29 трлн рублей."},
        ])

        native_briefing_v1 = Briefing(
            headline="Дебаты о бюджете на 40,29 трлн рублей",
            summary="Обсудили инфляцию 9,52% и бюджет 40,29 трлн рублей.",
            key_moments=[Moment(time="12:00", speaker="Николай Коломейцев", what="Указал на инфляцию 9,52%.")],
            sides=[SideCase(side="Правительство", case="Бюджет 40,29 трлн.", strongest="Рост доходов.", weakest="Инфляция 9,52%.")],
            unanswered=[Unanswered(asked_by="Николай Коломейцев", asked_to="Андрей Макаров", question="Как снизить инфляцию?")],
            flagged=[Flagged(speaker="Николай Коломейцев", claim="Ставка 21%", verdict="context", why="Ставка действовала в 2024 году.")],
            commitments=[Commitment(speaker="Андрей Макаров", commitment="Сохранить МРОТ.")],
            quotes=[Quote(speaker="Николай Коломейцев", quote="Инфляция составила 9,52%.")],
            watch_next=["Проверить исполнение бюджета."],
        )

        tx_payload_v1 = {
            "headline": "Debate on the 40.29 trillion ruble budget",
            "summary": "Discussed 9.52% inflation and the 40.29 trillion ruble budget.",
            "key_moments": [{"index": 0, "what": "Pointed to 9.52% inflation."}],
            "sides": [{"index": 0, "side": "Government", "case": "40.29 trillion budget.", "strongest": "Revenue growth.", "weakest": "9.52% inflation."}],
            "unanswered": [{"index": 0, "question": "How to lower inflation?"}],
            "flagged": [{"index": 0, "claim": "21% rate", "why": "Rate was in effect in 2024."}],
            "commitments": [{"index": 0, "commitment": "Maintain MROT."}],
            "quotes": [{"index": 0, "quote_en": "Inflation was 9.52%."}],
            "watch_next": ["Track budget execution."],
        }

        self.mock_mistral.chat.complete_async = AsyncMock(return_value=_mock_mistral_response(tx_payload_v1))

        p1, p2, p3, p4, p5, p6 = self._patch_server()
        with p1, p2, p3, p4, p5, p6, \
             patch("despatch.live.reader.write_briefing", new_callable=AsyncMock, return_value=native_briefing_v1) as mock_write:
            transport = httpx.ASGITransport(app=server.api)
            async with httpx.AsyncClient(transport=transport, base_url="http://live.test") as client:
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
                r3 = await client.post("/live/briefing", params={"session": self.ru_cfg.id, "lang": "en"})
                self.assertEqual(r3.status_code, 200)
                b3 = r3.json()
                self.assertEqual(b3["revision"], 2)
                self.assertEqual(b3["translation"]["revision"], 2)
                self.assertEqual(mock_write.await_count, 2)
                self.assertEqual(self.mock_mistral.chat.complete_async.await_count, 2)


if __name__ == "__main__":
    unittest.main()
