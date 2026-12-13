"""Phase 2 tests: SessionConfig language settings, routing, mic debates, status codes."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from pydantic import ValidationError
from starlette.testclient import TestClient

from despatch.live import camera, catalog, server, sessions
from despatch.live.members import Members
from despatch.hub.store import Hub
from despatch.live.feeds import FloorEntry, FloorFeed
from despatch.live.jobs import JobManager
from despatch.live.reader import INTRO_ASK, INTRO_SKIP, Flagged, Reader, TurnReading, verify_self_introduction
from despatch.live.sessions import BREXIT, CAMERON, PMQS, SPAIN_DEBATE, SessionConfig
from despatch.live.storage import ArchiveIndex, MediaStore
from despatch.live.turns import Identity, Segment, TurnBuilder, is_unknown_speaker_key



# Offline suite: the pre-sitting Bills API warm-up (on by default in production) is deliberately off here, so no
# runtime this module starts can reach the network. The Bill tests switch it on explicitly, against fixtures.
_BILL_PRELOAD_OFF = patch("despatch.factcheck.statute.preload.ENABLED", False)


def setUpModule():
    _BILL_PRELOAD_OFF.start()


def tearDownModule():
    _BILL_PRELOAD_OFF.stop()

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


ZAKHAROVA = "Мария Захарова"
WORDS = " раз два три четыре пять шесть."


def _builder(voices, closed, **kwargs):
    counter = [0]

    def next_id():
        counter[0] += 1
        return f"t_{counter[0]:04d}"

    async def on_open(turn):
        pass

    async def on_close(event, turn):
        closed.append(event)

    return TurnBuilder("s", kwargs.pop("feed", None), set(voices), next_id,
                       lambda who: "unknown" if who.kind == "unknown" else "government",
                       on_open, on_close, **kwargs)


async def _play(builder, segments):
    for voice, text, t in segments:
        builder.add(voice, text, t)
        await builder.advance(t)
    await builder.flush(segments[-1][2], "end")


class OpenSetIdentityTests(unittest.IsolatedAsyncioTestCase):
    """Sittings where strangers speak (journalists, backbenchers) must never borrow an enrolled voice."""

    def test_unknown_speaker_key(self):
        for key in (None, "", "unknown", "cluster:speaker_1"):
            self.assertTrue(is_unknown_speaker_key(key), key)
        for key in ("мариязахарова", "davidcameron", "speaker"):
            self.assertFalse(is_unknown_speaker_key(key), key)
        self.assertEqual(Identity("Unidentified member", "unknown", "none").key, "unknown")
        self.assertEqual(Identity("Unidentified member", "unknown", "none", cluster_id="speaker_2").key, "cluster:speaker_2")
        self.assertEqual(Identity(ZAKHAROVA, "member", "voice", cluster_id="speaker_2").key, "мариязахарова")

    def test_voice_policy_is_validated(self):
        with self.assertRaises(ValueError):
            _builder({ZAKHAROVA}, [], voice_policy="maybe")
        self.assertEqual(_builder({ZAKHAROVA}, []).voice_policy, "open")

    async def test_zakharova_journalists_stay_unknown_and_separate(self):
        closed: list[dict] = []
        b = _builder({ZAKHAROVA}, closed, voice_policy="open")
        await _play(b, [(ZAKHAROVA, WORDS, 0.0), (ZAKHAROVA, WORDS, 2.0),
                        ("speaker_1", WORDS, 10.0), ("speaker_1", WORDS, 12.0),
                        ("speaker_2", WORDS, 20.0), ("speaker_2", WORDS, 22.0),
                        (ZAKHAROVA, WORDS, 30.0), (ZAKHAROVA, WORDS, 32.0),
                        ("speaker_1", WORDS, 40.0)])
        self.assertEqual([e["speaker_key"] for e in closed],
                         ["мариязахарова", "cluster:speaker_1", "cluster:speaker_2", "мариязахарова", "cluster:speaker_1"])
        self.assertEqual(closed[0]["speaker"], ZAKHAROVA)
        self.assertEqual(closed[0]["name_source"], "voice_reference")
        for e in closed[1:3] + closed[4:]:
            self.assertEqual(e["speaker"], "Unidentified member")
            self.assertEqual(e["name_source"], "unknown")
            self.assertEqual(e["side"], "unknown")
            self.assertFalse(e["continues"])
        self.assertEqual(b.voice_map, {})

    async def test_unknown_cluster_never_continues(self):
        closed: list[dict] = []
        b = _builder({ZAKHAROVA}, closed, voice_policy="open")
        # same cluster across an explicit close and reopen (last_key == key)
        for t in (0.0, 2.0):
            b.add("speaker_1", WORDS, t)
        await b.advance(10.0)
        await b.close("break", 10.0)
        for t in (12.0, 14.0):
            b.add("speaker_1", WORDS, t)
        await b.advance(20.0)
        # a long monologue cut into passages (_open(..., continues=True))
        for i in range(20):
            b.add("speaker_1", WORDS, 20.0 + i * 5)
        await b.flush(120.0, "end")
        self.assertGreaterEqual(len(closed), 3)
        self.assertTrue(all(e["speaker_key"] == "cluster:speaker_1" for e in closed))
        self.assertTrue(any(e["closed_by"] == "passage" for e in closed))
        self.assertFalse(any(e["continues"] for e in closed))

        unknown = Identity("Unidentified member", "unknown", "none", cluster_id="speaker_1")
        b.last_key = unknown.key
        await b._open(unknown, 200.0, continues=True)
        self.assertFalse(b.active.continues)
        # identified speakers still continue as before
        member = Identity(ZAKHAROVA, "member", "voice")
        b.last_key = member.key
        await b._open(member, 210.0)
        self.assertTrue(b.active.continues)

    async def test_closed_two_voice_sitting_still_pairs(self):
        closed: list[dict] = []
        b = _builder({"Alice Smith", "Bob Jones"}, closed, voice_policy="closed")
        await _play(b, [("Alice Smith", WORDS, 0.0), ("Alice Smith", WORDS, 2.0),
                        ("speaker_1", WORDS, 10.0), ("speaker_1", WORDS, 12.0)])
        self.assertEqual([e["speaker"] for e in closed], ["Alice Smith", "Bob Jones"])
        self.assertEqual(closed[0]["name_source"], "voice_reference")
        self.assertEqual(closed[1]["name_source"], "voice_paired")
        self.assertEqual(b.voice_map, {"speaker_1": "bobjones"})
        self.assertEqual(b.guess("speaker_1", 20.0).source, "voice_paired")

    async def test_closed_single_voice_sitting_refuses_to_pair(self):
        for label, voices, moderator in (("one voice", {"Alice Smith"}, None),
                                         ("one voice and a moderator", {"Alice Smith", "Chair Person"}, "Chair Person")):
            with self.subTest(label):
                closed: list[dict] = []
                b = _builder(voices, closed, voice_policy="closed", moderator=moderator)
                await _play(b, [("Alice Smith", WORDS, 0.0), ("speaker_1", WORDS, 10.0), ("speaker_1", WORDS, 12.0)])
                self.assertEqual([e["speaker_key"] for e in closed], ["alicesmith", "cluster:speaker_1"])
                self.assertEqual(closed[1]["name_source"], "unknown")
                self.assertEqual(b.voice_map, {})
        # "Mr Speaker" is the chair, not a participant to pair with
        b = _builder({"Mr Speaker", "Alice Smith"}, [], voice_policy="closed")
        who = b.debate_identity(Segment(5.0, "anon_1", WORDS))
        self.assertEqual((who.kind, who.cluster_id, who.key), ("unknown", "anon_1", "cluster:anon_1"))
        self.assertEqual(b.voice_map, {})

    async def test_script_debate_follows_its_script(self):
        closed: list[dict] = []
        b = _builder({"Alice Smith", "Bob Jones"}, closed, voice_policy="open")
        b.script = ["Alice Smith", "Bob Jones"]
        await _play(b, [("speaker_1", WORDS, 0.0), ("speaker_1", WORDS, 2.0),
                        ("speaker_2", WORDS, 10.0), ("speaker_2", WORDS, 12.0)])
        self.assertEqual([e["speaker"] for e in closed], ["Alice Smith", "Bob Jones"])
        self.assertEqual({e["name_source"] for e in closed}, {"script"})

    async def test_commons_without_feed_does_not_pair_mps_with_cameron(self):
        self.assertEqual(CAMERON.effective_voice_policy, "open")
        closed: list[dict] = []
        b = _builder(set(CAMERON.voice_refs), closed, voice_policy=CAMERON.effective_voice_policy)
        await _play(b, [("David Cameron", WORDS, 0.0), ("David Cameron", WORDS, 2.0),
                        ("voice_7", WORDS, 10.0), ("voice_7", WORDS, 12.0),
                        ("speaker_1", WORDS, 20.0), ("speaker_1", WORDS, 22.0)])
        self.assertEqual(closed[0]["speaker"], "David Cameron")
        self.assertEqual(closed[1]["speaker_key"], "cluster:voice_7")
        self.assertEqual(closed[1]["name_source"], "unknown")
        # Voxtral's anonymous "speaker_1" shares name_key "speaker" with the enrolled "Mr Speaker": still a stranger
        self.assertIn("Mr Speaker", CAMERON.voice_refs)
        self.assertEqual(closed[2]["speaker_key"], "cluster:speaker_1")
        self.assertEqual(closed[2]["name_source"], "unknown")
        for e in closed[1:]:
            self.assertNotEqual(e["speaker"], "David Cameron")
            self.assertNotEqual(e["speaker"], "Mr Speaker")
            self.assertNotEqual(e["party"], "Speaker")
            self.assertNotEqual(e["name_source"], "voice_paired")
        self.assertEqual(b.voice_map, {})
        self.assertEqual(b.chair_run, 0)


class VoicePolicyConfigTests(unittest.TestCase):
    def test_validation_default_and_public(self):
        with self.assertRaises(ValueError):
            SessionConfig(**_base_kwargs(voice_policy="sometimes"))
        self.assertEqual(SessionConfig(**_base_kwargs()).effective_voice_policy, "open")
        self.assertEqual(SessionConfig(**_base_kwargs(mic=True)).effective_voice_policy, "closed")
        self.assertEqual(SessionConfig(**_base_kwargs(mic=True, voice_policy="open")).effective_voice_policy, "open")
        self.assertEqual(SessionConfig(**_base_kwargs(voice_policy="closed")).effective_voice_policy, "closed")
        self.assertEqual(SPAIN_DEBATE.voice_policy, "closed")
        self.assertEqual(SPAIN_DEBATE.public()["voice_policy"], "closed")
        self.assertEqual(CAMERON.public()["voice_policy"], "open")

    def test_zakharova_deploy_json_is_open(self):
        path = Path(sessions.ROOT) / "deploy/render/sessions/2026-12-02-zakharova-qa.json"
        self.assertEqual(json.loads(path.read_text())["voice_policy"], "open")

    def test_load_imported_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch.object(sessions, "IMPORTED", folder):
                SessionConfig(**_base_kwargs(id="2026-12-01-closed", voice_policy="closed")).save()
                SessionConfig(**_base_kwargs(id="2026-12-01-open-mic", mic=True, voice_policy="open")).save()
                for sid, extra in (("2026-12-01-mic", {"mic": True}), ("2026-12-01-plain", {}),
                                   ("2026-12-01-bad", {"voice_policy": "sometimes"})):
                    payload = {**_base_kwargs(id=sid), **extra}
                    payload["government_parties"] = list(payload["government_parties"])
                    (folder / f"{sid}.json").write_text(json.dumps(payload))
                loaded = sessions.load_imported()
                self.assertNotIn("2026-12-01-bad", loaded)
                self.assertEqual(loaded["2026-12-01-closed"].voice_policy, "closed")
                self.assertEqual(loaded["2026-12-01-open-mic"].effective_voice_policy, "open")
                self.assertIsNone(loaded["2026-12-01-mic"].voice_policy)
                self.assertEqual(loaded["2026-12-01-mic"].effective_voice_policy, "closed")
                self.assertEqual(loaded["2026-12-01-plain"].effective_voice_policy, "open")


def _reading(position="for"):
    return TurnReading(headline="h", kind="speech", answer="not_applicable", position=position,
                       position_reason="r", now="now")


class UnknownSpeakerIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_reader_records_no_position_for_unknown_speakers(self):
        reader = Reader("b", "q")
        for key in ("unknown", "cluster:speaker_1", "мариязахарова"):
            turn = {"id": "t", "speaker": key, "speaker_key": key, "party": None, "text": "x"}
            with patch.object(reader, "_ask", AsyncMock(return_value=_reading())):
                await reader.read(turn, [])
        self.assertEqual(reader.positions, {"мариязахарова": "for"})

    async def test_runtime_read_gives_unknown_speakers_no_history(self):
        rt = server.Runtime(SessionConfig(**_base_kwargs(id="2026-12-01-iso")), AsyncMock())
        rt.publish = MagicMock()
        rt.turns = [{"id": f"t_{i}", "speaker": "Unidentified member", "speaker_key": k, "side": "unknown", "text": "x"}
                    for i, k in enumerate(("cluster:speaker_1", "cluster:speaker_1", "unknown", "unknown", "alice"))]
        rt.turns.append({"id": "t_9", "speaker": "Alice", "speaker_key": "alice", "side": "government", "text": "x"})
        rt.reader.read = AsyncMock(return_value=_reading())
        for turn in rt.turns[1], rt.turns[3]:
            await rt.read(turn)
            self.assertEqual(rt.reader.read.call_args.args[2], [])
        await rt.read(rt.turns[-1])
        self.assertEqual([t["id"] for t in rt.reader.read.call_args.args[2]], ["t_4"])

    def test_runtime_resume_skips_unknown_positions(self):
        cfg = SessionConfig(**_base_kwargs(id="2026-12-01-resume"))
        rt = server.Runtime(cfg, AsyncMock())
        rt.publish = MagicMock()
        events = []
        for i, (name, key) in enumerate((("Unidentified member", "cluster:speaker_1"),
                                         ("Unidentified member", "unknown"), ("Alice", "alice"))):
            tid = f"t_{i + 1:04d}"
            events.append({"type": "turn", "id": tid, "session": cfg.id, "speaker": name, "speaker_key": key,
                           "side": "unknown", "t_start": float(i * 10), "t_end": float(i * 10 + 5), "text": "x",
                           "pass": 1})
            events.append({"type": "insight", "id": tid, "turn_id": tid, "session": cfg.id, "speaker_key": key,
                           "position": "against", "now": "n"})
        with patch.object(server, "hub", MagicMock(events=events)):
            rt.resume()
        self.assertEqual(rt.reader.positions, {"Alice": "against"})

    async def test_runtime_builder_uses_effective_voice_policy(self):
        for cfg, expected in ((SessionConfig(**_base_kwargs(id="2026-12-01-open")), "open"),
                              (SessionConfig(**_base_kwargs(id="2026-12-01-mic", mic=True)), "closed")):
            rt = server.Runtime(cfg, AsyncMock())
            builder = await rt.resume_builder(0.0)
            self.assertEqual(builder.voice_policy, expected)


class LayoutConfigTests(unittest.TestCase):
    def test_validation(self):
        for fmt in sessions.FORMATS:
            self.assertEqual(SessionConfig(**_base_kwargs(format=fmt)).format, fmt)
        for layout in (None, "split", "single"):
            self.assertEqual(SessionConfig(**_base_kwargs(layout=layout)).layout, layout)
        self.assertEqual(SessionConfig(**_base_kwargs(lane_labels=("A", "B"))).lane_labels, ("A", "B"))
        self.assertIsNone(SessionConfig(**_base_kwargs()).lane_labels)
        for bad in ({"format": "rally"}, {"format": ""}, {"layout": "triple"}, {"layout": "Single"},
                    {"lane_labels": "ab"}, {"lane_labels": ("A",)}, {"lane_labels": ("A", "B", "C")},
                    {"lane_labels": ("A", "")}, {"lane_labels": ("A", "  ")}, {"lane_labels": ("A", 2)},
                    {"lane_labels": ["A", "B"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                SessionConfig(**_base_kwargs(**bad))

    def test_public(self):
        pub = SessionConfig(**_base_kwargs(format="debate", layout="split", lane_labels=("L", "R"))).public()
        self.assertEqual((pub["format"], pub["layout"], pub["lane_labels"]), ("debate", "split", ["L", "R"]))
        pub = SessionConfig(**_base_kwargs()).public()
        self.assertEqual((pub["format"], pub["layout"], pub["lane_labels"]), (None, None, None))
        self.assertEqual((sessions.DUMA.format, sessions.DUMA.layout), ("briefing", "single"))
        self.assertEqual(sessions.NPC.public()["lane_labels"], ["发布方", "提问方"])
        self.assertEqual((sessions.NPC.format, sessions.NPC.layout), ("press_conference", "split"))
        for cfg in (CAMERON, BREXIT, PMQS, SPAIN_DEBATE):
            self.assertEqual((cfg.format, cfg.layout, cfg.lane_labels), (None, None, None), cfg.id)

    def test_load_imported_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch.object(sessions, "IMPORTED", folder):
                SessionConfig(**_base_kwargs(id="2026-12-01-saved", format="panel", layout="single",
                                             lane_labels=("L", "R"))).save()
                cases = (("2026-12-01-null", {"lane_labels": None}), ("2026-12-01-list", {"lane_labels": ["A", "B"]}),
                         ("2026-12-01-str", {"lane_labels": "ab"}), ("2026-12-01-one", {"lane_labels": ["A"]}),
                         ("2026-12-01-badfmt", {"format": "rally"}), ("2026-12-01-badlayout", {"layout": "wide"}))
                for sid, extra in cases:
                    payload = {**_base_kwargs(id=sid), **extra}
                    payload["government_parties"] = list(payload["government_parties"])
                    (folder / f"{sid}.json").write_text(json.dumps(payload))
                loaded = sessions.load_imported()
                saved = loaded["2026-12-01-saved"]
                self.assertEqual((saved.format, saved.layout, saved.lane_labels), ("panel", "single", ("L", "R")))
                self.assertIsNone(loaded["2026-12-01-null"].lane_labels)
                self.assertEqual(loaded["2026-12-01-list"].lane_labels, ("A", "B"))
                for sid in ("2026-12-01-str", "2026-12-01-one", "2026-12-01-badfmt", "2026-12-01-badlayout"):
                    self.assertNotIn(sid, loaded)

    def test_zakharova_deploy_json_is_a_single_press_conference(self):
        with patch.object(sessions, "IMPORTED", Path(sessions.ROOT) / "deploy/render/sessions"):
            cfg = sessions.load_imported()["2026-12-02-zakharova-qa"]
        self.assertEqual((cfg.format, cfg.layout), ("press_conference", "single"))


class SideOfTests(unittest.TestCase):
    def side(self, cfg, name, kind="member", party=None):
        return server.Runtime(cfg, AsyncMock()).side_of(Identity(name, kind, "voice", party=party))

    def test_configured_sides_win(self):
        npc = sessions.NPC
        self.assertEqual(self.side(npc, sessions.NPC_REPORTER), "opposition")
        self.assertEqual(self.side(npc, sessions.NPC_NDRC, party="中国共产党"), "government")
        for p in sessions.DUMA.participants:
            self.assertEqual(self.side(sessions.DUMA, p["name"], party=p["party"]), "opposition")
        self.assertEqual(self.side(SPAIN_DEBATE, "Pedro Sánchez", party="PSOE"), "government")
        self.assertEqual(self.side(SPAIN_DEBATE, "Alberto Núñez Feijóo", party="PP"), "opposition")
        self.assertEqual(self.side(SPAIN_DEBATE, "María Casado"), "chair")

    def test_unknown_and_party_fallbacks(self):
        self.assertEqual(self.side(CAMERON, "David Cameron", party="Conservative"), "government")
        self.assertEqual(self.side(CAMERON, "Angus Robertson", party="Scottish National Party"), "opposition")
        self.assertEqual(self.side(CAMERON, "Mr Speaker", kind="chair"), "chair")
        self.assertEqual(self.side(CAMERON, "Someone"), "unknown")
        self.assertEqual(self.side(CAMERON, "Unidentified member", kind="unknown", party="Conservative"), "unknown")
        self.assertEqual(self.side(sessions.NPC, sessions.NPC_REPORTER, kind="unknown"), "unknown")
        with patch.object(sessions, "IMPORTED", Path(sessions.ROOT) / "deploy/render/sessions"):
            zak = sessions.load_imported()["2026-12-02-zakharova-qa"]
        self.assertEqual(self.side(zak, ZAKHAROVA, party="МИД России"), "government")
        self.assertEqual(self.side(zak, "Unidentified member", kind="unknown"), "unknown")
        mic = SessionConfig(**_base_kwargs(mic=True, participants=({"name": "Ann", "side": "for"},)))
        self.assertEqual(self.side(mic, "Ann"), "government")
        self.assertEqual(self.side(mic, "Bob", party="Gov"), "unknown")


class RoleAndUnknownLabelTests(unittest.IsolatedAsyncioTestCase):
    """Roles travel as language-neutral codes from config; the unknown label follows the sitting type."""

    @staticmethod
    def zakharova():
        with patch.object(sessions, "IMPORTED", Path(sessions.ROOT) / "deploy/render/sessions"):
            return sessions.load_imported()["2026-12-02-zakharova-qa"]

    async def builder(self, cfg, voices=()):
        rt = server.Runtime(cfg, AsyncMock())
        rt.voices = {v: f"{v}.wav" for v in voices}
        return await rt.resume_builder(0.0)

    async def test_unknown_label_follows_uk_commons(self):
        from despatch.graph.models import Claim, speaker_of
        for cfg, label in ((SessionConfig(**_base_kwargs(id="2026-12-01-commons", uk_commons=True)), "Unidentified member"),
                           (SessionConfig(**_base_kwargs(id="2026-12-01-other", uk_commons=False)), "Unidentified speaker")):
            b = await self.builder(cfg)
            who = b.unidentified(Segment(1.0, "speaker_3", "x"))
            self.assertEqual((who.name, who.kind, who.key), (label, "unknown", "cluster:speaker_3"))
            self.assertEqual(b.resolve(Segment(1.0, None, "x"), 1.0).name, label)
            claim = Claim(id="c_1", session=cfg.id, turn_id="t_0001", speaker=who.name, topic="T", topic_id="t",
                          argument="A", t_audio=1.0)
            speaker = speaker_of(claim)
            self.assertEqual((speaker.key, speaker.label, speaker.party), ("unknown-turn-t_0001", "Unknown speaker", None))

    def test_default_unknown_label_is_unchanged(self):
        self.assertEqual(_builder(set(), []).unidentified(Segment(0.0, None, "x")).name, "Unidentified member")

    async def test_spain_debate_roles_are_codes(self):
        names = ("Pedro Sánchez", "Alberto Núñez Feijóo", "María Casado")
        b = await self.builder(SPAIN_DEBATE, names)
        expected = {"Pedro Sánchez": ("member", "candidate", "PSOE"),
                    "Alberto Núñez Feijóo": ("member", "candidate", "PP"),
                    "María Casado": ("chair", "moderator", None)}
        for name, (kind, role, party) in expected.items():
            who = b.voice_identity(Identity(name, "member", "voice").key)
            self.assertEqual((who.kind, who.role, who.party), (kind, role, party), name)
        for t, name in ((150.0, "María Casado"), (200.0, "Alberto Núñez Feijóo"), (300.0, "Pedro Sánchez")):
            who = b.resolve(Segment(t, None, "x"), t)
            self.assertEqual((who.name, who.source), (name, "broadcast_cue"))
            self.assertEqual((who.kind, who.role, who.party), expected[name], name)
        self.assertEqual(b.resolve(Segment(500.0, None, "x"), 500.0).name, "Unidentified speaker")

    async def test_other_sittings_never_get_candidate(self):
        for cfg in (sessions.DUMA, sessions.NPC, self.zakharova()):
            names = [p["name"] for p in cfg.participants]
            b = await self.builder(cfg, names)
            self.assertEqual(b.unknown_label, "Unidentified speaker", cfg.id)
            for name in names:
                who = b.voice_identity(Identity(name, "member", "voice").key)
                self.assertIsNone(who.role, f"{cfg.id} {name}")
            for start, _end, name in cfg.speaker_cues:
                who = b.resolve(Segment(start + 0.5, None, "x"), start + 0.5)
                self.assertEqual(who.name, name)
                self.assertIsNone(who.role, f"{cfg.id} {name}")


class AnonymousVoiceLabelTests(unittest.IsolatedAsyncioTestCase):
    """Voxtral's anonymous labels ("speaker_1") must never be read as the enrolled "Mr Speaker" (name_key "speaker")."""

    LABELS = ("speaker_1", "speaker_0", "SPEAKER_02", "speaker-1", " speaker_3 ")

    def test_voice_key(self):
        b = _builder({"Mr Speaker", "David Cameron"}, [])
        for label in self.LABELS:
            self.assertEqual(b._voice_key(label), "", label)
        self.assertEqual(b._voice_key(None), "")
        self.assertEqual(b._voice_key(""), "")
        self.assertEqual(b._voice_key("Mr Speaker"), "speaker")
        self.assertEqual(b._voice_key("David Cameron"), "davidcameron")
        self.assertEqual(b._voice_key("speakers_1"), "speakers")       # not an anonymous label
        # someone enrolled under that exact label keeps it
        self.assertEqual(_builder({"speaker_1"}, [])._voice_key("speaker_1"), "speaker")

    async def test_open_sitting_without_feed_keeps_anonymous_labels_unidentified(self):
        for label in self.LABELS:
            with self.subTest(label=label):
                closed: list[dict] = []
                b = _builder({"Mr Speaker", "David Cameron"}, closed, voice_policy="open")
                who = b.resolve(Segment(1.0, label, WORDS), 1.0)
                self.assertEqual((who.kind, who.source, who.key), ("unknown", "none", f"cluster:{label}"))
                await _play(b, [(label, WORDS, 0.0), (label, WORDS, 2.0), (label, WORDS, 4.0)])
                self.assertEqual(b.chair_run, 0)
                self.assertEqual([e["speaker_key"] for e in closed], [f"cluster:{label}"])
                self.assertEqual(closed[0]["speaker"], "Unidentified member")
                self.assertEqual(closed[0]["name_source"], "unknown")
                self.assertIsNone(closed[0]["party"])

    async def test_enrolled_speaker_is_still_the_chair(self):
        closed: list[dict] = []
        b = _builder({"Mr Speaker", "David Cameron"}, closed, voice_policy="open")
        b.add("Mr Speaker", " Order, order.", 0.0)
        self.assertEqual(b.chair_run, 2)
        b.add("Mr Speaker", WORDS, 1.0)
        self.assertEqual(b.chair_run, 8)
        who = b.resolve(Segment(1.0, "Mr Speaker", WORDS, b.chair_run), 1.0)
        self.assertEqual((who.name, who.kind, who.key), ("Mr Speaker", "chair", "speaker"))
        b.add("speaker_1", WORDS, 2.0)
        self.assertEqual(b.chair_run, 0)
        await b.flush(5.0, "end")
        self.assertEqual(closed[0]["speaker_key"], "speaker")
        self.assertEqual(closed[0]["party"], "Speaker")

    def test_feed_names_an_anonymous_label(self):
        feed = FloorFeed()
        feed.entries = [FloorEntry(t=0.0, utc="2016-02-22T15:30:00Z", kind="member", label="Mr Angus Robertson",
                                   name="Angus Robertson", constituency="Moray", party="Scottish National Party")]
        b = _builder({"Mr Speaker", "David Cameron"}, [], feed=feed)
        who = b.resolve(Segment(5.0, "speaker_1", WORDS, 30), 10.0)
        self.assertEqual((who.name, who.kind, who.source), ("Angus Robertson", "member", "annunciator"))

    def test_closed_sitting_pairs_an_anonymous_label(self):
        b = _builder({"Mr Speaker", "Alice Smith", "Bob Jones"}, [], voice_policy="closed")
        who = b.resolve(Segment(5.0, "speaker_1", WORDS), 5.0)
        self.assertEqual(who.source, "voice_paired")
        self.assertIn(who.name, ("Alice Smith", "Bob Jones"))
        self.assertEqual(set(b.voice_map), {"speaker_1"})


