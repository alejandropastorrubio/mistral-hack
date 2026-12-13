"""Batch analysis of a whole recording (despatch.live.batch) and POST /live/sessions/{id}/analyse.

ffmpeg / ffprobe and Voxtral are faked: the fake ffmpeg writes chunk files into the batch's temporary folder,
the fake ffprobe reports each chunk's length, and the fake Mistral client returns diarized segments either as
SDK objects (attributes) or as plain dicts.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from starlette.testclient import TestClient

from despatch.hub.store import Hub
from despatch.live import batch, catalog, server, sessions, storage
from despatch.live.jobs import JobManager
from despatch.live.sessions import SessionConfig
from despatch.live.storage import ArchiveIndex, MediaStore


# Offline suite: the pre-sitting Bills API warm-up (on by default in production) is deliberately off here, so no
# runtime this module starts can reach the network. The Bill tests switch it on explicitly, against fixtures.
_BILL_PRELOAD_OFF = patch("despatch.factcheck.statute.preload.ENABLED", False)


def setUpModule():
    _BILL_PRELOAD_OFF.start()


def tearDownModule():
    _BILL_PRELOAD_OFF.stop()

VIDEO = "upload_batch.wav"
LONG_A = "Good evening and welcome to tonight's debate on the national budget."
LONG_B = "Thank you very much, I am delighted to be here to defend these plans."


def _cfg(sid="2026-12-01-upload-batch", **overrides) -> SessionConfig:
    base = dict(id=sid, title="Batch sitting", house="Uploaded media", date="2026-12-01",
                clip_start_utc="2026-12-01T12:00:00Z", video=VIDEO, parliamentlive_event=None, chair="",
                government_parties=(), briefing="A neutral briefing.", uk_commons=False, imported=True,
                context_bias=("Lovelace", "budget"))
    base.update(overrides)
    return SessionConfig(**base)


def _write_wav(path: Path, seconds: float = 0.5) -> None:
    """A real (silent) 16 kHz mono WAV, so the recording on disk is genuine media."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(batch.RATE)
        out.writeframes(b"\x00\x00" * int(batch.RATE * seconds))


def _seg_obj(start, end, speaker, text):
    return SimpleNamespace(start=start, end=end, speaker_id=speaker, text=text)


def _seg_dict(start, end, speaker, text):
    return {"start": start, "end": end, "speaker_id": speaker, "text": text}


class FakeMedia:
    """Stands in for batch._run: ffmpeg's segment muxer and ffprobe's duration probe."""

    def __init__(self, durations, *, hang_on_probe=False):
        self.durations = list(durations)
        self.hang_on_probe = hang_on_probe
        self.workdirs: list[Path] = []
        self.calls: list[tuple] = []
        self.probing = asyncio.Event()

    async def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "ffmpeg" and "segment" in args:
            pattern = Path(args[-1])
            self.workdirs.append(pattern.parent)
            for i in range(len(self.durations)):
                (pattern.parent / f"chunk_{i:03d}.mp3").write_bytes(b"ID3fake" + bytes([i]))
            return 0, "", ""
        if args[0] == "ffprobe" and "format=duration" in args:
            if self.hang_on_probe:
                self.probing.set()
                await asyncio.Event().wait()
            idx = int(Path(args[-1]).stem.split("_")[-1])
            return 0, f"{self.durations[idx]}\n", ""
        return 1, "", "not faked"


class FakeTranscriptions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _client(*responses):
    tx = FakeTranscriptions(responses)
    return SimpleNamespace(audio=SimpleNamespace(transcriptions=tx)), tx


class _BatchCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.video_dir = self.root / "video"
        self.video_dir.mkdir()
        for p in (patch.object(sessions, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "ROOT", self.root),
                  patch.object(batch, "_ffmpeg", lambda: "ffmpeg"),
                  patch.object(batch, "_ffprobe", lambda: "ffprobe"),
                  patch.dict("os.environ", {"DESPATCH_FACTCHECK": "0", "DESPATCH_TRANSLATE": "0"})):
            p.start()
            self.addCleanup(p.stop)
        self.briefing = AsyncMock(return_value=MagicMock(model_dump=lambda: {
            "headline": "Budget plans defended", "summary": "Two voices on the budget."}))
        p = patch("despatch.live.reader.write_briefing", self.briefing)
        p.start()
        self.addCleanup(p.stop)

    def runtime(self, **cfg_overrides):
        cfg = _cfg(**cfg_overrides)
        _write_wav(self.video_dir / cfg.video)
        rt = server.Runtime(cfg, AsyncMock())
        rt.published = []

        def publish(event):
            event.setdefault("session", rt.cfg.id)
            rt.published.append(event)
        rt.publish = publish

        async def analyse(turn):
            rt.publish({"type": "claim", "id": f"c_{turn['id']}", "turn_id": turn["id"], "checkable": False,
                        "quote": turn["text"][:40], "argument": f"Argument of {turn['id']}", "topic_id": "budget",
                        "topic": "Budget", "t_audio": turn["t_start"], "speaker_key": turn["speaker_key"],
                        "side": turn["side"]})
            rt.stats["claims"] += 1
        rt.analyse = AsyncMock(side_effect=analyse)
        rt.read = AsyncMock()
        return rt

    def turns(self, rt):
        return [e for e in rt.published if e["type"] == "turn"]

    async def run_batch(self, rt, media, client, **kwargs):
        progress: list[tuple[str, float, str]] = []
        with patch.object(batch, "_run", media):
            result = await batch.run_batch_analysis(
                rt, client=client, portraits=False, hub_events_fn=lambda: rt.published,
                on_progress=lambda stage, value, message: progress.append((stage, value, message)), **kwargs)
        return result, progress


