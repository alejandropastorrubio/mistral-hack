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
from despatch.live.reader import Flagged, Reader, TurnReading
from despatch.live.sessions import BREXIT, CAMERON, PMQS, SPAIN_DEBATE, SessionConfig
from despatch.live.turns import Identity, Segment, TurnBuilder, is_unknown_speaker_key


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
        for e in closed[1:]:
            self.assertNotEqual(e["speaker"], "David Cameron")
            self.assertNotEqual(e["name_source"], "voice_paired")
        self.assertEqual(b.voice_map, {})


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


if __name__ == "__main__":
    unittest.main()