def _intro(name=None, org=None, quote=None, **extra):
    return TurnReading(headline="h", kind="question", answer="not_applicable", position="unclear", now="now",
                       introduced_name=name, introduced_org=org, introduced_quote=quote, **extra)


def _cluster_turn(text, key="cluster:speaker_1", tid="t_0002", **extra):
    return {"id": tid, "speaker": "Unidentified speaker", "speaker_key": key, "side": "unknown", "party": None,
            "text": text, **extra}


CHAIR_RU = {"id": "t_0001", "speaker": ZAKHAROVA, "speaker_key": "мариязахарова", "side": "government",
            "text": "Мы об этом уже говорили. Так, следующий вопрос. Пожалуйста, слово Ивану Петрову."}
CHAIR_EN = {"id": "t_0001", "speaker": "Host", "speaker_key": "host", "side": "chair",
            "text": "That is all I can say on that. Next question, please. Anna Smith, Reuters."}


class SelfIntroductionTests(unittest.IsolatedAsyncioTestCase):
    def check(self, reading, text, previous=None, key="cluster:speaker_1"):
        return verify_self_introduction(reading, _cluster_turn(text, key=key), previous)

    def test_turn_reading_fields_are_optional(self):
        reading = _reading()
        self.assertEqual((reading.introduced_name, reading.introduced_org, reading.introduced_quote), (None, None, None))
        self.assertIn("introduced_quote", TurnReading.model_json_schema()["properties"])
        from despatch.live.reader import style_for_language
        for lang in ("es", "ru", "zh"):
            self.assertIn("`introduced_quote`", style_for_language(lang), lang)

    def test_accepted_introductions(self):
        cases = [
            ("en name and outlet", _intro("Anna Smith", "Reuters", "I'm Anna Smith from Reuters"),
             "Good afternoon. I'm Anna Smith from Reuters. My question is about the budget.", None, ("Anna Smith", "Reuters")),
            ("en name only", _intro("  Anna Smith ", None, "My name is Anna Smith"),
             "Thank you. My name is Anna Smith and I want to ask about the deficit.", None, ("Anna Smith", None)),
            ("en outlet only", _intro(None, "BBC News", "BBC News"),
             "BBC News. Minister, what about the deficit?", None, ("BBC News", None)),
            ("en outlet as name and org", _intro("BBC", "BBC", "I'm from the BBC"),
             "Hello, I'm from the BBC. A question on trade.", None, ("BBC", None)),
            ("en generic name, real outlet", _intro("Journalist", "CNN", "CNN"),
             "CNN. Will the minister resign?", None, ("CNN", None)),
            ("en chair call", _intro("Anna Smith", "Reuters", "Anna Smith, Reuters"),
             "Thank you. What is the plan for the summit?", [CHAIR_EN], ("Anna Smith", "Reuters")),
            ("es self", _intro("Ana García", "EFE", "Soy Ana García, de la agencia EFE"),
             "Buenas tardes. Soy Ana García, de la agencia EFE. Mi pregunta es sobre la vivienda.", None, ("Ana García", "EFE")),
            ("es outlet only", _intro(None, "RTVE", "RTVE"), "RTVE. Una pregunta sobre el presupuesto.", None, ("RTVE", None)),
            ("ru self", _intro("Иван Петров", "РИА Новости", "Иван Петров, РИА Новости"),
             "Добрый день, Мария Владимировна! Иван Петров, РИА Новости. У меня вопрос о санкциях.", None,
             ("Иван Петров", "РИА Новости")),
            ("ru меня зовут", _intro("Андрей", "ТАСС", "меня зовут Андрей, ТАСС"),
             "Здравствуйте, меня зовут Андрей, ТАСС. Вопрос о газе.", None, ("Андрей", "ТАСС")),
            ("ru outlet only", _intro(None, "RT", "RT"), "RT. Вопрос о выборах.", None, ("RT", None)),
            ("ru inflected chair call", _intro("Иван Петров", None, "слово Ивану Петрову"),
             "Спасибо. У меня вопрос о санкциях.", [CHAIR_RU], ("Иван Петров", None)),
            ("ru short handover", _intro("Андрей", None, "Андрею"),
             "Спасибо большое.", [{"id": "t_1", "text": "Андрею."}], ("Андрей", None)),
            ("zh self", _intro("王明", "新华社", "我是新华社记者王明"),
             "谢谢主持人。我是新华社记者王明。我的问题是关于经济增长。", None, ("王明", "新华社")),
            ("zh outlet only traditional", _intro(None, "新華社", "新華社記者"),
             "新华社记者。请问今年的目标是什么？", None, ("新華社", None)),
            ("zh chair call", _intro(None, "人民日报", "请人民日报记者提问"), "谢谢。我想问一下就业问题。",
             [{"id": "t_1", "text": "好，下面请人民日报记者提问。"}], ("人民日报", None)),
        ]
        for label, reading, text, previous, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.check(reading, text, previous), expected)

    def test_rejected_introductions(self):
        long_en = ("Thank you, Minister. I have been following this question for many years now and a great many "
                   "people disagree with you, here in this room and across the whole country, as you well know. "
                   "Yesterday Anna Smith of the Guardian reported that the plan was dead.")
        vdl_prev = {"id": "t_1", "text": "Мы много раз это говорили, и вот вчера, как заявила Урсула фон дер Ляйен, "
                                         "санкции продолжатся, а мы ответим."}
        cases = [
            ("en third party, fabricated", _intro("Ursula von der Leyen", None, "I am Ursula von der Leyen"),
             "Thank you. My question is about what Ursula von der Leyen said yesterday.", None),
            ("en third party, verbatim", _intro("Ursula von der Leyen", None, "Ursula von der Leyen"),
             "Thank you. My question is about what Ursula von der Leyen said yesterday.", None),
            ("en third party after I'm", _intro("Ursula von der Leyen", None, "I'm asking about Ursula von der Leyen"),
             "I'm asking about Ursula von der Leyen and her plan.", None),
            ("en quoting", _intro("Ursula von der Leyen", None, "Ursula von der Leyen"),
             "I'm going to quote Ursula von der Leyen here.", None),
            ("en earlier in monologue", _intro("Anna Smith", "the Guardian", "Anna Smith of the Guardian"), long_en, None),
            ("en ungrounded name", _intro("Anna Smith", None, "Reuters"), "Reuters. A question.", None),
            ("en not verbatim", _intro("Anna Smith", "Reuters", "Anna Smith from Reuters"), "Reuters here. A question.", None),
            ("en no quote", _intro("Anna Smith", "Reuters", None), "Anna Smith, Reuters. A question.", None),
            ("en chair turn too far back", _intro("Anna Smith", "Reuters", "Anna Smith, Reuters"), "A question.",
             [{"id": "t_1", "text": "Next question, please. Anna Smith, Reuters. " + "We will move on to other business now. " * 12}]),
            ("es sobre", _intro("Pedro Sánchez", None, "sobre Pedro Sánchez"), "Mi pregunta es sobre Pedro Sánchez y su plan.", None),
            ("ru third party, fabricated", _intro("Урсула фон дер Ляйен", None, "Урсула фон дер Ляйен"),
             "Добрый день. У меня вопрос по поводу заявления Урсулы фон дер Ляйен о санкциях.", None),
            ("ru third party, verbatim", _intro("Урсула фон дер Ляйен", None, "заявления Урсулы фон дер Ляйен"),
             "Добрый день. У меня вопрос по поводу заявления Урсулы фон дер Ляйен о санкциях.", None),
            ("ru про", _intro("Урсула фон дер Ляйен", None, "про Урсулу фон дер Ляйен"),
             "Вопрос про Урсулу фон дер Ляйен.", None),
            ("ru third party in the previous turn", _intro("Урсула фон дер Ляйен", None, "Урсула фон дер Ляйен"),
             "Спасибо. Вопрос.", [vdl_prev]),
            ("zh third party", _intro("王毅", None, "关于王毅外长"), "我的问题是关于王毅外长的讲话。", None),
        ]
        for label, reading, text, previous in cases:
            with self.subTest(label):
                self.assertEqual(self.check(reading, text, previous), (None, None))

    def test_press_conference_introductions_after_a_long_greeting(self):
        greeting = ("Добрый день, Мария Владимировна, большое спасибо за возможность задать вопрос. ")
        text = greeting + "Корреспондент РИА Новости Алексей Иванов. У меня вопрос о санкциях."
        reading = _intro("Алексей Иванов", "РИА Новости", "Корреспондент РИА Новости Алексей Иванов")
        self.assertEqual(self.check(reading, text), ("Алексей Иванов", "РИА Новости"))
        # no role cue at all: the name still counts within the longer opening window
        long_greeting = greeting + "Очень рада снова вас видеть на брифинге, здравствуйте, коллеги. "
        self.assertGreater(len(" ".join(long_greeting.split())), 100)
        self.assertEqual(self.check(_intro("Алексей Иванов", "РИА Новости", "Алексей Иванов, РИА Новости"),
                                    long_greeting + "Алексей Иванов, РИА Новости. Вопрос о газе."),
                         ("Алексей Иванов", "РИА Новости"))
        for label, reading, text in [
            ("это", _intro("Анна Смирнова", "ТАСС", "Это Анна Смирнова, ТАСС"),
             greeting + "Это Анна Смирнова, ТАСС. Вопрос о газе."),
            ("en reporter", _intro("Anna Smith", "Reuters", "Reuters reporter Anna Smith"),
             "Good afternoon and thank you very much for taking my question today, Minister, it is much appreciated. "
             "Reuters reporter Anna Smith. On the budget."),
        ]:
            with self.subTest(label):
                self.assertEqual(self.check(reading, text), (reading.introduced_name, reading.introduced_org))
        for label, reading, text in [
            ("телеканале", _intro("Дождь", None, "вопрос о телеканале Дождь"),
             greeting + "У меня вопрос о телеканале Дождь и его лицензии."),
            ("слова корреспондента", _intro("ТАСС", None, "слова корреспондента ТАСС"),
             greeting + "Как вы прокомментируете слова корреспондента ТАСС о переговорах?"),
            ("это third party", _intro("Путин", None, "это Путин"),
             "У меня вопрос о том, что это Путин сказал на встрече вчера."),
        ]:
            with self.subTest(label):
                self.assertEqual(self.check(reading, text), (None, None))

    def test_generic_placeholders_are_rejected(self):
        for name in ("Unknown", "unidentified speaker", "Unidentified member", "Speaker", "journalist", "Reporter",
                     "Correspondent", "Moderator", "chair", "host", "null", "None", "N/A", "Журналист", "корреспондент",
                     "Неопознанный выступающий", "модератор", "ведущий", "记者", "主持人", "未识别发言人", "Periodista",
                     "moderador", "cluster:speaker_1", "x" * 81, "123", "   "):
            with self.subTest(name=name):
                self.assertEqual(self.check(_intro(name, None, name), f"{name}. A question."), (None, None))

    def test_identified_speakers_are_never_renamed(self):
        reading = _intro("Anna Smith", "Reuters", "Anna Smith, Reuters")
        for key in ("annasmith", "мариязахарова", "speaker"):
            self.assertEqual(self.check(reading, "Anna Smith, Reuters. A question.", key=key), (None, None))
        for key in ("unknown", "cluster:speaker_1"):
            self.assertEqual(self.check(reading, "Anna Smith, Reuters. A question.", key=key), ("Anna Smith", "Reuters"))

    async def test_reader_asks_only_for_unknown_speakers_and_verifies(self):
        reader = Reader("b", "q")
        good = _intro("Anna Smith", "Reuters", "Anna Smith, Reuters")
        prompts = []

        async def ask(prompt, schema, max_tokens=900):
            prompts.append(prompt)
            return good.model_copy()

        with patch.object(reader, "_ask", side_effect=ask):
            out = await reader.read(_cluster_turn("Anna Smith, Reuters. A question."), [])
            self.assertEqual((out.introduced_name, out.introduced_org, out.introduced_quote),
                             ("Anna Smith", "Reuters", "Anna Smith, Reuters"))
            self.assertIn(INTRO_ASK, prompts[-1])
            self.assertIn("currently unidentified", prompts[-1])

            known = {"id": "t_9", "speaker": "Anna Smith", "speaker_key": "annasmith", "text": "Anna Smith, Reuters."}
            out = await reader.read(known, [])
            self.assertEqual((out.introduced_name, out.introduced_org, out.introduced_quote), (None, None, None))
            self.assertIn(INTRO_SKIP, prompts[-1])
            self.assertNotIn(INTRO_ASK, prompts[-1])

            out = await reader.read(_cluster_turn("Anna Smith, Reuters. A question."), [], extract_intro=False)
            self.assertEqual((out.introduced_name, out.introduced_org, out.introduced_quote), (None, None, None))
            self.assertIn(INTRO_SKIP, prompts[-1])

            out = await reader.read(_cluster_turn("My question is about Anna Smith of Reuters."), [])
            self.assertEqual((out.introduced_name, out.introduced_org, out.introduced_quote), (None, None, None))
        self.assertEqual(reader.positions, {})