class RunBatchTests(_BatchCase):
    async def test_retry_only_transient_extraction_errors_with_bounded_backoff(self):
        from despatch.analysis import llm

        with patch.object(llm, "_extract_chat", side_effect=[TimeoutError(), ConnectionError(), "ok"]), \
                patch.object(asyncio, "sleep", AsyncMock()) as sleep:
            self.assertEqual(await llm.extract("s", "u"), "ok")
            self.assertEqual([call.args for call in sleep.await_args_list], [(2,), (4,)])
        for error in (ValueError("invalid response"), RuntimeError("configuration")):
            with patch.object(llm, "_extract_chat", side_effect=error) as extract, self.assertRaises(type(error)):
                await llm.extract("s", "u")
            extract.assert_awaited_once()
        for code in (401, 403, 429, 503):
            error = RuntimeError()
            error.status_code = code
            self.assertEqual(llm.recoverable(error), code in (429, 503))

    async def test_deferred_check_does_not_hold_batch_open(self):
        rt = self.runtime()
        events = [{"type": "claim", "id": "c", "checkable": True},
                  {"type": "check", "claim_id": "c", "status": "unverified", "on_demand_ready": True}]
        with patch.dict("os.environ", {"DESPATCH_FACTCHECK": "1"}), \
                patch.object(asyncio, "sleep", side_effect=AssertionError("unnecessary wait")):
            await batch.wait_for_checks(rt, lambda: events)
        self.assertEqual(batch.check_progress(events), (0, 1))

    async def test_batch_reuses_matching_input_and_discards_in_flight_drift(self):
        rt = self.runtime()
        turn = {"type": "turn", "id": "one", "speaker": "Ana", "side": "government", "text": "Twelve.",
                "t_start": 1, "t_end": 4}
        rt.publish(turn)
        rt.publish({**turn, "id": "two", "t_start": 5, "t_end": 6})
        rt.publish({"type": "claim", "id": "c1", "turn_id": "one", "argument": "Twelve.", "checkable": True})
        for _ in range(2):
            self.assertTrue(await batch.write_batch_briefing(rt, lambda: rt.published))
        self.assertEqual(self.briefing.await_count, 1)
        self.assertEqual(rt.published[-1]["pending_checks"], 1)
        rt.publish({**turn, "speaker": "Ada"})

        async def change(*args):
            rt.publish({**turn, "speaker": "Clara"})
            return self.briefing.return_value
        self.briefing.side_effect = change
        self.assertFalse(await batch.write_batch_briefing(rt, lambda: rt.published))
        self.assertEqual(self.briefing.await_count, 2)
        self.assertEqual(sum(e["type"] == "briefing" for e in rt.published), 1)

    async def test_private_batch_checks_and_briefing_use_only_the_replacement(self):
        from despatch.factcheck import worker
        from despatch.factcheck.prechecked import fingerprint

        rt = self.runtime()
        live = Hub()
        live.publish([{"type": "turn", "session": rt.cfg.id, "id": "t_0001", "text": "Previous transcript."}])
        rt.draft = server.Reanalysis(live.sessions[rt.cfg.id])
        del rt.publish  # use the actual runtime with the test's offline media and reader
        ready = {}

        async def analyse(turn):
            claim = {"type": "claim", "id": f"c_{turn['id']}", "turn_id": turn["id"], "checkable": True,
                     "topic_id": "budget", "argument": turn["text"], "speaker": turn["speaker"]}
            rt.publish(claim)
            rt.stats["claims"] += 1
            ready[fingerprint(claim)] = {"status": "context", "summary": "Checked in private.", "sources": []}

        rt.analyse = analyse
        client, _ = _client({"segments": [_seg_dict(0.0, 6.0, "speaker_1", LONG_A),
                                          _seg_dict(6.5, 14.0, "speaker_2", LONG_B)]})
        with (patch.object(server, "hub", live), patch.object(worker, "prechecked", ready),
              patch.object(worker, "VERIFY_MODE", "auto"), patch.object(worker, "MAX_CHECKS_PER_SESSION", 1),
              patch.object(worker, "session_supported", return_value=True),
              patch.object(worker, "publish", new_callable=AsyncMock) as publish,
              patch.object(worker, "investigate", new_callable=AsyncMock) as investigate,
              patch("despatch.live.reanalysis.Mistral"), patch.object(batch, "_run", FakeMedia([60.])),
              patch.dict("os.environ", {"DESPATCH_FACTCHECK": "1", "MISTRAL_API_KEY": "offline"})):
            result = await batch.run_batch_analysis(rt, client=client, portraits=False)
        publish.assert_not_awaited()
        investigate.assert_not_awaited()
        self.assertEqual(live.seq, 1)
        material = self.briefing.await_args.args[1]
        self.assertIn("Checked in private.", material)
        self.assertNotIn("Previous transcript.", material)
        rt.draft.commit(live, result, True, self.root)
        checks = live.state(rt.cfg.id)["checks"]
        self.assertEqual([c["status"] for c in checks], ["context", "unverified"])
        self.assertTrue(checks[1]["budget_capped"])
        with self.assertRaisesRegex(RuntimeError, "active analysis changed"):
            rt.draft.commit(live, result, True, self.root)
        self.assertEqual(sum(e["type"] == "session.reset" for e in live.events), 1)

    async def test_publishes_turns_on_the_recording_clock_and_analyses_them(self):
        rt = self.runtime()
        media = FakeMedia([600.0, 300.0])
        client, tx = _client(
            SimpleNamespace(segments=[_seg_obj(0.0, 6.0, "speaker_1", LONG_A),
                                      _seg_obj(6.5, 14.0, "speaker_2", LONG_B)], text=""),
            {"segments": [_seg_dict(2.0, 9.5, "speaker_1", "A new voice in the second part of the recording.")]})
        result, progress = await self.run_batch(rt, media, client)

        turns = self.turns(rt)
        self.assertEqual([(t["t_start"], t["t_end"]) for t in turns], [(0.0, 6.0), (6.5, 14.0), (602.0, 609.5)])
        self.assertEqual([t["text"] for t in turns],
                         [LONG_A, LONG_B, "A new voice in the second part of the recording."])
        self.assertEqual([t["speaker_key"] for t in turns],
                         ["cluster:c0_speaker_1", "cluster:c0_speaker_2", "cluster:c1_speaker_1"])   # per chunk
        self.assertEqual([t["speaker"] for t in turns], ["Speaker 1", "Speaker 2", "Speaker 3"])
        self.assertEqual(result, {"session": rt.cfg.id, "turns": 3, "claims": 3, "briefing": True})

        # Voxtral was asked for diarized segments in the sitting's language, with its context terms
        self.assertEqual(len(tx.calls), 2)
        for call in tx.calls:
            self.assertEqual((call["diarize"], call["timestamp_granularities"], call["language"]),
                             (True, ["segment"], "en"))
            self.assertEqual(call["context_bias"], ["Lovelace", "budget"])
            self.assertTrue(call["file"]["content"].startswith(b"ID3fake"))

        # block 2 for every turn, the reader in order, coverage and position updated
        self.assertEqual(sorted(c.args[0]["id"] for c in rt.analyse.await_args_list), [t["id"] for t in turns])
        self.assertEqual([c.args[0]["id"] for c in rt.read.await_args_list], [t["id"] for t in turns])
        self.assertEqual(rt.coverage, [[0.0, 900.0]])            # includes transcribed silence
        self.assertEqual(sum(call[0] == "ffprobe" for call in media.calls), 2)
        self.assertEqual(next(e["intervals"] for e in rt.published if e["type"] == "audio.processed"), rt.coverage)
        self.assertEqual((rt.stats["position"], rt.stats["turns"]), (609.5, 3))
        self.assertEqual([t["id"] for t in rt.turns], [t["id"] for t in turns])
        self.assertIn("status", [e["type"] for e in rt.published])

        # the briefing is written from the published events and published like a live one
        self.briefing.assert_awaited_once()
        material = self.briefing.await_args.args[1]
        self.assertIn(LONG_A, material)
        self.assertIn("Argument of t_0001", material)
        briefings = [e for e in rt.published if e["type"] == "briefing"]
        self.assertEqual(len(briefings), 1)
        self.assertEqual((briefings[0]["headline"], briefings[0]["session"], briefings[0]["turns"],
                          briefings[0]["until"]), ("Budget plans defended", rt.cfg.id, 3, 609.5))

        # progress: ordered stages, a bar that never goes back, and the temporary folder is gone
        stages = list(dict.fromkeys(stage for stage, _, _ in progress))
        self.assertEqual(stages[:3], ["extracting_audio", "transcribing", "analysing"])
        self.assertLess(stages.index("analysing"), stages.index("briefing"))
        self.assertEqual(stages[-1], "done")
        values = [value for _, value, _ in progress]
        self.assertEqual(values, sorted(values))
        self.assertEqual(values[-1], 1.0)
        self.assertEqual(len(media.workdirs), 1)
        self.assertFalse(media.workdirs[0].exists())

    async def test_closed_voice_policy_pairs_voices_with_participants(self):
        participants = ({"name": "Ada Lovelace", "party": "Red", "side": "for", "role": "candidate"},
                        {"name": "Bea Brown", "party": "Blue", "side": "against", "role": "candidate"})
        segments = [_seg_dict(0.0, 6.0, "speaker_1", LONG_A), _seg_dict(6.5, 14.0, "speaker_2", LONG_B)]
        outcomes = {}
        for policy in ("closed", "open"):
            rt = self.runtime(voice_policy=policy, participants=participants,
                              participant_parties={"Ada Lovelace": "Red", "Bea Brown": "Blue"})
            rt.voices = {"Ada Lovelace": "wav", "Bea Brown": "wav"}       # an enrolled voice library
            client, _ = _client({"segments": list(segments)})
            await self.run_batch(rt, FakeMedia([60.0]), client, auto_briefing=False)
            outcomes[policy] = self.turns(rt)

        closed = outcomes["closed"]
        # each anonymous voice is paired with a different enrolled participant, who keeps their party and side
        self.assertEqual({t["speaker"] for t in closed}, {"Ada Lovelace", "Bea Brown"})
        expected = {"Ada Lovelace": ("Red", "government"), "Bea Brown": ("Blue", "opposition")}
        for t in closed:
            self.assertEqual((t["party"], t["side"]), expected[t["speaker"]])
        self.assertEqual([t["role"] for t in closed], ["candidate", "candidate"])
        self.assertEqual({t["name_source"] for t in closed}, {"voice_paired"})
        opened = outcomes["open"]
        self.assertEqual([t["speaker"] for t in opened], ["Speaker 1", "Speaker 2"])
        self.assertEqual([t["speaker_key"] for t in opened], ["cluster:speaker_1", "cluster:speaker_2"])
        self.assertEqual({t["side"] for t in opened}, {"unknown"})
        self.briefing.assert_not_awaited()

    async def test_chinese_is_simplified_and_joined_without_spaces(self):
        rt = self.runtime(source_language="zh", country="cn", timezone="Asia/Shanghai", context_bias=())
        client, tx = _client(SimpleNamespace(segments=[
            _seg_obj(0.0, 2.5, "speaker_1", "這是一個測試。"), _seg_obj(2.5, 9.0, "speaker_1", "我們討論經濟發展。")]))
        await self.run_batch(rt, FakeMedia([60.0]), client, auto_briefing=False)
        turns = self.turns(rt)
        self.assertEqual([t["text"] for t in turns], ["这是一个测试。我们讨论经济发展。"])
        self.assertEqual((turns[0]["t_start"], turns[0]["t_end"]), (0.0, 9.0))
        self.assertEqual(tx.calls[0]["language"], "zh")
        self.assertIsNone(tx.calls[0]["context_bias"])

    async def test_chinese_merges_long_adjacent_segments_and_splits_on_real_silence(self):
        rt = self.runtime(source_language="zh", country="cn", timezone="Asia/Shanghai", context_bias=())
        client, _ = _client({"segments": [
            _seg_dict(0.0, 4.0, "speaker_1", "這是一個超過三秒的句子。"),
            _seg_dict(4.0, 9.0, "speaker_1", "接下來繼續說明經濟狀況。"),
            _seg_dict(12.5, 17.0, "speaker_1", "停頓三秒半後再發言。"),
        ]})
        await self.run_batch(rt, FakeMedia([60.0]), client, auto_briefing=False)
        turns = self.turns(rt)
        self.assertEqual([(t["t_start"], t["t_end"]) for t in turns], [(0.0, 9.0), (12.5, 17.0)])
        self.assertEqual([t["text"] for t in turns],
                         ["这是一个超过三秒的句子。接下来继续说明经济状况。", "停顿三秒半后再发言。"])

    async def test_a_failure_still_removes_the_temporary_folder(self):
        rt = self.runtime()
        media = FakeMedia([60.0])

        class Broken:
            def complete(self, **kwargs):
                raise RuntimeError("Voxtral is down")
        client = SimpleNamespace(audio=SimpleNamespace(transcriptions=Broken()))
        with self.assertRaisesRegex(RuntimeError, "Voxtral is down"):
            await self.run_batch(rt, media, client)
        self.assertFalse(media.workdirs[0].exists())
        self.assertEqual(self.turns(rt), [])

    async def test_cancelling_propagates_and_cleans_up(self):
        rt = self.runtime()
        media = FakeMedia([60.0], hang_on_probe=True)
        client, tx = _client()
        with patch.object(batch, "_run", media):
            task = asyncio.create_task(batch.run_batch_analysis(rt, client=client, portraits=False,
                                                                hub_events_fn=lambda: rt.published))
            await asyncio.wait_for(media.probing.wait(), timeout=5)
            self.assertTrue(media.workdirs[0].exists())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(media.workdirs[0].exists())
        self.assertEqual(tx.calls, [])
        rt.analyse.assert_not_awaited()

    async def test_a_missing_recording_is_refused(self):
        rt = self.runtime()
        (self.video_dir / VIDEO).unlink()
        with self.assertRaises(FileNotFoundError):
            await batch.run_batch_analysis(rt, client=_client()[0])


