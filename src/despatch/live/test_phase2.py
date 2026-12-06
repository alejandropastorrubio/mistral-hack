"""Phase 2 tests: SessionConfig language settings, routing, mic debates, status codes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from pydantic import ValidationError
from starlette.testclient import TestClient

from despatch.live import server, sessions
from despatch.live.members import Members
from despatch.live.reader import Flagged
from despatch.live.sessions import BREXIT, CAMERON, PMQS, SPAIN_DEBATE, SessionConfig


def _base_kwargs(**overrides) -> dict:
    base = dict(
        id="2026-12-01-test",
        title="Test debate",
        house="Test Chamber",
        date="2026-12-01",
        clip_start_utc="2026-12-01T12:00:00Z",
        video="test.mp4",
        parliamentlive_event=None,
        chair="Chair",
        government_parties=("Gov",),
        briefing="Test briefing.",
    )
    base.update(overrides)
    return base


class SessionConfigTests(unittest.TestCase):
    def test_language_alias_round_trip(self):
        from_source = SessionConfig(**_base_kwargs(source_language="ru"))
        from_audio = SessionConfig(**_base_kwargs(audio_language="ru"))
        default_cfg = SessionConfig(**_base_kwargs())

        self.assertEqual(from_source.source_language, "ru")
        self.assertEqual(from_source.audio_language, "ru")
        self.assertEqual(from_audio.source_language, "ru")
        self.assertEqual(from_audio.audio_language, "ru")
        self.assertEqual(from_source, from_audio)

        self.assertEqual(default_cfg.source_language, "en")
        self.assertEqual(default_cfg.audio_language, "en")

        both_same = SessionConfig(**_base_kwargs(source_language="zh", audio_language="zh"))
        self.assertEqual(both_same.source_language, "zh")
        with self.assertRaises(ValueError):
            SessionConfig(**_base_kwargs(source_language="ru", audio_language="es"))

    def test_output_languages_default_and_deduplicated(self):
        en_cfg = SessionConfig(**_base_kwargs(source_language="en"))
        es_cfg = SessionConfig(**_base_kwargs(source_language="es"))
        ru_cfg = SessionConfig(**_base_kwargs(source_language="ru"))
        custom = SessionConfig(**_base_kwargs(source_language="zh", output_languages=("zh", "en", "zh")))

        self.assertEqual(en_cfg.output_languages, ("en",))
        self.assertEqual(es_cfg.output_languages, ("en", "es"))
        self.assertEqual(ru_cfg.output_languages, ("en", "ru"))
        self.assertEqual(custom.output_languages, ("zh", "en"))

    def test_builtin_sessions_have_expected_locale_defaults(self):
        for uk in (CAMERON, BREXIT, PMQS):
            self.assertEqual(uk.source_language, "en")
            self.assertEqual(uk.audio_language, "en")
            self.assertEqual(uk.output_languages, ("en",))
            self.assertEqual(uk.country, "uk")
            self.assertEqual(uk.timezone, "Europe/London")

        self.assertEqual(SPAIN_DEBATE.source_language, "es")
        self.assertEqual(SPAIN_DEBATE.audio_language, "es")
        self.assertEqual(SPAIN_DEBATE.output_languages, ("en", "es"))
        self.assertEqual(SPAIN_DEBATE.country, "es")
        self.assertEqual(SPAIN_DEBATE.timezone, "Europe/Madrid")
        self.assertEqual(SPAIN_DEBATE.participant("Alberto Núñez Feijóo")["surname"], "Feijóo")
        self.assertEqual(SPAIN_DEBATE.participant("Pedro Sánchez")["display_name"], "Pedro Sánchez")

    def test_participant_display_name_and_surname(self):
        cfg = SessionConfig(
            **_base_kwargs(
                source_language="ru",
                country="ru",
                timezone="Europe/Moscow",
                participants=(
                    {"name": "Иванов Иван Иванович", "display_name": "Иван Иванов", "surname": "Иванов", "side": "for"},
                    {"name": "Alex", "side": "against"},
                ),
            )
        )
        self.assertEqual(cfg.participants[0]["display_name"], "Иван Иванов")
        self.assertEqual(cfg.participants[0]["surname"], "Иванов")
        self.assertEqual(cfg.participants[1]["display_name"], "Alex")
        self.assertIsNone(cfg.participants[1]["surname"])

    def test_public_exposes_new_fields(self):
        pub = SPAIN_DEBATE.public()
        for key in (
            "source_language",
            "audio_language",
            "output_languages",
            "country",
            "timezone",
            "participant_parties",
            "participants",
            "preset",
        ):
            self.assertIn(key, pub)
        self.assertEqual(pub["source_language"], "es")
        self.assertEqual(pub["audio_language"], "es")
        self.assertEqual(pub["output_languages"], ["en", "es"])
        self.assertEqual(pub["country"], "es")
        self.assertEqual(pub["timezone"], "Europe/Madrid")
        self.assertEqual(pub["participant_parties"], {"Pedro Sánchez": "PSOE", "Alberto Núñez Feijóo": "PP"})
        self.assertEqual(pub["participants"][1]["surname"], "Feijóo")

    def test_load_imported_handles_old_new_and_unknown_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch.object(sessions, "IMPORTED", folder):
                # Old JSON: only audio_language, missing new fields, plus unknown extra key.
                old_payload = {
                    "id": "2026-11-20-old",
                    "title": "Old schema sitting",
                    "house": "Chamber",
                    "date": "2026-11-20",
                    "clip_start_utc": "2026-11-20T10:00:00Z",
                    "video": "old.mp4",
                    "parliamentlive_event": None,
                    "chair": "Chair",
                    "government_parties": ["Party A"],
                    "briefing": "Old briefing.",
                    "audio_language": "es",
                    "unknown_future_key": {"nested": True},
                    "participants": [{"name": "Ada", "side": "for"}],
                }
                (folder / "2026-11-20-old.json").write_text(json.dumps(old_payload))

                # New JSON via save() + unknown key injected.
                new_cfg = SessionConfig(
                    **_base_kwargs(
                        id="2026-12-01-new",
                        source_language="zh",
                        country="cn",
                        timezone="Asia/Shanghai",
                        uk_commons=False,
                        participants=({"name": "王明", "display_name": "王明", "surname": "王", "side": "for"},),
                        imported=True,
                    )
                )
                new_cfg.save()
                saved = json.loads((folder / "2026-12-01-new.json").read_text())
                saved["extra_unrecognized"] = 42
                (folder / "2026-12-01-new.json").write_text(json.dumps(saved))

                loaded = sessions.load_imported()
                self.assertEqual(set(loaded), {"2026-11-20-old", "2026-12-01-new"})

                old_cfg = loaded["2026-11-20-old"]
                self.assertEqual(old_cfg.source_language, "es")
                self.assertEqual(old_cfg.audio_language, "es")
                self.assertEqual(old_cfg.output_languages, ("en", "es"))
                self.assertEqual(old_cfg.country, "uk")
                self.assertEqual(old_cfg.timezone, "Europe/London")
                self.assertEqual(old_cfg.stance_labels, ("For", "Against"))
                self.assertEqual(old_cfg.participants[0]["display_name"], "Ada")

                reloaded_new = loaded["2026-12-01-new"]
                self.assertEqual(reloaded_new, new_cfg)
                self.assertEqual(reloaded_new.output_languages, ("en", "zh"))
                self.assertEqual(reloaded_new.timezone, "Asia/Shanghai")


class ServerAndStatusTests(unittest.IsolatedAsyncioTestCase):
    def test_stream_error_tells_a_rejected_key_from_a_dropped_stream(self):
        from websockets.datastructures import Headers
        from websockets.exceptions import InvalidStatus
        from websockets.http11 import Response

        def wrapped(inner):
            try:
                try:
                    raise inner
                except Exception as error:
                    raise RuntimeError(f"Failed to connect: {error}") from error
            except RuntimeError as outer:
                return outer

        self.assertEqual(server.stream_error(wrapped(InvalidStatus(Response(401, "Unauthorized", Headers()))))["code"], "auth")
        self.assertEqual(server.stream_error(RuntimeError("server rejected WebSocket connection: HTTP 403"))["code"], "auth")
        dropped = server.stream_error(ConnectionResetError("peer went away"))
        self.assertEqual(dropped["code"], "stopped")
        self.assertEqual(dropped["type"], "error")
        self.assertIn("ConnectionResetError", dropped["message"])

    def test_flagged_verdict_is_literal_enum(self):
        for valid in ("contradicted", "misleading", "context"):
            item = Flagged(speaker="Speaker", claim="Claim", verdict=valid, why="Reason")
            self.assertEqual(item.verdict, valid)
        for invalid in ("False", "True", "supported", "unverified", "other"):
            with self.assertRaises(ValidationError):
                Flagged(speaker="Speaker", claim="Claim", verdict=invalid, why="Reason")

    def test_create_mic_debate_language_and_country_picker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            imported = root / "_local/sessions"
            with patch.object(sessions, "IMPORTED", imported), \
                 patch.object(server, "ROOT", root), \
                 patch.dict("os.environ", {"DESPATCH_FACTCHECK": "0"}):
                client = TestClient(server.api)
                res = client.post(
                    "/live/mic",
                    json={
                        "question": "Russian fiscal debate",
                        "for_label": "За",
                        "against_label": "Против",
                        "source_language": "ru",
                        "country": "ru",
                        "participants": [
                            {"name": "Иванов Иван", "display_name": "Иван Иванов", "surname": "Иванов", "side": "for"}
                        ],
                    },
                )
                self.assertEqual(res.status_code, 200, res.text)
                body = res.json()
                self.assertEqual(body["source_language"], "ru")
                self.assertEqual(body["country"], "ru")
                self.assertEqual(body["timezone"], "Europe/Moscow")

                loaded = sessions.load_imported()[body["session"]]
                self.assertEqual(loaded.source_language, "ru")
                self.assertEqual(loaded.output_languages, ("en", "ru"))
                self.assertEqual(loaded.country, "ru")
                self.assertEqual(loaded.timezone, "Europe/Moscow")
                self.assertFalse(loaded.uk_commons)
                self.assertIsNone(loaded.preset)
                self.assertNotIn("UK official sources", loaded.briefing)
                self.assertEqual(loaded.participants[0]["surname"], "Иванов")

                bad = client.post(
                    "/live/mic",
                    json={"source_language": "de", "participants": [{"name": "A", "side": "for"}]},
                )
                self.assertEqual(bad.status_code, 400)

    async def test_debate_facts_match_runs_only_for_uk_tax_preset(self):
        tax_claim = MagicMock()
        tax_claim.model_dump.return_value = {
            "type": "claim",
            "id": "c_0001_1",
            "turn_id": "t_0001",
            "topic": "Tax",
            "topic_id": "tax",
            "argument": "The richest 1% pay less than 10% of income tax.",
            "quote": "the top 1% pay under 10%",
            "checkable": True,
            "t_audio": 10.0,
        }
        turn = {"id": "t_0001", "speaker": "Alex", "speaker_key": "alex", "side": "government", "text": "test"}

        cases = [
            (
                "uk-tax preset",
                SessionConfig(**_base_kwargs(mic=True, uk_commons=False, source_language="en", country="uk", preset="uk-tax")),
                True,
            ),
            (
                "custom UK mic without preset",
                SessionConfig(**_base_kwargs(mic=True, uk_commons=False, source_language="en", country="uk", preset=None)),
                False,
            ),
            (
                "Spanish mic debate",
                SessionConfig(**_base_kwargs(mic=True, uk_commons=False, source_language="es", country="es", preset="uk-tax")),
                False,
            ),
            (
                "UK Commons sitting",
                SessionConfig(**_base_kwargs(mic=False, uk_commons=True, source_language="en", country="uk", preset="uk-tax")),
                False,
            ),
        ]

        for label, cfg, expect_prechecked in cases:
            with self.subTest(label=label):
                self.assertEqual(server.uses_uk_tax_preset(cfg), expect_prechecked)
                rt = server.Runtime(cfg, AsyncMock())
                rt.analyzer.analyse = AsyncMock(return_value=[tax_claim])
                rt.reader.points = AsyncMock(return_value={})
                published = []
                rt.publish = published.append
                rt.spawn = MagicMock(side_effect=lambda coro: coro.close())
                await rt.analyse(turn)
                claim_events = [e for e in published if e["type"] == "claim"]
                self.assertEqual(len(claim_events), 1)
                self.assertEqual(bool(claim_events[0].get("prechecked")), expect_prechecked)
                self.assertEqual(claim_events[0]["checkable"], not expect_prechecked)

    async def test_precheck_emits_checking_status_code(self):
        cfg = SessionConfig(**_base_kwargs(mic=True, uk_commons=False, preset="uk-tax"))
        rt = server.Runtime(cfg, AsyncMock())
        published = []
        rt.publish = published.append
        with patch("despatch.live.server.asyncio.sleep", new_callable=AsyncMock):
            await rt.precheck({"id": "c_0001_1", "t_audio": 12.0}, {"status": "supported", "summary": "Verified", "sources": []})
        self.assertEqual(len(published), 2)
        self.assertEqual(published[0]["status"], "checking")
        self.assertEqual(published[0]["summary"], "Checking sources.")
        self.assertFalse(published[0]["final"])
        self.assertEqual(published[1]["status"], "supported")
        self.assertTrue(published[1]["final"])

    async def test_recheck_uses_checking_status_code(self):
        cfg = SessionConfig(**_base_kwargs(id="2026-12-01-recheck"))
        rt = server.Runtime(cfg, AsyncMock())
        fake_hub = MagicMock()
        fake_hub.events = [
            {"type": "claim", "id": "c_1", "session": cfg.id, "checkable": True, "argument": "A"},
            {"type": "check", "id": "k_1", "claim_id": "c_1", "session": cfg.id, "status": "checking", "summary": "Проверка источников."},
            {"type": "claim", "id": "c_2", "session": cfg.id, "checkable": True, "argument": "B"},
            {"type": "check", "id": "k_2", "claim_id": "c_2", "session": cfg.id, "status": "supported", "summary": "Done", "final": True},
        ]
        republished = []
        rt.publish = republished.append
        with patch.object(server, "hub", fake_hub), patch("despatch.live.server.asyncio.sleep", new_callable=AsyncMock):
            await rt.recheck()
        self.assertEqual([e["id"] for e in republished], ["c_1"])

    async def test_division_and_recent_votes_emit_status_codes(self):
        cfg = SessionConfig(**_base_kwargs(id="2019-01-15-div-test"))
        rt = server.Runtime(cfg, AsyncMock())
        rt.feed = MagicMock()
        entry = MagicMock(label="Division result", t=100.0, utc="2019-01-15T19:00:00Z")
        rt.feed.entries = [entry]
        rt.members.divisions_on = AsyncMock(return_value=[{"DivisionId": 77, "Title": "Main motion", "AyeCount": 1, "NoCount": 1, "Number": 1}])
        rt.members.division = AsyncMock(return_value={"Ayes": [{"MemberId": 1}], "Noes": [{"MemberId": 2}]})

        fake_hub = MagicMock()
        fake_hub.events = [
            {"type": "speaker", "session": cfg.id, "id": "mp_aye", "member_id": 1, "kind": "member"},
            {"type": "speaker", "session": cfg.id, "id": "mp_no", "member_id": 2, "kind": "member"},
            {"type": "speaker", "session": cfg.id, "id": "mp_abs", "member_id": 3, "kind": "member"},
        ]
        published = []
        rt.publish = published.append
        with patch.object(server, "hub", fake_hub):
            await rt.division(entry)

        self.assertEqual(len(published), 1)
        self.assertEqual(published[0]["votes"], {"mp_aye": "aye", "mp_no": "no", "mp_abs": "absent"})

        records = [
            {"MemberVotedAye": True, "PublishedDivision": {"Date": "2019-01-10T15:00:00", "Title": "Brexit motion", "AyeCount": 300, "NoCount": 200, "DivisionId": 10}},
            {"MemberVotedAye": False, "PublishedDivision": {"Date": "2019-01-11T15:00:00", "Title": "Brexit amendment", "AyeCount": 200, "NoCount": 300, "DivisionId": 11}},
        ]
        transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=records))
        async with httpx.AsyncClient(transport=transport) as client:
            recent = await Members(client, "2019-01-15").recent_votes(1, ("Brexit",))
        self.assertEqual([r["vote"] for r in recent], ["aye", "no"])


if __name__ == "__main__":
    unittest.main()