def _runtime(**cfg):
    rt = server.Runtime(SessionConfig(**_base_kwargs(**{"id": "2026-12-01-intro", "uk_commons": False, **cfg})), AsyncMock())
    rt.published = []
    rt.publish = rt.published.append
    return rt


class RuntimeSelfIntroTests(unittest.IsolatedAsyncioTestCase):
    INTRO_TEXT = "Добрый день! Иван Петров, РИА Новости. У меня вопрос о санкциях."

    @staticmethod
    def speakers(rt):
        return [e for e in rt.published if e["type"] == "speaker"]

    @staticmethod
    def insight(rt):
        return [e for e in rt.published if e["type"] == "insight"][-1]

    async def read(self, rt, turn, reading):
        rt.turns.append(turn)
        rt.reader.read = AsyncMock(return_value=reading)
        await rt.read(turn)
        return rt.reader.read

    async def test_publishes_a_self_introduction_for_a_voice_cluster(self):
        rt = _runtime()
        call = await self.read(rt, _cluster_turn(self.INTRO_TEXT),
                               _intro("Иван Петров", "РИА Новости", "Иван Петров, РИА Новости"))
        self.assertEqual(call.call_args.kwargs, {"extract_intro": True})
        self.assertEqual(self.speakers(rt), [{"type": "speaker", "id": "cluster:speaker_1", "name": "Иван Петров",
                                              "kind": "member", "source": "self_intro", "party": "РИА Новости"}])
        self.assertEqual(rt.speaker_profiles["cluster:speaker_1"]["name"], "Иван Петров")
        self.assertIn("cluster:speaker_1", rt.profiled)
        ins = self.insight(rt)
        self.assertEqual((ins["introduced_name"], ins["introduced_org"]), ("Иван Петров", "РИА Новости"))
        self.assertEqual(ins["speaker_key"], "cluster:speaker_1")
        self.assertEqual(rt.reader.positions, {})

        # the next turn by that voice keeps its key but is read under its name, and is never renamed
        follow = _cluster_turn("И ещё один вопрос: Анна Смирнова из ТАСС спрашивала о газе.", tid="t_0003")
        call = await self.read(rt, follow, _intro("Анна Смирнова", "ТАСС", "Анна Смирнова из ТАСС"))
        named = call.call_args.args[0]
        self.assertEqual((named["speaker"], named["party"], named["speaker_key"]),
                         ("Иван Петров", "РИА Новости", "cluster:speaker_1"))
        self.assertEqual(call.call_args.args[2], [])
        self.assertEqual(call.call_args.kwargs, {"extract_intro": False})
        self.assertEqual(rt.turns[-1]["speaker"], "Unidentified speaker")      # self.turns untouched
        self.assertEqual(len(self.speakers(rt)), 1)
        self.assertIsNone(self.insight(rt)["introduced_name"])

    async def test_a_chair_call_names_the_next_voice(self):
        rt = _runtime()
        rt.turns.append({**CHAIR_RU, "t_start": 0.0})
        await self.read(rt, _cluster_turn("Спасибо. У меня вопрос о санкциях."),
                        _intro("Иван Петров", None, "слово Ивану Петрову"))
        self.assertEqual(self.speakers(rt)[0]["name"], "Иван Петров")
        self.assertNotIn("party", self.speakers(rt)[0])

    async def test_never_for_bare_unknown_or_unverified(self):
        rt = _runtime()
        await self.read(rt, _cluster_turn(self.INTRO_TEXT, key="unknown"),
                        _intro("Иван Петров", "РИА Новости", "Иван Петров, РИА Новости"))
        self.assertEqual(self.speakers(rt), [])
        self.assertIsNone(self.insight(rt)["introduced_name"])
        await self.read(rt, _cluster_turn("Вопрос про Урсулу фон дер Ляйен.", tid="t_0003"),
                        _intro("Урсула фон дер Ляйен", None, "про Урсулу фон дер Ляйен"))
        self.assertEqual(self.speakers(rt), [])
        self.assertEqual(rt.speaker_profiles, {})

    async def test_never_overwrites_a_known_profile(self):
        for existing in ({"id": "cluster:speaker_1", "name": "Пётр Иванов", "source": "self_intro"},
                         {"id": "cluster:speaker_1", "source": "voice"},
                         {"id": "cluster:speaker_1", "source": "annunciator"}):
            with self.subTest(existing=existing):
                rt = _runtime()
                rt.speaker_profiles["cluster:speaker_1"] = dict(existing)
                await self.read(rt, _cluster_turn(self.INTRO_TEXT),
                                _intro("Иван Петров", "РИА Новости", "Иван Петров, РИА Новости"))
                self.assertEqual(self.speakers(rt), [])
                self.assertEqual(rt.speaker_profiles["cluster:speaker_1"], existing)

    async def test_never_takes_the_name_of_someone_known(self):
        text = f"Добрый день! {ZAKHAROVA}, МИД России. Вопрос."
        cases = [
            ("enrolled voice", {}, {ZAKHAROVA: "x.wav"}, {}),
            ("participant", {"participants": ({"name": ZAKHAROVA, "side": "for"},)}, {}, {}),
            ("participant display name", {"participants": ({"name": "Захарова М.В.", "display_name": ZAKHAROVA, "side": "for"},)}, {}, {}),
            ("chair", {"chair": ZAKHAROVA}, {}, {}),
            ("profiled", {}, {}, {"мариязахарова": {"id": "мариязахарова", "name": ZAKHAROVA, "source": "voice"}}),
        ]
        for label, cfg, voices, profiles in cases:
            with self.subTest(label):
                rt = _runtime(**cfg)
                rt.voices = voices
                rt.speaker_profiles.update(profiles)
                await self.read(rt, _cluster_turn(text), _intro(ZAKHAROVA, "МИД России", f"{ZAKHAROVA}, МИД России"))
                self.assertEqual(self.speakers(rt), [])
                ins = self.insight(rt)
                self.assertEqual((ins["introduced_name"], ins["introduced_org"], ins["introduced_quote"]), (None, None, None))
        rt = _runtime()
        await self.read(rt, _cluster_turn("Mr Speaker. A question."), _intro("Mr Speaker", None, "Mr Speaker"))
        self.assertEqual(self.speakers(rt), [])

    async def test_previous_turns_are_only_those_before_this_one(self):
        rt = _runtime()
        before = {"id": "t_0001", "speaker": "Alice", "speaker_key": "alice", "side": "government", "text": "a"}
        turn = {"id": "t_0002", "speaker": "Alice", "speaker_key": "alice", "side": "government", "text": "b"}
        later = {"id": "t_0003", "speaker": "Alice", "speaker_key": "alice", "side": "government", "text": "c"}
        rt.turns = [before, turn, later]
        rt.reader.read = AsyncMock(return_value=_reading())
        await rt.read(turn)
        self.assertEqual([t["id"] for t in rt.reader.read.call_args.args[1]], ["t_0001"])
        self.assertEqual([t["id"] for t in rt.reader.read.call_args.args[2]], ["t_0001"])
        self.assertEqual(rt.reader.read.call_args.kwargs, {"extract_intro": False})

    async def test_persists_through_resume_and_live_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub = Hub(Path(tmp) / "hub.jsonl")
            self.addCleanup(hub._log.close)
            with patch.object(server, "hub", hub):
                rt = server.Runtime(SessionConfig(**_base_kwargs(id="2026-12-01-intro", uk_commons=False)), AsyncMock())
                turn = {**_cluster_turn(self.INTRO_TEXT), "session": rt.cfg.id, "type": "turn", "t_start": 10.0,
                        "t_end": 15.0, "pass": 1}
                hub.publish([turn])
                rt.turns = [turn]
                rt.reader.read = AsyncMock(return_value=_intro("Иван Петров", "РИА Новости", "Иван Петров, РИА Новости"))
                await rt.read(turn)

                again = server.Runtime(rt.cfg, AsyncMock())
                again.publish = MagicMock()
                again.resume()
                self.assertEqual(again.speaker_profiles["cluster:speaker_1"]["name"], "Иван Петров")
                self.assertIn("cluster:speaker_1", again.profiled)
                follow = {**turn, "id": "t_0003", "t_start": 20.0}
                again.turns.append(follow)
                again.reader.read = AsyncMock(return_value=_reading())
                await again.read(follow)
                self.assertEqual(again.reader.read.call_args.args[0]["speaker"], "Иван Петров")
                self.assertEqual(again.reader.read.call_args.kwargs, {"extract_intro": False})
                self.assertEqual(again.reader.positions, {})

                with patch.object(server, "known", lambda session: True):
                    body = TestClient(server.api).get("/live/state", params={"session": rt.cfg.id}).json()
                speaker = next(s for s in body["speakers"] if s["id"] == "cluster:speaker_1")
                self.assertEqual((speaker["name"], speaker["party"], speaker["source"]),
                                 ("Иван Петров", "РИА Новости", "self_intro"))
                self.assertEqual(body["turns"][0]["speaker"], "Unidentified speaker")
                self.assertEqual(body["insights"][0]["introduced_name"], "Иван Петров")