class BillPreloadWaitTests(_BatchCase):
    """The batch waits (bounded) for the Bill warm-up after transcription; the warm-up never aborts the batch."""

    def batch_client(self):
        return _client(SimpleNamespace(segments=[_seg_obj(0.0, 6.0, "speaker_1", LONG_A)], text=""))[0]

    async def test_waits_after_transcription_and_before_analysis(self):
        rt = self.runtime()
        order: list[str] = []
        done = asyncio.Event()

        async def warm_up():
            order.append("preload-start")
            await done.wait()
            order.append("preload-done")

        rt.bills_ready = asyncio.create_task(warm_up())
        original = batch.transcribe_chunks

        async def transcribe(*args, **kwargs):
            found = await original(*args, **kwargs)
            order.append("transcribed")
            asyncio.get_running_loop().call_later(0.05, done.set)
            return found

        analyse = rt.analyse.side_effect

        async def analysed(turn):
            order.append("analyse")
            return await analyse(turn)
        rt.analyse.side_effect = analysed
        with patch.object(batch, "transcribe_chunks", transcribe):
            await self.run_batch(rt, FakeMedia([60.0]), self.batch_client())
        self.assertEqual(order[:4], ["preload-start", "transcribed", "preload-done", "analyse"])

    async def test_a_slow_preload_is_waited_for_at_most_the_budget_and_keeps_running(self):
        rt = self.runtime()
        rt.bills_ready = asyncio.create_task(asyncio.sleep(30))
        started = time.perf_counter()
        await batch.wait_for_bills(rt, timeout=0.05)
        self.assertLess(time.perf_counter() - started, 2)
        self.assertFalse(rt.bills_ready.done(), "shielded: the warm-up carries on in the background")
        rt.bills_ready.cancel()

    async def test_a_cancelled_or_failed_preload_never_aborts_the_batch(self):
        rt = self.runtime()
        rt.bills_ready = asyncio.create_task(asyncio.sleep(30))
        await asyncio.sleep(0)
        rt.bills_ready.cancel()
        await batch.wait_for_bills(rt, timeout=1)

        async def boom():
            raise RuntimeError("Bills API down")
        rt.bills_ready = asyncio.create_task(boom())
        await batch.wait_for_bills(rt, timeout=1)
        result, _ = await self.run_batch(rt, FakeMedia([60.0]), self.batch_client())
        self.assertEqual(result["turns"], 1)

    async def test_runtime_start_spawns_the_preload_only_when_enabled(self):
        rt = self.runtime()
        with patch.object(server.bill_preload, "ENABLED", True), \
                patch.object(server.bill_preload, "preload_session", AsyncMock(return_value={})) as warm:
            await rt.start()
            await rt.bills_ready
        warm.assert_awaited_once_with(rt.cfg, rt.feed, rt.http)
        other = self.runtime()
        await other.start()
        self.assertIsNone(other.bills_ready)

    async def test_cancelling_the_batch_while_it_waits_propagates(self):
        rt = self.runtime()
        rt.bills_ready = asyncio.create_task(asyncio.sleep(30))
        waiter = asyncio.create_task(batch.wait_for_bills(rt, timeout=10))
        await asyncio.sleep(0.01)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertFalse(rt.bills_ready.done(), "the shared warm-up is not cancelled with the batch")
        rt.bills_ready.cancel()