# ------------------------------------------------------------------ recorded video: speaker photos and chyrons
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0fake-jpeg").decode()
FRAMES = [JPEG, JPEG, JPEG]
ZAKHAROVA_JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0zakharova").decode()
OWN_JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0own").decode()


def _vision_reply(**out):
    payload = {"reasoning": "r", "matches_excluded": False, "mouth_moving": True, "speaking_visible": True,
               "speaker": {"x": 500, "y": 300, "face_height": 200, "photo_quality": 0.8}, **out}
    message = MagicMock(content=json.dumps(payload))
    return MagicMock(choices=[MagicMock(message=message)])


class VideoVisionTests(unittest.IsolatedAsyncioTestCase):
    def test_video_model_default_and_override(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("DESPATCH_VIDEO_VISION_MODEL", None)
            self.assertEqual(camera.video_model(), "mistral-medium-latest")
            self.assertEqual(camera.DEFAULT_VIDEO_MODEL, "mistral-medium-latest")
        with patch.dict("os.environ", {"DESPATCH_VIDEO_VISION_MODEL": "pixtral-large-latest"}):
            self.assertEqual(camera.video_model(), "pixtral-large-latest")
        self.assertEqual(camera.MODEL, os.getenv("DESPATCH_VISION_MODEL", "mistral-medium-latest"))
        self.assertEqual(camera.CHYRON_MIN_CONFIDENCE, 0.8)

    async def locate(self, reply, frames=FRAMES, **kwargs):
        fake = MagicMock()
        fake.chat.complete_async = AsyncMock(return_value=reply)
        with patch.object(camera, "_client", fake):
            out = await camera.locate_video(frames, **kwargs)
        return out, fake.chat.complete_async.call_args.kwargs

    async def test_visible_speaker_with_chyron(self):
        reply = _vision_reply(speaker={"x": 1200, "y": 250, "face_height": 900, "photo_quality": 0.734},
                              chyron={"name": "  Anna  Smith ", "role": "Reuters correspondent", "org": "Reuters",
                                      "confidence": 0.917})
        with patch.dict("os.environ", {"DESPATCH_VIDEO_VISION_MODEL": "test-vision"}):
            out, call = await self.locate(reply, who="Anna Smith")
        self.assertTrue(out["speaking_visible"])
        self.assertEqual(out["seat"], {"x": 1.0, "y": 0.25, "h": 0.65})
        self.assertEqual(out["photo_quality"], 0.73)
        self.assertEqual(out["chyron"], {"name": "Anna Smith", "role": "Reuters correspondent", "org": "Reuters",
                                         "confidence": 0.92})
        self.assertEqual(out["model"], "test-vision")
        self.assertEqual((call["model"], call["temperature"], call["max_tokens"]), ("test-vision", 0, 900))
        content = call["messages"][0]["content"]
        self.assertEqual(len([c for c in content if c["type"] == "image_url"]), 3)
        self.assertIn("Anna Smith", content[0]["text"])
        self.assertIn("speaking_visible", content[0]["text"])
        out, call = await self.locate(reply, model="explicit-model")
        self.assertEqual((out["model"], call["model"]), ("explicit-model", "explicit-model"))

    async def test_off_camera_reaction_and_tiny_faces_have_no_seat(self):
        cases = [
            ("voiceover", {"speaking_visible": False, "speaker": {"x": 0, "y": 0, "face_height": 0, "photo_quality": 0}}),
            ("reaction shot", {"speaking_visible": False}),
            ("tiny wide-shot face", {"speaking_visible": True,
                                     "speaker": {"x": 500, "y": 500, "face_height": 30, "photo_quality": 0.3}}),
        ]
        for label, reply in cases:
            with self.subTest(label):
                out, _ = await self.locate(_vision_reply(**reply))
                self.assertFalse(out["speaking_visible"])
                self.assertIsNone(out["seat"])
                self.assertIsNone(out["best_frame"])
                self.assertIsNone(out["chyron"])
        out, _ = await self.locate(_vision_reply(speaking_visible=False, chyron={"name": "Anna Smith", "confidence": 0.9}))
        self.assertEqual(out["chyron"]["name"], "Anna Smith", "a chyron is read whether or not the face is visible")

    async def test_best_frame_is_the_forward_looking_frame_as_a_0_based_index(self):
        out, call = await self.locate(_vision_reply(best_frame=2))
        self.assertEqual(out["best_frame"], 1, "the model's 1-based frame 2 is frames[1]")
        self.assertEqual(out["seat"], {"x": 0.5, "y": 0.3, "h": 0.2})
        prompt = call["messages"][0]["content"][0]["text"]
        self.assertIn("best_frame", prompt)
        self.assertIn("(1 to 3)", prompt)
        self.assertIn("LOOKING FORWARD", prompt)
        self.assertIn("look down at notes or papers", prompt)
        self.assertIn("in THAT best_frame", prompt)
        out, _ = await self.locate(_vision_reply(best_frame=1))
        self.assertEqual(out["best_frame"], 0)
        out, _ = await self.locate(_vision_reply())
        self.assertEqual(out["best_frame"], 2, "no best_frame: the last frame, as before")
        # a frame the browser did not send is clamped to the frames there are
        out, _ = await self.locate(_vision_reply(best_frame=3), frames=[JPEG])
        self.assertEqual(out["best_frame"], 0)
        out, _ = await self.locate(_vision_reply(best_frame=3), frames=[JPEG, JPEG])
        self.assertEqual(out["best_frame"], 1)
        # nobody to photograph: no frame either
        out, _ = await self.locate(_vision_reply(speaking_visible=False, best_frame=1))
        self.assertIsNone(out["best_frame"])
        out, _ = await self.locate(_vision_reply(best_frame=2, speaker={"x": 500, "y": 500, "face_height": 40,
                                                                        "photo_quality": 0.9}))
        self.assertIsNone(out["best_frame"], "a face under 5% of the frame")

    async def test_an_excluded_face_or_a_still_mouth_is_never_photographed(self):
        # the model says speaking_visible with a big face, but its own flags contradict it: Python has the last word
        for label, flags in (("matches an excluded speaker", {"matches_excluded": True}),
                             ("lips still while an off-camera voice speaks", {"mouth_moving": False})):
            with self.subTest(label):
                out, _ = await self.locate(_vision_reply(best_frame=2, **flags))
                self.assertFalse(out["speaking_visible"])
                self.assertIsNone(out["seat"])
                self.assertIsNone(out["best_frame"])
                self.assertEqual(out["matches_excluded"], flags.get("matches_excluded", False))
                self.assertEqual(out["mouth_moving"], flags.get("mouth_moving", True))
        out, call = await self.locate(_vision_reply(best_frame=2))
        self.assertTrue(out["speaking_visible"])
        self.assertEqual((out["matches_excluded"], out["mouth_moving"]), (False, True))
        prompt = call["messages"][0]["content"][0]["text"]
        self.assertIn("matches_excluded", prompt)
        self.assertIn("mouth_moving", prompt)
        schema = camera.VideoLocated.model_json_schema()
        self.assertTrue({"matches_excluded", "mouth_moving"} <= set(schema["required"]))
        fields = list(camera.VideoLocated.model_fields)
        self.assertEqual(fields[:4], ["reasoning", "matches_excluded", "mouth_moving", "speaking_visible"])

    def test_clean_chyron_rejects_junk(self):
        for name in ("LIVE", "Breaking", "BREAKING NEWS", "DIRECTO", "ПРЯМОЙ ЭФИР", "直播", "REPLAY", "Archive",
                     "https://example.com", "www.bbc.co.uk", "news.example.org", "@reuters", "A", "王", "12345",
                     "10:45", "---", "", "   ", None, "x" * 81, 42):
            with self.subTest(name=name):
                self.assertIsNone(camera.clean_chyron({"name": name, "role": "Minister", "confidence": 1}))
        self.assertIsNone(camera.clean_chyron(None))
        self.assertIsNone(camera.clean_chyron("Anna Smith"))
        self.assertEqual(camera.clean_chyron(camera.Chyron(name="王明", org="新华社", role="https://x.cn", confidence=0.8)),
                         {"name": "王明", "role": None, "org": "新华社", "confidence": 0.8})
        self.assertEqual(camera.clean_chyron({"name": "Иван Петров", "org": "Иван Петров", "confidence": "bad"}),
                         {"name": "Иван Петров", "role": None, "org": None, "confidence": 0.0})


    async def test_excluded_portraits_come_before_the_live_frames(self):
        portrait = b"\xff\xd8\xff\xe0zakharova"
        out, call = await self.locate(_vision_reply(), exclude=[("Мария Захарова", portrait)])
        self.assertTrue(out["speaking_visible"])
        content = call["messages"][0]["content"]
        self.assertIn("REFERENCE PHOTOS of excluded speakers", content[0]["text"])
        self.assertEqual(content[1], {"type": "text", "text": "EXCLUDED SPEAKER (NOT speaking right now): Мария Захарова"})
        self.assertEqual(content[2], {"type": "image_url", "image_url": camera.as_data_url(portrait)})
        self.assertEqual(content[3], {"type": "text", "text": "LIVE VIDEO FRAMES (3 consecutive frames, ~0.45s apart):"})
        self.assertEqual(content[4:], [{"type": "image_url", "image_url": f} for f in FRAMES])
        # at most four reference photos
        out, call = await self.locate(_vision_reply(), exclude=[(f"P{i}", portrait) for i in range(6)])
        labels = [c["text"] for c in call["messages"][0]["content"] if c["type"] == "text" and "EXCLUDED" in c["text"]]
        self.assertEqual(len(labels), 4)
        # without exclusions: one prompt and the frames, as before
        for exclude in (None, []):
            out, call = await self.locate(_vision_reply(), exclude=exclude)
            content = call["messages"][0]["content"]
            self.assertEqual([c["type"] for c in content], ["text", "image_url", "image_url", "image_url"])
            self.assertNotIn("REFERENCE PHOTOS", content[0]["text"])

    def test_prompt_has_no_podium_loophole(self):
        prompt = camera.VIDEO_PROMPT
        self.assertNotIn("or they are talking at a podium", prompt)
        self.assertNotIn("solo close-up / medium shot of them", prompt)
        self.assertIn("ACTIVELY SPEAKING ACROSS THE CONSECUTIVE FRAMES", prompt)
        self.assertIn("off-camera journalist", prompt)

    async def test_content_chunks_are_unwrapped(self):
        payload = json.dumps({"reasoning": "r", "matches_excluded": False, "mouth_moving": True,
                              "speaking_visible": True, "speaker": {"x": 500, "y": 300, "face_height": 200, "photo_quality": 0.8}})
        chunks = [{"type": "thinking", "thinking": [{"type": "text", "text": "hmm"}]},
                  MagicMock(type="text", text=payload[:20]), {"type": "text", "text": payload[20:]}]
        self.assertEqual(camera._extract_text(chunks), payload)
        self.assertEqual(camera._extract_text(payload), payload)
        for empty in ("", "  ", [], [{"type": "thinking", "thinking": "x"}], None):
            with self.subTest(empty=empty), self.assertRaises(ValueError):
                camera._extract_text(empty)
        reply = MagicMock(choices=[MagicMock(message=MagicMock(content=chunks))])
        out, _ = await self.locate(reply)
        self.assertEqual(out["seat"], {"x": 0.5, "y": 0.3, "h": 0.2})


class VideoEndpointTests(unittest.IsolatedAsyncioTestCase):
    SID = "2026-12-01-video"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.faces = Path(tmp.name)
        for p in (patch.object(server, "FACES_DIR", self.faces),
                  patch.object(server, "known", lambda session: session == self.SID),
                  patch.dict("os.environ", {"MISTRAL_API_KEY": "x", "DESPATCH_VIDEO_VISION": "1"})):
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(server.api)

    def sitting(self, **cfg):
        rt = _runtime(id=self.SID, **cfg)
        server.runtimes[self.SID] = rt
        self.addCleanup(server.runtimes.pop, self.SID, None)
        return rt

    def photo(self, speaker, jpeg=JPEG, session=None):
        return self.client.post("/live/camera/photo", json={"session": session or self.SID, "speaker": speaker, "jpeg": jpeg})

    def test_recorded_video_photo_for_named_and_cluster_speakers(self):
        rt = self.sitting()
        for speaker, key, filename in (("Иван Петров", "иванпетров", "иванпетров"), ("王明", "王明", "王明"),
                                       ("cluster:speaker_1", "cluster:speaker_1", "cluster_speaker_1")):
            with self.subTest(speaker):
                res = self.photo(speaker)
                self.assertEqual(res.status_code, 200, res.text)
                body = res.json()
                self.assertEqual(body["speaker"], key)
                self.assertNotIn("kept_existing", body)
                self.assertTrue(body["photo"].startswith(f"/faces/{self.SID}/"))
                self.assertNotIn(":", body["photo"].split("?")[0])
                self.assertTrue((self.faces / self.SID / f"{filename}.jpg").exists())
                self.assertEqual((self.faces / self.SID / f"{filename}.jpg").read_bytes(), b"\xff\xd8\xff\xe0fake-jpeg")
                event = rt.published[-1]
                self.assertEqual(event, {"type": "speaker", "id": key, "photo": body["photo"], "photo_source": "video"})
                self.assertEqual(rt.speaker_profiles[key]["photo_source"], "video")
                self.assertNotIn(key, rt.profiled, "a photo never stops the full profile lookup")
        self.assertEqual(sorted(p.name for p in (self.faces / self.SID).iterdir()),
                         sorted(["иванпетров.jpg", "王明.jpg", "cluster_speaker_1.jpg"]))

    def test_rejects_bad_requests(self):
        rt = self.sitting()
        self.assertEqual(self.photo("Anna", session="nope").status_code, 404)
        for speaker in ("unknown", "Unknown", "", None, "cluster:", "cluster:../", "!!!"):
            with self.subTest(speaker=speaker):
                self.assertEqual(self.photo(speaker).status_code, 400)
        for jpeg in ("data:image/png;base64,AAAA", "data:image/jpeg;base64,not base64!!", "data:image/jpeg;base64,",
                     "data:image/jpeg;base64," + base64.b64encode(b"x" * (512 * 1024 + 1)).decode(), None, 7):
            with self.subTest(jpeg=str(jpeg)[:40]):
                self.assertEqual(self.photo("Anna Smith", jpeg=jpeg).status_code, 400)
        self.assertEqual(rt.published, [])
        self.assertFalse((self.faces / self.SID).exists())

    def test_official_portraits_are_kept(self):
        rt = self.sitting(portraits={"Pedro Sánchez": "/portraits/sanchez.jpg"})
        official = {"id": "janedoe", "name": "Jane Doe", "member_id": 7, "photo": "https://members/7/thumbnail"}
        rt.speaker_profiles["janedoe"] = dict(official)
        rt.speaker_profiles["press"] = {"name": "Press", "photo": "/x.jpg", "photo_source": "official"}
        for speaker, photo in (("Jane Doe", "https://members/7/thumbnail"), ("Pedro Sánchez", "/portraits/sanchez.jpg"),
                               ("press", "/x.jpg")):
            with self.subTest(speaker):
                res = self.photo(speaker)
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(res.json()["photo"], photo)
                self.assertTrue(res.json()["kept_existing"])
        self.assertEqual(rt.published, [])
        self.assertEqual(rt.speaker_profiles["janedoe"], official)
        self.assertFalse((self.faces / self.SID).exists())
        # an earlier crop from the video is not official: a better one may replace it
        rt.speaker_profiles["annasmith"] = {"photo": "/faces/old.jpg", "photo_source": "video"}
        self.assertNotIn("kept_existing", self.photo("Anna Smith").json())

    def test_mic_debates_still_use_the_webcam_source(self):
        rt = self.sitting(mic=True)
        rt.speaker_profiles["alice"] = {"name": "Alice", "member_id": 1, "photo": "/x.jpg"}
        res = self.photo("Alice")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(rt.published[-1]["photo_source"], "camera")
        self.assertTrue((self.faces / self.SID / "alice.jpg").exists())

    def locate(self, speaker, found=None, name=None, frames=FRAMES, session=None):
        found = found or {"speaking_visible": True, "seat": {"x": 0.5, "y": 0.3, "h": 0.2}, "photo_quality": 0.8,
                          "chyron": None, "reasoning": "r", "model": "m", "seconds": 0.1}
        mock = AsyncMock(return_value=found)
        with patch.object(camera, "locate_video", mock):
            res = self.client.post("/live/video/locate", json={"session": session or self.SID, "speaker": speaker,
                                                                "name": name, "frames": frames})
        return res, mock

    @staticmethod
    def found(name="Anna Smith", confidence=0.92, role="Correspondent", org="Reuters"):
        return {"speaking_visible": True, "seat": {"x": 0.5, "y": 0.3, "h": 0.2}, "photo_quality": 0.8,
                "chyron": {"name": name, "role": role, "org": org, "confidence": confidence}, "reasoning": "r",
                "model": "mistral-medium-latest", "seconds": 0.1}

    def test_a_confident_chyron_names_an_anonymous_voice(self):
        rt = self.sitting()
        self.assertEqual(self.photo("cluster:speaker_1").status_code, 200)     # photo-only profile: no name yet
        res, mock = self.locate("cluster:speaker_1", self.found(), name="Unidentified speaker")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["chyron_applied"])
        self.assertEqual(body["speaker"], "cluster:speaker_1")
        self.assertEqual(body["seat"], {"x": 0.5, "y": 0.3, "h": 0.2})
        self.assertEqual(mock.call_args.args[0], FRAMES)
        self.assertIsNone(mock.call_args.kwargs["who"], "an anonymous voice has no name to suggest")
        self.assertEqual(rt.published[-1], {"type": "speaker", "id": "cluster:speaker_1", "name": "Anna Smith",
                                            "kind": "member", "source": "chyron", "role": "Correspondent",
                                            "party": "Reuters"})
        profile = rt.speaker_profiles["cluster:speaker_1"]
        self.assertEqual((profile["name"], profile["source"], profile["photo_source"]), ("Anna Smith", "chyron", "video"))
        self.assertIn("cluster:speaker_1", rt.profiled)
        # never renamed by a later chyron
        res, _ = self.locate("cluster:speaker_1", self.found(name="Bob Jones"))
        self.assertFalse(res.json()["chyron_applied"])
        self.assertEqual(rt.speaker_profiles["cluster:speaker_1"]["name"], "Anna Smith")
        # and a later self-introduction leaves it alone too
        self.assertIsNone(rt._maybe_publish_self_intro("cluster:speaker_1", _intro("Bob Jones", None, "Bob Jones"),
                                                       _cluster_turn("Bob Jones. A question."), []))

    def test_one_frame_cannot_establish_who_is_speaking(self):
        rt = self.sitting()
        res, _ = self.locate("cluster:speaker_1", self.found(), frames=FRAMES[:1])
        self.assertFalse(res.json()["chyron_applied"])
        self.assertEqual(rt.published, [])

    def test_chyron_safety(self):
        cases = [
            ("reaction shot with caption", "cluster:speaker_1", {**self.found(), "speaking_visible": False}, {}, {}),
            ("low confidence", "cluster:speaker_1", self.found(confidence=0.79), {}, {}),
            ("junk name", "cluster:speaker_1", self.found(name="LIVE"), {}, {}),
            ("enrolled voice", "мариязахарова", self.found(name="Мария Захарова"), {ZAKHAROVA: "x.wav"}, {}),
            ("official speaker", "janedoe", self.found(name="Someone Else"), {},
             {"janedoe": {"name": "Jane Doe", "source": "annunciator"}}),
            ("self_intro cluster", "cluster:speaker_1", self.found(), {},
             {"cluster:speaker_1": {"name": "Иван Петров", "source": "self_intro"}}),
            ("unnamed self_intro source", "cluster:speaker_1", self.found(), {},
             {"cluster:speaker_1": {"source": "self_intro"}}),
            ("broadcast cue", "cluster:speaker_1", self.found(), {}, {"cluster:speaker_1": {"source": "broadcast_cue"}}),
            ("known name, enrolled", "cluster:speaker_2", self.found(name=ZAKHAROVA), {ZAKHAROVA: "x.wav"}, {}),
            ("known name, profiled", "cluster:speaker_2", self.found(name="Jane Doe"), {},
             {"janedoe": {"name": "Jane Doe", "source": "annunciator"}}),
        ]
        for label, speaker, found, voices, profiles in cases:
            with self.subTest(label):
                rt = self.sitting()
                rt.voices = voices
                rt.speaker_profiles.update({k: dict(v) for k, v in profiles.items()})
                res, mock = self.locate(speaker, found, name="Мария Захарова")
                self.assertEqual(res.status_code, 200, res.text)
                self.assertFalse(res.json()["chyron_applied"])
                self.assertEqual(rt.published, [])
                self.assertEqual(rt.speaker_profiles, profiles)
                if not speaker.startswith("cluster:"):
                    self.assertEqual(mock.call_args.kwargs["who"], "Мария Захарова")

    def test_locate_rejections_and_switch(self):
        self.sitting()
        res, mock = self.locate("cluster:speaker_1", session="nope")
        self.assertEqual(res.status_code, 404)
        for speaker, frames in (("unknown", FRAMES), ("", FRAMES), ("cluster:speaker_1", []),
                                ("cluster:speaker_1", ["not a data url", 3])):
            with self.subTest(speaker=speaker, frames=len(frames)):
                res, mock = self.locate(speaker, frames=frames)
                self.assertEqual(res.status_code, 400)
                mock.assert_not_called()
        res, mock = self.locate("cluster:speaker_1", frames=FRAMES + [JPEG, JPEG])
        self.assertEqual(len(mock.call_args.args[0]), 3)
        with patch.dict("os.environ", {"DESPATCH_VIDEO_VISION": "0"}):
            res, mock = self.locate("cluster:speaker_1")
        self.assertEqual(res.status_code, 503)
        mock.assert_not_called()
        with patch.dict("os.environ", {}, clear=False), patch.object(camera, "_client", None):
            os.environ.pop("MISTRAL_API_KEY", None)
            res, mock = self.locate("cluster:speaker_1")
        self.assertEqual(res.status_code, 503)
        server.runtimes.pop(self.SID)
        self.sitting(mic=True)
        res, mock = self.locate("alice")
        self.assertEqual(res.status_code, 400)
        mock.assert_not_called()


    def test_other_speakers_photos_are_excluded(self):
        rt = self.sitting()
        rt.speaker_profiles["cluster:speaker_3"] = {"name": None}
        self.assertEqual(self.photo("cluster:speaker_3").status_code, 200)       # an anonymous cluster: listed last
        self.assertEqual(self.photo(ZAKHAROVA, jpeg=ZAKHAROVA_JPEG).status_code, 200)
        self.assertEqual(self.photo("cluster:speaker_2", jpeg=OWN_JPEG).status_code, 200)
        rt.speaker_profiles["мариязахарова"]["name"] = ZAKHAROVA
        res, mock = self.locate("cluster:speaker_2")
        self.assertEqual(res.status_code, 200, res.text)
        exclude = mock.call_args.kwargs["exclude"]
        self.assertEqual(exclude[0], (ZAKHAROVA, b"\xff\xd8\xff\xe0zakharova"))
        self.assertEqual(exclude[1], ("cluster:speaker_3", b"\xff\xd8\xff\xe0fake-jpeg"))
        self.assertNotIn(b"\xff\xd8\xff\xe0own", [data for _, data in exclude])
        self.assertNotIn("cluster:speaker_2", [label for label, _ in exclude])
        # a saved face with no profile still counts; at most four are sent
        for i in range(4, 8):
            (self.faces / self.SID / f"cluster_speaker_{i}.jpg").write_bytes(b"\xff\xd8x" * i)
        res, mock = self.locate("cluster:speaker_2")
        exclude = mock.call_args.kwargs["exclude"]
        self.assertEqual(len(exclude), 4)
        self.assertEqual(exclude[0][0], ZAKHAROVA)

    def test_configured_portraits_are_excluded_and_nothing_means_no_exclude(self):
        self.sitting()
        res, mock = self.locate("cluster:speaker_1")
        self.assertNotIn("exclude", mock.call_args.kwargs, "nobody else yet: the call is unchanged")
        server.runtimes.pop(self.SID)
        self.sitting(portraits={"Pedro Sánchez": "/portraits/sanchez.jpg", "Bad": "/../pyproject.toml"})
        res, mock = self.locate("cluster:speaker_1")
        exclude = mock.call_args.kwargs["exclude"]
        self.assertEqual([label for label, _ in exclude], ["Pedro Sánchez"])
        self.assertEqual(exclude[0][1], (server.ROOT / "web/portraits/sanchez.jpg").read_bytes())
        res, mock = self.locate("Pedro Sánchez", name="Pedro Sánchez")
        self.assertNotIn("exclude", mock.call_args.kwargs, "never their own portrait")

    def test_a_chyron_naming_a_known_speaker_clears_the_anonymous_seat(self):
        rt = self.sitting()
        self.assertEqual(self.photo(ZAKHAROVA, jpeg=ZAKHAROVA_JPEG).status_code, 200)
        rt.speaker_profiles["мариязахарова"]["name"] = ZAKHAROVA
        res, _ = self.locate("cluster:speaker_2", {**self.found(name=ZAKHAROVA, role="Официальный представитель",
                                                                org="МИД России"), "best_frame": 1})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertFalse(body["speaking_visible"])
        self.assertIsNone(body["seat"])
        self.assertIsNone(body["best_frame"], "no frame of the known speaker is cropped for the anonymous voice")
        self.assertFalse(body["chyron_applied"])
        self.assertNotIn("cluster:speaker_2", rt.speaker_profiles)
        # an unsure chyron or a new name leaves the seat alone
        for found in (self.found(name=ZAKHAROVA, confidence=0.5), self.found(name="Алексей Иванов")):
            with self.subTest(found["chyron"]):
                res, _ = self.locate("cluster:speaker_2", found)
                self.assertTrue(res.json()["speaking_visible"])
                self.assertEqual(res.json()["seat"], {"x": 0.5, "y": 0.3, "h": 0.2})
        # a known speaker's own chyron is never a clash
        res, _ = self.locate("мариязахарова", self.found(name=ZAKHAROVA), name=ZAKHAROVA)
        self.assertTrue(res.json()["speaking_visible"])