class ParseTranscriptionTests(unittest.TestCase):
    def test_object_and_dict_shapes_read_the_same(self):
        objects = SimpleNamespace(segments=[_seg_obj(1.0, 3.0, "speaker_2", " Hello   there "),
                                            _seg_obj(3.0, 2.0, None, "backwards end"), _seg_obj(4, 5, "x", "  ")])
        dicts = {"segments": [_seg_dict(1.0, 3.0, "speaker_2", " Hello   there "),
                              _seg_dict(3.0, 2.0, None, "backwards end"), _seg_dict(4, 5, "x", "  ")]}
        for response in (objects, dicts):
            with self.subTest(shape=type(response).__name__):
                out = batch.parse_transcription(response, idx=2, offset_s=100.0, chunk_duration=60.0,
                                                multi_chunk=True, chinese=False)
                self.assertEqual(out, [
                    {"start": 101.0, "end": 103.0, "speaker": "c2_speaker_2", "text": " Hello there"},
                    {"start": 103.0, "end": 103.0, "speaker": None, "text": " backwards end"}])

    def test_text_without_segments_becomes_one_segment(self):
        out = batch.parse_transcription({"segments": [], "text": "Only text"}, idx=0, offset_s=0.0,
                                        chunk_duration=42.0, multi_chunk=False, chinese=False)
        self.assertEqual(out, [{"start": 0.0, "end": 42.0, "speaker": None, "text": " Only text"}])


# ---------------------------------------------------------------------- POST /live/sessions/{id}/analyse
class AnalyseEndpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.imported = self.root / "_local/sessions"
        self.video_dir = self.root / "_local/video"
        self.video_dir.mkdir(parents=True)
        self.hub = Hub()
        self.archive = ArchiveIndex(":memory:")
        self.addCleanup(self.archive.close)
        self.jobs = JobManager(max_concurrent=2)
        for p in (patch.object(sessions, "IMPORTED", self.imported),
                  patch.object(sessions, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "ROOT", self.root),
                  patch.object(catalog, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "hub", self.hub),
                  patch.object(server, "archive", self.archive),
                  patch.object(server, "media_store", MediaStore(thumbs_dir=self.root / "thumbs",
                                                                 faces_dir=self.root / "faces")),
                  patch.object(server, "jobs", self.jobs),
                  patch.object(server, "runtimes", {}),
                  patch.object(server, "http_client", None),
                  patch.object(storage, "_ffmpeg_bin", lambda: None),
                  patch.object(storage, "_ffprobe_bin", lambda: None),
                  patch.dict("os.environ", {"DESPATCH_FACTCHECK": "0", "DESPATCH_TRANSLATE": "0"})):
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(server.api)

    def add(self, sid, *, recording=True, **overrides):
        cfg = _cfg(sid, **overrides)
        cfg.save()
        if recording and cfg.video:
            _write_wav(self.video_dir / cfg.video)
        return cfg

    def test_starts_a_batch_job(self):
        cfg = self.add("2026-12-01-upload-analyse")
        done = threading.Event()
        seen = {}

        async def fake_batch(rt, *, on_progress, portraits, auto_briefing):
            seen.update(session=rt.cfg.id, portraits=portraits, auto_briefing=auto_briefing)
            on_progress("transcribing", 0.3, "Transcribing")
            done.set()
            return {"session": rt.cfg.id, "turns": 4, "claims": 2, "briefing": False}

        with patch.object(server, "run_batch_analysis", fake_batch), \
                patch.object(server, "runtime", AsyncMock(return_value=SimpleNamespace(cfg=cfg))), \
                TestClient(server.api) as client:
            res = client.post(f"/live/sessions/{cfg.id}/analyse", json={"portraits": False, "auto_briefing": "0"})
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual(body["job"]["id"], body["job_id"])
            self.assertEqual((body["job"]["kind"], body["job"]["session"]), ("batch_analyse", cfg.id))
            self.assertTrue(done.wait(5))
            deadline = time.monotonic() + 5
            while self.jobs.get(body["job_id"])["state"] != "ready" and time.monotonic() < deadline:
                time.sleep(0.01)
            job = self.jobs.get(body["job_id"])
            self.assertEqual((job["state"], job["progress"], job["message"]), ("ready", 1.0, "Analysed 4 turns"))
        self.assertEqual(seen, {"session": cfg.id, "portraits": False, "auto_briefing": False})

    def test_unknown_sitting(self):
        self.assertEqual(self.client.post("/live/sessions/no-such-sitting/analyse", json={}).status_code, 404)

    def test_needs_a_recording_on_this_server(self):
        cases = (self.add("2026-12-01-mic", video="", mic=True),
                 self.add("2026-12-01-tab", video="", tab_audio=True),
                 self.add("2026-12-01-novideo", video=""),
                 self.add("2026-12-01-missing", video="gone.mp4", recording=False))
        for cfg in cases:
            with self.subTest(sid=cfg.id):
                res = self.client.post(f"/live/sessions/{cfg.id}/analyse", json={})
                self.assertEqual(res.status_code, 400, res.text)
        self.assertEqual(self.jobs.list_jobs(), [])

    def test_refuses_a_second_run_and_a_bad_body(self):
        cfg = self.add("2026-12-01-upload-busy")
        active = self.jobs.register_external({"id": "job_busy", "state": "running"}, kind="batch_analyse",
                                             title="Analyse", session=cfg.id)
        res = self.client.post(f"/live/sessions/{cfg.id}/analyse", json={})
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual(res.json()["job_id"], active["id"])
        active["state"] = "ready"
        self.jobs.notify_external(active)
        res = self.client.post(f"/live/sessions/{cfg.id}/analyse", content=b"[1]",
                               headers={"content-type": "application/json"})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertEqual([j["id"] for j in self.jobs.list_jobs()], ["job_busy"])

    def previous_analysis(self, *, reviewed=False):
        cfg = self.add("2026-12-01-upload-reanalyse")
        self.path = f"/live/sessions/{cfg.id}/analyse"
        self.log = self.root / "history.jsonl"
        self.hub = server.hub = Hub(self.log)
        self.addCleanup(self.hub._log.close)
        self.turn = {"type": "turn", "session": cfg.id, "id": "t_0001", "t_start": 0.0, "t_end": 10.0,
                     "speaker": "Ada", "speaker_key": "operator-1", "side": "government", "text": "Earlier turn."}
        if reviewed:
            self.turn.update(identity_review_id="review1", identity_evidence={"source": "recording", "name": "Ada"},
                             identity_previous={"speaker": "Speaker 1", "speaker_key": "cluster:1"})
        self.hub.publish([self.turn])
        return cfg

    def wait_job(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        job_id = response.json()["job_id"]
        deadline = time.monotonic() + 5
        while not self.jobs._tasks[job_id].done() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.jobs._tasks[job_id].done())
        return self.jobs.get(job_id)

    def replay(self):
        restored = Hub(self.log)
        restored._log.close()
        return restored.events

    def test_timeout_keeps_pending_job_partial_until_late_evidence_updates_archive(self):
        cfg = self.add("2026-12-01-upload-timeout")
        self.archive.set_media_meta(cfg.id, duration_s=60)

        async def batch_run(rt, on_progress, **options):
            rt.record_audio([[0, 60]])
            rt.publish({"type": "claim", "id": "c", "checkable": True, "topic_id": "tax"})
            rt.publish({"type": "check", "claim_id": "c", "status": "unverified", "final": False})
            with patch.dict("os.environ", {"DESPATCH_FACTCHECK": "1", "DESPATCH_BATCH_CHECK_WAIT_S": "0"}):
                await batch.wait_for_checks(rt, lambda: self.hub.events, on_progress)
            return {"turns": 1}

        with patch.object(server, "run_batch_analysis", batch_run), TestClient(server.api) as client:
            job = self.wait_job(client.post(f"/live/sessions/{cfg.id}/analyse", json={}))
            self.assertEqual((job["state"], job["result"]["pending_checks"]), ("partial", 1))
            self.assertIn("Pending checks", job["message"])
            self.assertIsNone(self.jobs.active_for_session(cfg.id))
            self.assertEqual(self.archive.summary_for(cfg, self.hub)["status"], "partial")
            self.hub.publish([{"type": "check", "session": cfg.id, "claim_id": "c", "status": "unverified",
                               "final": True}])
            self.assertEqual(self.archive.summary_for(cfg, self.hub)["status"], "complete")

    def test_retry_only_failed_points_after_restart_without_replacing_or_transcribing(self):
        cfg = self.previous_analysis()
        rt = server.Runtime(cfg, None)
        rt.record_audio([[0, 15]])
        rt.publish({"type": "claim", "id": "c", "turn_id": self.turn["id"], "topic_id": "tax", "argument": "Tax"})
        rt.publish({"type": "insight", "turn_id": self.turn["id"], "id": self.turn["id"], "headline": "Saved"})
        with patch.object(rt.reader, "points", side_effect=TimeoutError("private details")):
            asyncio.run(rt.write_points(self.turn, []))
        self.assertNotIn("private details", self.log.read_text())
        self.hub = server.hub = Hub(self.log)
        self.addCleanup(self.hub._log.close)
        state = self.hub.sessions[cfg.id]
        self.assertEqual(state.processed, [[0, 15]])
        self.assertEqual(state.failures, {("points", self.turn["id"]): True})
        retry = {"retry_failed": True}
        points = {"c": {"point": "Recovered"}}
        with (patch.object(server, "run_batch_analysis", AsyncMock()) as fresh,
              patch.object(server.Reader, "points", side_effect=[TimeoutError(), points]) as write,
              patch.object(server.Reader, "read", AsyncMock()) as read, TestClient(server.api) as client):
            self.assertEqual(client.post(self.path, json={**retry, "replace": True}).status_code, 400)
            first = self.wait_job(client.post(self.path, json=retry))
            self.assertEqual((first["state"], first["result"]["retryable_phases"]), ("partial", {"points": 1}))
            second = self.wait_job(client.post(self.path, json=retry))
            self.assertEqual((second["state"], second["result"]["retried"]), ("ready", 1))
            self.assertEqual(client.post(self.path, json=retry).status_code, 409)
            fresh.assert_not_awaited()
            read.assert_not_awaited()
            self.assertEqual(write.await_count, 2)
            self.assertEqual(write.await_args.args[1], [state.claims["c"]])
        self.assertEqual(state.insights[self.turn["id"]]["headline"], "Saved")
        self.assertEqual(state.points[self.turn["id"]]["points"], points)
        self.assertEqual(state.failures, {})
        self.assertFalse(any(e["type"] == "session.reset" for e in self.replay()))

    def test_retry_reads_only_prior_context_and_rebuilds_failed_briefing_last(self):
        cfg = self.previous_analysis()
        rt = server.Runtime(cfg, None)
        rt.publish({**self.turn, "id": "t_0002", "t_start": 20, "t_end": 30, "text": "Later."})
        rt.publish({"type": "insight", "id": "t_0002", "turn_id": "t_0002", "now": "Later context."})
        rt.resume()
        rt.fail_phase("briefing", TimeoutError())
        rt.fail_phase("reading", TimeoutError(), self.turn["id"])
        rt.fail_phase("claims", TimeoutError(), self.turn["id"])
        state = self.hub.sessions[cfg.id]
        observed = []

        async def reading(reader, turn, previous, own, **kwargs):
            observed.append((reader.summary, previous, own))
            return MagicMock(model_dump=lambda: {"headline": "Recovered reading"})

        async def briefing(reader, material):
            observed.append(material)
            return MagicMock(model_dump=lambda: {"headline": "New summary", "summary": "Two turns."})

        with (patch.object(server.Reader, "read", reading),
              patch.object(rt.analyzer, "analyse", AsyncMock(return_value=[])) as extract,
              patch("despatch.live.reader.write_briefing", briefing)):
            result = asyncio.run(batch.retry_failed_phases(rt))
        self.assertEqual(result["retried"], 3)
        extract.assert_awaited_once_with(self.turn)
        self.assertFalse(observed[0][0])
        self.assertEqual(observed[0][1:], ([], []))
        self.assertIn("Recovered reading", observed[1])
        self.assertEqual(rt.reader.summary, "Later context.")
        self.assertEqual(state.failures, {})
        self.assertEqual(state.briefing["headline"], "New summary")

    def test_permanent_failure_cannot_trigger_retry_or_fall_back_to_batch(self):
        cfg = self.previous_analysis()
        rt = server.Runtime(cfg, None)
        rt.fail_phase("reading", ValueError(), self.turn["id"])
        self.assertEqual(self.client.post(self.path, json={"retry_failed": True}).status_code, 409)
        summary = self.archive.summary_for(cfg, self.hub)
        self.assertEqual((summary["failed_phases"], summary["retryable_phases"]), ({"reading": 1}, {}))
        self.assertEqual(self.jobs.list_jobs(), [])

    def test_reanalysis_needs_confirmation_and_publishes_once_after_success(self):
        cfg = self.previous_analysis()
        res = self.client.post(self.path, json={})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()["code"], "analysis_exists")
        self.assertEqual(self.jobs.list_jobs(), [])
        seen = []

        async def batch_run(rt, **kwargs):
            rt.publish({**self.turn, "text": "Replacement."})
            seen.extend(self.hub.events)
            return {"session": rt.cfg.id, "turns": 1, "claims": 0, "briefing": False}

        with patch.object(server, "run_batch_analysis", batch_run), TestClient(server.api) as client:
            job = self.wait_job(client.post(self.path, json={"replace": True}))
        self.assertEqual(job["state"], "ready", job)
        self.assertEqual(seen, [self.turn])
        self.assertEqual([e["type"] for e in self.hub.events], ["turn", "session.reset", "turn"])
        self.assertEqual(self.replay(), self.hub.events)
        self.assertEqual(self.hub.state(cfg.id)["turns"][0]["text"], "Replacement.")

    def test_reanalysis_failure_empty_result_or_failed_turn_keeps_live_and_durable_state(self):
        self.previous_analysis()
        for mode in ("failure", "empty", "failed_turn"):
            async def batch_run(rt, **kwargs):
                if mode == "empty":
                    return {"turns": 0}
                rt.publish({**self.turn, "text": "Partial."})
                if mode == "failure":
                    raise RuntimeError("provider failed")
                rt.publish({"type": "insight", "id": self.turn["id"], "analysis": "failed"})
                return {"turns": 1}

            with (self.subTest(mode=mode), patch.object(server, "run_batch_analysis", batch_run),
                  TestClient(server.api) as client):
                job = self.wait_job(client.post(self.path, json={"force": True}))
                self.assertEqual(job["state"], "failed")
                self.assertEqual(self.hub.events, [self.turn])
                self.assertEqual(self.replay(), [self.turn])

    def test_an_edit_made_during_reanalysis_wins_over_the_draft(self):
        cfg = self.previous_analysis()

        async def batch_run(rt, **kwargs):
            rt.publish({**self.turn, "text": "New transcript."})
            self.hub.publish([{**self.turn, "speaker": "Reviewer edit", "identity_review_id": "new-review"}])
            return {"turns": 1}

        with patch.object(server, "run_batch_analysis", batch_run), TestClient(server.api) as client:
            job = self.wait_job(client.post(self.path, json={"replace": True}))
        self.assertEqual(job["state"], "failed")
        self.assertEqual(self.hub.state(cfg.id)["turns"][0]["speaker"], "Reviewer edit")
        self.assertEqual(self.replay()[-1]["identity_review_id"], "new-review")

    def test_restart_rolls_back_a_torn_replacement_without_losing_later_writes(self):
        cfg = self.previous_analysis()
        stat = self.log.stat()
        marker = self.log.with_suffix(".jsonl.pending")
        marker.write_text(json.dumps([stat.st_ino, stat.st_size]))
        with self.log.open("a") as stream:
            stream.write(json.dumps({"type": "session.reset", "session": cfg.id}) + '\n{"type": "tur')
        restored = Hub(self.log)
        self.addCleanup(restored._log.close)
        self.assertEqual(restored.events, [self.turn])
        self.assertFalse(marker.exists())
        second = {**self.turn, "id": "t_0002"}
        restored.publish([second])
        self.assertEqual(self.replay(), [self.turn, second])

    def test_write_failure_keeps_previous_log_and_sends_no_reset(self):
        cfg = self.previous_analysis()
        draft = Hub()
        draft.publish([{**self.turn, "text": "New."}])
        sub = self.hub.subscribe(None, cfg.id)
        with patch("despatch.hub.store.os.fsync", side_effect=[None, OSError("disk full")]):
            with self.assertRaises(OSError):
                self.hub.replace_session(cfg.id, draft)
        self.assertTrue(sub.queue.empty())
        self.assertEqual(self.hub.events, [self.turn])
        self.assertEqual(self.replay(), [self.turn])

    def test_cancellation_during_reanalysis_survives_restart(self):
        self.previous_analysis()
        started = threading.Event()

        async def batch_run(rt, **kwargs):
            rt.publish({**self.turn, "text": "Partial."})
            started.set()
            await asyncio.Event().wait()

        with patch.object(server, "run_batch_analysis", batch_run), TestClient(server.api) as client:
            res = client.post(self.path, json={"force": True})
            self.assertTrue(started.wait(3))
            self.assertEqual(self.replay(), [self.turn])
            client.post(f"/live/jobs/{res.json()['job_id']}/cancel")
            self.assertEqual(self.wait_job(res)["state"], "cancelled")
        self.assertEqual(self.hub.events, [self.turn])
        self.assertEqual(self.replay(), [self.turn])

    def test_reviews_follow_exact_passages_and_block_incompatible_replacements(self):
        cfg = self.previous_analysis(reviewed=True)
        for text, expected in (("Different words.", "failed"), ("Earlier turn.", "ready")):
            async def batch_run(rt, **kwargs):
                rt.publish({"type": "turn", "id": "t_0002", "text": text, "t_start": 0.0, "t_end": 10.0,
                            "speaker": "Speaker 2", "speaker_key": "cluster:2", "side": "unknown"})
                rt.publish({"type": "claim", "id": "c_2", "turn_id": "t_0002", "speaker": "Speaker 2"})
                return {"turns": 1, "claims": 1}

            with patch.object(server, "run_batch_analysis", batch_run), TestClient(server.api) as client:
                job = self.wait_job(client.post(self.path, json={"force": True}))
                self.assertEqual(job["state"], expected, job)
        state = self.hub.state(cfg.id)
        self.assertEqual(state["turns"][0]["identity_review_id"], "review1")
        self.assertEqual(state["turns"][0]["identity_previous"]["speaker"], "Speaker 2")
        self.assertEqual(state["claims"][0]["speaker"], "Ada")
        self.assertEqual(server.fold(self.replay())["turns"]["t_0002"]["speaker"], "Ada")


if __name__ == "__main__":
    unittest.main()