# ------------------------------------------------------------------ PR 5: browser tab audio, file upload, URL import
class _MediaDirs:
    """A temporary _local: imported sittings and media files, patched wherever each module reads them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.imported = self.root / "_local/sessions"
        self.video_dir = self.root / "_local/video"
        self.video_dir.mkdir(parents=True)
        fresh_jobs = JobManager()
        for p in (patch.object(sessions, "IMPORTED", self.imported),
                  patch.object(sessions, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "ROOT", self.root),
                  patch.object(catalog, "VIDEO_DIR", self.video_dir),
                  # the archive, poster frames and jobs of these tests never reach the developer's _local/
                  patch.object(server, "archive", ArchiveIndex(":memory:")),
                  patch.object(server, "media_store", MediaStore(thumbs_dir=self.root / "thumbs",
                                                                 faces_dir=self.root / "faces")),
                  patch.object(server, "jobs", fresh_jobs),
                  patch.object(server.importer, "job_manager", fresh_jobs),
                  patch.dict("os.environ", {"DESPATCH_FACTCHECK": "0", "DESPATCH_TRANSLATE": "0"})):
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(server.api)

    def files(self):
        return sorted(p.name for p in self.video_dir.iterdir())


class TabAudioSessionTests(_MediaDirs, unittest.TestCase):
    def test_creates_an_open_tab_audio_sitting(self):
        res = self.client.post("/live/tab", json={"title": "  Press briefing on YouTube  ", "source_language": "ru",
                                                  "country": "intl", "question": " What next? "})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual({k: body[k] for k in ("title", "source_language", "country", "timezone", "voice_policy")},
                         {"title": "Press briefing on YouTube", "source_language": "ru", "country": "intl",
                          "timezone": "UTC", "voice_policy": "open"})
        self.assertRegex(body["session"], r"^\d{4}-\d{2}-\d{2}-tab-\d{6}$")
        cfg = sessions.all_sessions()[body["session"]]
        self.assertTrue(cfg.tab_audio)
        self.assertFalse(cfg.mic)
        self.assertFalse(cfg.uk_commons)
        self.assertTrue(cfg.imported)
        self.assertEqual((cfg.video, cfg.house, cfg.format, cfg.layout), ("", "Browser tab", "briefing", "single"))
        self.assertEqual(cfg.question, "What next?")
        self.assertEqual(cfg.effective_voice_policy, "open")
        self.assertIn("international official sources", cfg.briefing)
        self.assertNotIn("International and international", cfg.briefing)
        pub = cfg.public()
        self.assertTrue(pub["tab_audio"])
        self.assertTrue(pub["available"])
        self.assertEqual(pub["voice_policy"], "open")
        self.assertEqual(pub["feed"], "voice-only")

        second = self.client.post("/live/tab", json={"layout": "split"})
        self.assertEqual(second.status_code, 200, second.text)
        cfg2 = sessions.all_sessions()[second.json()["session"]]
        self.assertNotEqual(cfg2.id, cfg.id)      # same second: a suffix keeps both
        self.assertEqual((cfg2.title, cfg2.source_language, cfg2.country, cfg2.timezone, cfg2.format, cfg2.layout),
                         ("Live browser tab", "en", "uk", "Europe/London", "debate", "split"))

    def test_rejects_bad_settings(self):
        for body in ({"source_language": "fr"}, {"country": "fr"}, {"layout": "triple"}, {"format": "rally"}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/live/tab", json=body).status_code, 400)
        self.assertFalse(self.imported.exists() and any(self.imported.iterdir()))

    def test_tab_audio_defaults_open_but_mic_stays_closed(self):
        self.assertEqual(SessionConfig(**_base_kwargs(tab_audio=True)).effective_voice_policy, "open")
        self.assertEqual(SessionConfig(**_base_kwargs(mic=True)).effective_voice_policy, "closed")
        self.assertEqual(SessionConfig(**_base_kwargs(mic=True, tab_audio=True)).effective_voice_policy, "open")
        self.assertFalse(CAMERON.public()["tab_audio"])
        # a sitting without a video file is not available, and an empty name never counts as one
        self.assertFalse(SessionConfig(**_base_kwargs(video="")).public()["available"])

    def test_mic_debate_accepts_intl(self):
        res = self.client.post("/live/mic", json={"question": "Q", "country": "intl",
                                                  "participants": [{"name": "Ada", "side": "for"}]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["timezone"], "UTC")
        cfg = sessions.load_imported()[res.json()["session"]]
        self.assertIn("checked against international official sources", cfg.briefing)
        self.assertEqual(server.COUNTRY_SOURCE_LABELS["intl"], "International")


class UploadTests(_MediaDirs, unittest.TestCase):
    def upload(self, name, data, **form):
        return self.client.post("/live/upload", files={"file": (name, data, "application/octet-stream")}, data=form)

    def test_uploads_video_and_audio_files(self):
        for name, data, form, ext in (("Debate night.MP4", b"\x00\x00\x00\x18ftypmp42" + b"v" * 3000, {}, ".mp4"),
                                      ("radio_call.wav", b"RIFF" + b"a" * 500, {"title": "Radio call", "source_language": "es",
                                                                               "country": "intl", "layout": "split"}, ".wav")):
            with self.subTest(name=name):
                res = self.upload(name, data, **form)
                self.assertEqual(res.status_code, 200, res.text)
                body = res.json()
                self.assertEqual(body["bytes"], len(data))
                self.assertEqual(body["voice_policy"], "open")
                self.assertTrue(body["video"].startswith("/media/upload_") and body["video"].endswith(ext), body["video"])
                saved = self.video_dir / body["video"].removeprefix("/media/")
                self.assertEqual(saved.read_bytes(), data)
                cfg = sessions.all_sessions()[body["session"]]
                self.assertIn("-upload-", cfg.id)
                self.assertEqual(cfg.video, saved.name)
                self.assertEqual(cfg.house, "Uploaded media")
                self.assertFalse(cfg.uk_commons or cfg.mic or cfg.tab_audio)
                self.assertTrue(cfg.imported)
                pub = cfg.public()
                self.assertTrue(pub["available"])
                self.assertEqual(pub["voice_policy"], "open")
        cfgs = {c.title: c for c in sessions.load_imported().values()}
        self.assertEqual(set(cfgs), {"Debate night", "Radio call"})
        self.assertEqual((cfgs["Debate night"].format, cfgs["Debate night"].layout, cfgs["Debate night"].country), ("briefing", "single", "uk"))
        self.assertEqual((cfgs["Radio call"].format, cfgs["Radio call"].layout, cfgs["Radio call"].country,
                          cfgs["Radio call"].timezone, cfgs["Radio call"].source_language), ("debate", "split", "intl", "UTC", "es"))
        self.assertFalse([n for n in self.files() if n.startswith(".")], "no temporary file is left behind")

    def test_rejects_bad_uploads_without_leaving_files(self):
        self.assertEqual(self.upload("notes.txt", b"hello").status_code, 400)
        self.assertEqual(self.upload("noext", b"hello").status_code, 400)
        empty = self.upload("empty.mp3", b"")
        self.assertEqual(empty.status_code, 400)
        self.assertEqual(empty.json()["error"], "Uploaded file is empty.")
        self.assertEqual(self.upload("a.mp3", b"x", source_language="fr").status_code, 400)
        self.assertEqual(self.upload("a.mp3", b"x", country="fr").status_code, 400)
        self.assertEqual(self.upload("a.mp3", b"x", layout="triple").status_code, 400)
        with patch.dict("os.environ", {"DESPATCH_MAX_UPLOAD_MB": "1"}):
            self.assertEqual(server.max_upload_bytes(), 1024 * 1024)
            big = self.upload("big.webm", b"z" * (3 * 1024 * 1024))
            self.assertEqual(big.status_code, 413)
            self.assertEqual(big.json()["error"], "File is too large.")
        self.assertEqual(self.files(), [])
        self.assertEqual(sessions.load_imported(), {})

    def test_oversized_stream_is_cut_even_without_content_length(self):
        with patch.object(server, "max_upload_bytes", lambda: 10), patch.object(server, "UPLOAD_CHUNK", 4):
            res = self.upload("clip.ogg", b"o" * 11)
            self.assertEqual(res.status_code, 413)
            self.assertEqual(self.files(), [])
            res = self.upload("clip.ogg", b"o" * 10)
            self.assertEqual(res.status_code, 200, res.text)

    def test_other_containers_are_converted_to_mp4(self):
        calls = []

        async def convert(source, target, audio_only):
            calls.append((source.read_bytes(), target.name, audio_only))
            target.write_bytes(b"mp4")
            return True
        with patch.object(server, "_ffmpeg_to_mp4", convert):
            res = self.upload("Talk.mkv", b"matroska")
            self.assertEqual(res.status_code, 200, res.text)
            self.assertTrue(res.json()["video"].endswith(".mp4"))
            res2 = self.upload("song.FLAC", b"flac")
            self.assertEqual(res2.status_code, 200, res2.text)
        self.assertEqual([(c[0], c[2]) for c in calls], [(b"matroska", False), (b"flac", True)])
        self.assertEqual(len(self.files()), 2)
        self.assertTrue(all(n.startswith("upload_") and n.endswith(".mp4") for n in self.files()))

        async def fail(source, target, audio_only):
            target.write_bytes(b"half")
            return False
        with patch.object(server, "_ffmpeg_to_mp4", fail):
            res = self.upload("broken.mov", b"moov")
        self.assertEqual(res.status_code, 400)
        self.assertIn("convert", res.json()["error"])
        self.assertEqual(len(self.files()), 2, "the failed conversion leaves nothing behind")


class ImportUrlValidationTests(unittest.TestCase):
    def test_accepts_public_urls(self):
        for url in ("https://www.youtube.com/watch?v=abc", "  http://example.com/video.mp4  ", "https://8.8.8.8/live"):
            self.assertEqual(catalog.validate_import_url(url), url.strip())

    def test_rejects_unsafe_urls(self):
        for url in ("", "file:///etc/passwd", "ftp://example.com/x", "-o/tmp/x", "--exec=rm", "https://localhost/",
                    "http://LOCALHOST.:8080/", "http://api.localhost/", "http://printer.local/", "http://db.internal/",
                    "http://metadata.google.internal/computeMetadata/v1/", "http://127.0.0.1/", "http://127.1.2.3:9/",
                    "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/", "http://172.16.5.4/",
                    "http://172.31.255.255/", "http://192.168.1.1/", "http://0.0.0.0/", "http://[::1]/", "http://[fc00::1]/",
                    "http://[fd12:3456::1]/", "http://[fe80::1]/", "http://[::ffff:127.0.0.1]/", "http://2130706433/",
                    "http://0x7f.0.0.1/", "http://224.0.0.1/", "http://intranet/", "https://"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                catalog.validate_import_url(url)

    def test_classifies_blocked_downloads(self):
        for output in ("ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies-from-browser",
                       "ERROR: [youtube] abc: Sign in to confirm you're not a bot",
                       "ERROR: unable to download video data: HTTP Error 403: Forbidden",
                       "ERROR: HTTP Error 429: Too Many Requests",
                       "ERROR: [instagram] x: Requested content is not available, rate-limit reached or login required. Use --cookies",
                       "ERROR: [vimeo] 1: This video is DRM protected",
                       "ERROR: The uploader has not made this video available in your country"):
            with self.subTest(output=output[:40]):
                code, message, hint = catalog.classify_import_error(output)
                self.assertEqual(code, "blocked")
                self.assertIn("blocked", message)
                self.assertIn("Listen to a browser tab", hint)
                self.assertIn("Upload an audio or video file", hint)
        code, message, hint = catalog.classify_import_error("[generic] x: Downloading webpage\nERROR: Unsupported URL: https://example.com/x\n")
        self.assertEqual(code, "failed")
        self.assertEqual(message, "The download failed: Unsupported URL: https://example.com/x")
        self.assertIn("Listen to a browser tab", hint)
        self.assertIn("Upload an audio or video file", hint)
        self.assertEqual(catalog.classify_import_error("")[0:2], ("failed", "The download failed."))

    def test_yt_dlp_binary_lookup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(catalog, "ROOT", Path(tmp)):
            with patch.object(catalog.shutil, "which", lambda name: "/usr/bin/yt-dlp"):
                self.assertEqual(catalog._yt_dlp_bin(), "/usr/bin/yt-dlp")
            with patch.object(catalog.shutil, "which", lambda name: None), self.assertRaises(RuntimeError):
                catalog._yt_dlp_bin()
            (Path(tmp) / ".venv/bin").mkdir(parents=True)
            (Path(tmp) / ".venv/bin/yt-dlp").write_text("")
            self.assertEqual(catalog._yt_dlp_bin(), str(Path(tmp) / ".venv/bin/yt-dlp"))


class _FakeYtDlp:
    """Stands in for the yt-dlp process: prints `lines`, writes the -o file (or a partial one) and exits."""

    def __init__(self, lines, code=0, write=True, partial=False, raw=None, chunk=None):
        self.lines, self.code, self.write, self.partial = lines, code, write, partial
        self.raw, self.chunk = raw, chunk      # raw: exact bytes printed (e.g. ffmpeg's \r progress)
        self.cmds = []
        self.progress = []                     # job progress seen while the output streams

    async def __call__(self, *cmd, **kwargs):
        self.cmds.append(cmd)
        out = Path(cmd[cmd.index("-o") + 1])
        if self.write:
            out.write_bytes(b"merged-mp4")
            (out.parent / (out.stem + ".f137.mp4")).write_bytes(b"leftover")
        if self.partial:
            (out.parent / (out.name + ".part")).write_bytes(b"half")
        data = self.raw if self.raw is not None else b"".join((line + "\n").encode() for line in self.lines)
        size = self.chunk or max(1, len(data))
        chunks = [data[i:i + size] for i in range(0, len(data), size)]

        class Stdout:
            async def read(self, n=-1):
                return chunks.pop(0) if chunks else b""

        class Proc:
            returncode = self.code
            stdout = Stdout()

            async def wait(self):
                return self.returncode
        return Proc()


class ImportUrlEndpointTests(_MediaDirs, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for p in (patch.object(catalog, "_yt_dlp_bin", lambda: "yt-dlp"),
                  patch.object(catalog, "_ffmpeg_on_path", lambda: None),
                  patch.object(server, "importer", catalog.Importer(server.jobs))):
            p.start()
            self.addCleanup(p.stop)

    def run_import(self, fake, **body):
        import time as _time
        with patch.object(catalog.asyncio, "create_subprocess_exec", fake), TestClient(server.api) as client:
            res = client.post("/live/catalog/import-url", json=body)
            self.assertEqual(res.status_code, 200, res.text)
            job = res.json()
            self.assertEqual((job["state"], job["error_code"], job["fallback_hint"]), ("queued", None, None))
            for _ in range(100):
                polled = client.get("/live/catalog/job", params={"id": job["id"]}).json()
                if polled["state"] not in ("queued", "running", "downloading"):
                    return polled
                _time.sleep(0.02)
        self.fail("the import never finished")

    def test_rejects_unsafe_or_invalid_requests(self):
        for body in ({"url": "http://169.254.169.254/latest"}, {"url": "file:///etc/passwd"}, {"url": "-x"}, {},
                     {"url": "https://example.com/v", "source_language": "fr"},
                     {"url": "https://example.com/v", "country": "fr"},
                     {"url": "https://example.com/v", "layout": "triple"},
                     {"url": "https://example.com/v", "minutes": "lots"}):
            with self.subTest(body=body):
                res = self.client.post("/live/catalog/import-url", json=body)
                self.assertEqual(res.status_code, 400)
                self.assertTrue(res.json()["error"])
        self.assertEqual(server.jobs.list_jobs(), [])

    def test_url_cutoff_is_validated_before_download_and_saved(self):
        url = "https://www.youtube.com/watch?v=abc"
        res = self.client.post("/live/catalog/import-url", json={"url": url, "as_of": "2019-02-30"})
        self.assertEqual(res.status_code, 400)
        self.assertFalse(server.jobs.list_jobs())
        job = self.run_import(_FakeYtDlp([]), url=url, as_of="2019-01-15")
        self.assertEqual(sessions.all_sessions()[job["session"]].as_of, "2019-01-15")

    def test_success_saves_an_open_sitting(self):
        fake = _FakeYtDlp(["[youtube] abc: Downloading webpage", "[download]  42.0% of 10MiB",
                           "DESPATCH_TITLE:Minister answers questions"])
        job = self.run_import(fake, url="https://www.youtube.com/watch?v=abc", source_language="es", country="intl",
                              minutes=500)
        self.assertEqual(job["state"], "ready", job)
        self.assertEqual(job["progress"], 1.0)
        cmd = fake.cmds[0]
        self.assertEqual(cmd[-2:], ("--", "https://www.youtube.com/watch?v=abc"))
        self.assertIn("--no-playlist", cmd)
        self.assertEqual(cmd[cmd.index("--download-sections") + 1], "*00:00:00-05:00:00", "capped at 300 minutes")
        self.assertEqual(cmd[cmd.index("--max-filesize") + 1], "250M")
        self.assertIn("--no-quiet", cmd, "--print implies --quiet, which would silence ffmpeg's progress")
        self.assertEqual(cmd[cmd.index("-f") + 1], "bv*[height<=576]+ba/b[height<=576]/bv*+ba/b")
        cfg = sessions.all_sessions()[job["session"]]
        self.assertEqual(cfg.title, "Minister answers questions")
        self.assertEqual(cfg.house, "www.youtube.com")
        self.assertEqual((cfg.source_language, cfg.country, cfg.timezone, cfg.layout, cfg.format),
                         ("es", "intl", "UTC", "single", "briefing"))
        self.assertFalse(cfg.uk_commons or cfg.mic or cfg.tab_audio)
        self.assertTrue(cfg.imported)
        self.assertEqual(cfg.voice_policy, "open")
        self.assertEqual(cfg.public()["voice_policy"], "open")
        self.assertTrue(cfg.public()["available"])
        self.assertEqual(self.files(), [cfg.video])

    def test_window_defaults_to_30_minutes_and_takes_a_start_or_the_whole_recording(self):
        cases = (({}, "*00:00:00-00:30:00"),
                 ({"minutes": 60, "start_minute": 13}, "*00:13:00-01:13:00"),
                 ({"minutes": "all"}, "*00:00:00-05:00:00"),
                 ({"minutes": None, "start_minute": 90}, "*01:30:00-06:30:00"))
        for extra, section in cases:
            with self.subTest(extra=extra):
                fake = _FakeYtDlp(["DESPATCH_TITLE:Clip"])
                job = self.run_import(fake, url="https://rutube.ru/video/abc/", **extra)
                self.assertEqual(job["state"], "ready", job)
                self.assertEqual(self.section(fake), section)
        with patch.dict(os.environ, {"DESPATCH_MAX_IMPORT_MINUTES": "480"}):
            fake = _FakeYtDlp(["DESPATCH_TITLE:Clip"])
            self.run_import(fake, url="https://rutube.ru/video/abc/", minutes="all")
            self.assertEqual(self.section(fake), "*00:00:00-08:00:00")

    @staticmethod
    def section(fake):
        """The --download-sections of the yt-dlp call (an earlier sitting's ffmpeg work may also reach the fake)."""
        cmd = next(c for c in fake.cmds if c[0] == "yt-dlp")
        return cmd[cmd.index("--download-sections") + 1]

    def test_rejects_a_bad_start(self):
        for start in ("soon", float("inf"), float("nan")):
            with self.subTest(start=start):
                with self.assertRaises(ValueError):
                    server.importer.start_url("https://rutube.ru/video/abc/", start_minute=start)

    def test_ffmpeg_progress_counts_against_the_recordings_real_length(self):
        """ffmpeg ends its progress lines with \r, not \n; a 4-hour recording imported whole is measured
        against its own duration, not the 300-minute cap, and a Cyrillic title split across reads survives."""
        title = "Итоги года с Владимиром Путиным"
        raw = (b"[rutube] abc: Downloading m3u8 information\nDESPATCH_DURATION:14400.0\n"
               b"size=   10kB time=00:00:01.00 bitrate=N/A\rsize= 9000kB time=01:00:00.00 bitrate=N/A\r"
               b"size=18000kB time=02:00:00.00 bitrate=N/A\r" + f"DESPATCH_TITLE:{title}\n".encode())
        fake = _FakeYtDlp([], raw=raw, chunk=7)
        seen = []
        real_notify = catalog.Importer._notify

        def spy(importer, job, force=True):
            seen.append(job["progress"])
            return real_notify(importer, job, force=force)
        with patch.object(catalog.Importer, "_notify", spy):
            job = self.run_import(fake, url="https://rutube.ru/video/abc/", minutes="all")
        self.assertEqual(job["state"], "ready", job)
        self.assertIn(0.5, seen, "two hours of a four-hour recording is half done")
        self.assertEqual(sessions.all_sessions()[job["session"]].title, title)

    def test_blocked_download_fails_with_fallback_and_cleans_up(self):
        fake = _FakeYtDlp(["[youtube] abc: Downloading webpage",
                           "ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies-from-browser"],
                          code=1, write=False, partial=True)
        job = self.run_import(fake, url="https://youtu.be/abc", title="My clip", layout="split")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["error_code"], "blocked")
        self.assertIn("blocked", job["message"])
        self.assertIn("Listen to a browser tab", job["fallback_hint"])
        self.assertIsNone(job["session"])
        self.assertEqual(self.files(), [], "the partial download is removed")
        self.assertEqual(sessions.load_imported(), {})

    def test_other_failure_is_reported_with_its_reason(self):
        fake = _FakeYtDlp(["ERROR: Unsupported URL: https://example.com/page"], code=1, write=False)
        job = self.run_import(fake, url="https://example.com/page")
        self.assertEqual((job["state"], job["error_code"]), ("failed", "failed"))
        self.assertIn("Unsupported URL", job["message"])
        self.assertTrue(job["fallback_hint"])


class StaticAssetCacheTests(unittest.TestCase):
    def test_dashboard_assets_are_revalidated_after_a_deploy(self):
        res = TestClient(server.api).get("/app.js")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("cache-control"), "no-cache")


if __name__ == "__main__":
    unittest.main()
