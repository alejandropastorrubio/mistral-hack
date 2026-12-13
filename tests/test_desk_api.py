"""The desk API: library summaries, editing, deleting, searching, exporting and importing sittings, and jobs.

Every test runs against a temporary _local (sessions, video, thumbnails, faces), a fresh Hub, an in-memory
ArchiveIndex and its own JobManager, so nothing reaches the developer's _local/ or archive database.
"""

from __future__ import annotations

import asyncio
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient

from despatch.hub.store import Hub
from despatch.live import catalog, server, sessions, storage
from despatch.live.jobs import JobManager
from despatch.live.sessions import CAMERON, SessionConfig
from despatch.live.storage import ArchiveIndex, MediaStore


# Offline suite: the pre-sitting Bills API warm-up (on by default in production) is deliberately off here, so no
# runtime this module starts can reach the network. The Bill tests switch it on explicitly, against fixtures.
_BILL_PRELOAD_OFF = patch("despatch.factcheck.statute.preload.ENABLED", False)


def setUpModule():
    _BILL_PRELOAD_OFF.start()


def tearDownModule():
    _BILL_PRELOAD_OFF.stop()

SOURCE = [{"url": "https://www.ons.gov.uk/economy/inflation", "label": "ONS"}]


def _cfg(sid: str, **overrides) -> SessionConfig:
    base = dict(id=sid, title=f"Sitting {sid}", house="Test Chamber", date="2026-12-01",
                clip_start_utc="2026-12-01T12:00:00Z", video="", parliamentlive_event=None, chair="",
                government_parties=(), briefing="A neutral briefing.", uk_commons=False, imported=True)
    base.update(overrides)
    return SessionConfig(**base)


def _turn(sid, tid, t_start, t_end, speaker="Ada Lovelace", key="ada-lovelace", side="government", text=None,
          **extra):
    return {"type": "turn", "session": sid, "id": tid, "t_start": t_start, "t_end": t_end, "speaker": speaker,
            "speaker_key": key, "side": side, "party": extra.pop("party", "Independent"),
            "text": text or f"{speaker} speaks about the matter before the House.", **extra}


def _claim(sid, cid, tid, quote, *, speaker="Ada Lovelace", key="ada-lovelace", topic="Economy",
           topic_id="economy", t_audio=10.0, checkable=True, **extra):
    return {"type": "claim", "session": sid, "id": cid, "turn_id": tid, "speaker": speaker, "speaker_key": key,
            "quote": quote, "argument": extra.pop("argument", quote), "topic": topic, "topic_id": topic_id,
            "t_audio": t_audio, "checkable": checkable, **extra}


def _check(sid, cid, status, **extra):
    return {"type": "check", "session": sid, "claim_id": cid, "status": status, "final": True,
            "sources": extra.pop("sources", SOURCE), "conclusion": extra.pop("conclusion", f"Rated {status}."),
            **extra}


def _wait_until(predicate, timeout: float = 5.0, message: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {message}")


# ------------------------------------------------------------------------------------------ ArchiveIndex
class ArchiveSummaryTests(unittest.TestCase):
    SID = "2026-12-01-summary"

    def setUp(self):
        self.hub = Hub()
        self.index = ArchiveIndex(":memory:")
        self.addCleanup(self.index.close)
        self.cfg = _cfg(self.SID, chair="Madam Chair")

    def summary(self, **kw):
        return self.index.summary_for(self.cfg, self.hub, **kw)

    def test_an_untouched_sitting_is_empty(self):
        s = self.summary()
        self.assertEqual(s["status"], "empty")
        self.assertEqual((s["turns"], s["claims"], s["coverage_pct"], s["coverage_s"], s["resume_at"]),
                         (0, 0, 0, 0.0, 0.0))
        self.assertEqual(s["verdicts"], dict.fromkeys(storage.VERDICTS, 0))
        self.assertEqual((s["speakers"], s["topics"], s["headline"], s["has_briefing"]), ([], [], "", False))
        self.assertIsNone(s["active_job_id"])

    def test_partial_coverage_of_a_known_length(self):
        self.index.set_media_meta(self.SID, duration_s=600.0)
        self.hub.publish([_turn(self.SID, "t_0001", 0.0, 50.0), _turn(self.SID, "t_0002", 60.0, 100.0)])
        s = self.summary()
        self.assertEqual(s["status"], "partial")
        self.assertEqual(s["duration_s"], 600.0)
        self.assertEqual(s["resume_at"], 100.0)
        self.assertEqual(s["coverage_pct"], 15)            # 90 s of 600 s
        self.assertEqual(s["coverage_s"], 90.0)
        self.assertEqual(s["next_gap"], 50.0)
        self.assertEqual(s["turns"], 2)

    def test_complete_at_ninety_percent_but_never_from_a_briefing_alone(self):
        self.index.set_media_meta(self.SID, duration_s=600.0)
        self.hub.publish([_turn(self.SID, "t_0001", 0.0, 560.0)])
        s = self.summary()
        self.assertEqual((s["status"], s["coverage_pct"]), ("complete", 93))

        other = _cfg("2026-12-01-briefed")
        self.hub.publish([_turn(other.id, "t_0001", 0.0, 30.0),
                          {"type": "briefing", "session": other.id, "id": "briefing", "headline": "Deal agreed"}])
        s = self.index.summary_for(other, self.hub)
        self.assertEqual(s["status"], "partial")
        self.assertEqual(s["coverage_pct"], 0)
        self.assertTrue(s["has_briefing"])
        self.assertEqual(s["headline"], "Deal agreed")

    def test_tail_only_overlap_silence_and_reset(self):
        self.index.set_media_meta(self.SID, duration_s=600)
        self.hub.publish([_turn(self.SID, "last", 590, 600), _turn(self.SID, "overlap", 595, 603),
                          {"type": "briefing", "session": self.SID, "headline": "A summary"}])
        s = self.summary()
        self.assertEqual((s["coverage_pct"], s["coverage_s"], s["speech_s"], s["status"]), (2, 10, 10, "partial"))
        self.assertEqual((s["resume_at"], s["next_gap"]), (600, 0))
        self.hub.publish([{"type": "audio.processed", "session": self.SID,
                           "intervals": [[-5, 70], [60, 250], [300, 590]]}])
        s = self.summary()
        self.assertEqual((s["coverage_s"], s["speech_s"], s["next_gap"]), (550, 10, 250))
        self.assertEqual(s["coverage"], [[0, 250], [300, 600]])
        self.hub.publish([{"type": "session.reset", "session": self.SID}])
        self.assertEqual(self.summary()["coverage"], [])

    def test_provisional_and_deferred_checks_do_not_finish_a_session(self):
        self.index.set_media_meta(self.SID, duration_s=60)
        self.hub.publish([_turn(self.SID, "t", 0, 60),
                          _claim(self.SID, "a", "t", "A"), _claim(self.SID, "b", "t", "B"),
                          _check(self.SID, "a", "supported", final=False),
                          _check(self.SID, "b", "unverified", budget_capped=True, on_demand_ready=True)])
        s = self.summary()
        self.assertEqual((s["status"], s["checks_done"], s["checks_total"]), ("partial", 0, 2))
        self.assertEqual((s["checks_provisional"], s["checks_deferred"], s["checks_pending"]), (1, 1, 2))
        self.assertEqual((s["verdicts"]["supported"], s["verdicts"]["unverified"]), (0, 0))
        self.hub.publish([_check(self.SID, "a", "supported"), _check(self.SID, "b", "unverified")])
        self.assertEqual(self.summary()["status"], "complete")

    def test_unavailable_checker_is_not_a_final_unverified_verdict(self):
        from despatch.factcheck.messages import check_message
        self.hub.publish([_turn(self.SID, "t", 0, 60), _claim(self.SID, "a", "t", "A"),
                          _check(self.SID, "a", "unverified", summary=check_message("unavailable", "es"))])
        s = self.summary()
        self.assertEqual((s["checks_failed"], s["checks_pending"], s["verdicts"]["unverified"]), (1, 1, 0))

    def test_an_active_job_or_listening_reads_as_analysing(self):
        self.hub.publish([_turn(self.SID, "t_0001", 0.0, 30.0)])
        self.assertEqual(self.summary(active_job_id="job_1")["status"], "analysing")
        self.assertEqual(self.summary(active_job_id="job_1")["active_job_id"], "job_1")
        self.assertEqual(self.summary(is_listening=True)["status"], "analysing")

    def test_verdict_counts_and_check_progress(self):
        statuses = ["supported", "contradicted", "misleading", "context", "unverified", "checking"]
        events = [_turn(self.SID, "t_0001", 0.0, 60.0)]
        for i, status in enumerate(statuses):
            cid = f"c_{i}"
            events += [_claim(self.SID, cid, "t_0001", f"Claim number {i}"), _check(self.SID, cid, status)]
        events.append(_claim(self.SID, "c_unchecked", "t_0001", "Nobody checked this yet"))
        self.hub.publish(events)
        s = self.summary()
        self.assertEqual(s["verdicts"], dict.fromkeys(statuses, 1))
        self.assertEqual(s["claims"], 7)
        self.assertEqual(s["checks_total"], 7)
        self.assertEqual(s["checks_done"], 5)              # "checking" is not done yet

    def test_top_speakers_skip_the_chair_and_topics_rank_by_claims(self):
        events = [
            _turn(self.SID, "t_0001", 0, 5, speaker="Madam Chair", key="madam-chair", side="chair"),
            _turn(self.SID, "t_0002", 5, 20, speaker="Ada Lovelace", key="ada-lovelace"),
            _turn(self.SID, "t_0003", 20, 40, speaker="Bea Brown", key="bea-brown", side="opposition"),
            _turn(self.SID, "t_0004", 40, 60, speaker="Ada Lovelace", key="ada-lovelace"),
            {"type": "speaker", "session": self.SID, "id": "ada-lovelace", "name": "Ada Lovelace",
             "party": "Analytical Party", "photo": "/faces/ada.jpg"},
            _claim(self.SID, "c_1", "t_0002", "Housing costs rose", topic="Housing", topic_id="housing"),
            _claim(self.SID, "c_2", "t_0003", "Rents doubled", topic="Housing", topic_id="housing"),
            _claim(self.SID, "c_3", "t_0004", "Exports grew", topic="Trade", topic_id="trade"),
            {"type": "topic", "session": self.SID, "id": "housing", "title": "Housing and rents"},
        ]
        self.hub.publish(events)
        s = self.summary()
        self.assertEqual([sp["id"] for sp in s["speakers"]], ["ada-lovelace", "bea-brown"])
        self.assertEqual(s["speakers"][0], {"id": "ada-lovelace", "name": "Ada Lovelace", "photo": "/faces/ada.jpg",
                                            "party": "Analytical Party"})
        self.assertEqual(s["topics"], ["Housing and rents", "Trade"])

    def test_headline_falls_back_to_the_latest_insight(self):
        self.hub.publish([
            _turn(self.SID, "t_0001", 0, 20), _turn(self.SID, "t_0002", 30, 50),
            {"type": "insight", "session": self.SID, "id": "t_0002", "turn_id": "t_0002", "headline": "Later point"},
            {"type": "insight", "session": self.SID, "id": "t_0001", "turn_id": "t_0001", "headline": "Early point"},
        ])
        self.assertEqual(self.summary()["headline"], "Later point")
        self.hub.publish([{"type": "briefing", "session": self.SID, "id": "briefing", "headline": "The briefing"}])
        self.assertEqual(self.summary()["headline"], "The briefing")


class ArchiveSyncTests(unittest.TestCase):
    def setUp(self):
        self.index = ArchiveIndex(":memory:")
        self.addCleanup(self.index.close)
        self.a, self.b = _cfg("2026-12-01-a"), _cfg("2026-12-01-b")
        self.cfgs = {self.a.id: self.a, self.b.id: self.b}

    def turns(self, sid):
        row = self.index._db.execute("SELECT turns FROM session_summary WHERE session_id = ?", (sid,)).fetchone()
        return row[0] if row else None

    def test_new_events_only_reindex_the_sitting_they_touch(self):
        hub = Hub()
        hub.publish([_turn(self.a.id, "t_0001", 0, 10), _turn(self.b.id, "t_0001", 0, 10)])
        self.index.sync_from_hub(hub, self.cfgs)
        self.assertEqual((self.turns(self.a.id), self.turns(self.b.id)), (1, 1))

        with patch.object(self.index, "_index_session", wraps=self.index._index_session) as spy:
            self.index.sync_from_hub(hub, self.cfgs)
            spy.assert_not_called()                       # nothing new: nothing re-read
            hub.publish([_turn(self.a.id, "t_0002", 10, 20)])
            self.index.sync_from_hub(hub, self.cfgs)
            self.assertEqual([c.args[0] for c in spy.call_args_list], [self.a.id])
        self.assertEqual((self.turns(self.a.id), self.turns(self.b.id)), (2, 1))

        edited = {**self.cfgs, self.b.id: _cfg(self.b.id, title="Renamed sitting")}
        with patch.object(self.index, "_index_session", wraps=self.index._index_session) as spy:
            self.index.sync_from_hub(hub, edited)        # a changed config re-reads that sitting too
            self.assertEqual([c.args[0] for c in spy.call_args_list], [self.b.id])

    def test_a_replaced_or_shorter_hub_rebuilds_everything(self):
        first = Hub()
        first.publish([_turn(self.a.id, "t_0001", 0, 10), _turn(self.a.id, "t_0002", 10, 20),
                       _turn(self.b.id, "t_0001", 0, 10)])
        self.index.sync_from_hub(first, self.cfgs)
        self.assertEqual((self.turns(self.a.id), self.turns(self.b.id)), (2, 1))

        second = Hub()                                   # a restarted server with a new log
        second.publish([_turn(self.a.id, "t_0009", 0, 10)])
        self.index.sync_from_hub(second, self.cfgs)
        self.assertEqual((self.turns(self.a.id), self.turns(self.b.id)), (1, 0))

        events = [_turn(self.a.id, f"t_000{i}", 10 * i, 10 * i + 10) for i in (1, 2, 3)]
        fake = SimpleNamespace(events=list(events), seq=3, sessions={})
        self.index.sync_from_hub(fake, self.cfgs)
        self.assertEqual(self.turns(self.a.id), 3)
        fake.events, fake.seq = events[:1], 1            # the same hub, truncated
        self.index.sync_from_hub(fake, self.cfgs)
        self.assertEqual(self.turns(self.a.id), 1)


# ------------------------------------------------------------------------------------------ the HTTP desk
class _Desk(unittest.TestCase):
    """A temporary _local and fresh hub / archive / media store / jobs, patched into server."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.imported = self.root / "_local/sessions"
        self.video_dir = self.root / "_local/video"
        self.video_dir.mkdir(parents=True)
        self.thumbs = self.root / "_local/thumbs"
        self.faces = self.root / "_local/faces"
        self.hub = Hub()
        self.archive = ArchiveIndex(":memory:")
        self.addCleanup(self.archive.close)
        self.media = MediaStore(thumbs_dir=self.thumbs, faces_dir=self.faces)
        self.jobs = JobManager(max_concurrent=2)
        for p in (patch.object(sessions, "IMPORTED", self.imported),
                  patch.object(sessions, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "ROOT", self.root),
                  patch.object(catalog, "VIDEO_DIR", self.video_dir),
                  patch.object(server, "hub", self.hub),
                  patch.object(server, "archive", self.archive),
                  patch.object(server, "media_store", self.media),
                  patch.object(server, "jobs", self.jobs),
                  patch.object(server, "runtimes", {}),
                  patch.object(server, "http_client", None),
                  patch.object(storage, "_ffmpeg_bin", lambda: None),     # no real ffmpeg on fake media
                  patch.object(storage, "_ffprobe_bin", lambda: None),
                  patch.dict("os.environ", {"DESPATCH_FACTCHECK": "0", "DESPATCH_TRANSLATE": "0"})):
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(server.api)

    def add_session(self, sid, *, video="", video_bytes=b"media", **overrides) -> SessionConfig:
        cfg = _cfg(sid, video=video, **overrides)
        cfg.save()
        if video and video_bytes is not None:
            (self.video_dir / video).write_bytes(video_bytes)
        return cfg

    def listed(self) -> dict:
        res = self.client.get("/live/sessions")
        self.assertEqual(res.status_code, 200, res.text)
        return {s["id"]: s for s in res.json()["sessions"]}


class SessionListTests(_Desk):
    def test_every_sitting_carries_its_summary_and_desk_fields(self):
        cfg = self.add_session("2026-12-01-upload-listed", video="upload_listed.mp4", workspace_id="newsroom",
                               context_bias=("Lovelace", "Babbage"))
        self.archive.set_media_meta(cfg.id, duration_s=200.0, workspace_id="newsroom")
        self.hub.publish([_turn(cfg.id, "t_0001", 0.0, 40.0)])
        listed = self.listed()
        self.assertIn(CAMERON.id, listed)
        for sid, item in listed.items():
            with self.subTest(sid=sid):
                for key in ("summary", "source_kind", "workspace_id", "briefing", "context_bias"):
                    self.assertIn(key, item)
                self.assertIsInstance(item["summary"], dict)
                self.assertIn(item["summary"]["status"], ("empty", "partial", "complete", "analysing"))
        mine = listed[cfg.id]
        self.assertEqual((mine["source_kind"], mine["workspace_id"]), ("upload", "newsroom"))
        self.assertEqual(mine["briefing"], "A neutral briefing.")
        self.assertEqual(mine["context_bias"], ["Lovelace", "Babbage"])
        self.assertEqual(mine["summary"]["status"], "partial")
        self.assertEqual((mine["summary"]["turns"], mine["summary"]["coverage_pct"]), (1, 20))
        self.assertEqual(listed[CAMERON.id]["source_kind"], "builtin")
        self.assertEqual(listed[CAMERON.id]["summary"]["status"], "empty")


class StartupBackfillTests(_Desk):
    def test_backfills_available_recordings_once_and_skips_missing_media(self):
        available = self.add_session("2026-12-01-upload-backfill", video="available.mp4", start_at=12.0)
        missing = self.add_session("2026-12-01-upload-missing", video="missing.mp4", video_bytes=None)
        probe = AsyncMock(return_value=123.4)
        extract = AsyncMock(return_value="/thumbs/test.jpg")

        with patch.object(self.media, "probe_duration", probe), \
                patch.object(self.media, "extract_thumbnail", extract):
            asyncio.run(server._backfill_media_meta())

        meta = self.archive.get_media_meta(available.id)
        self.assertIsNotNone(meta)
        self.assertEqual((meta["duration_s"], meta["thumbnail"]), (123.4, "/thumbs/test.jpg"))
        self.assertIsNone(self.archive.get_media_meta(missing.id))
        probe.assert_awaited_once_with(available.video_path)
        extract.assert_awaited_once_with(available.video_path, available.id, seek_s=12.0)

        probe.reset_mock()
        extract.reset_mock()
        with patch.object(self.media, "probe_duration", probe), \
                patch.object(self.media, "extract_thumbnail", extract):
            asyncio.run(server._backfill_media_meta())
        probe.assert_not_called()
        extract.assert_not_called()


class UploadDeskTests(_Desk):
    def upload(self, client=None, **form):
        return (client or self.client).post(
            "/live/upload", files={"file": ("Budget night.mp4", b"\x00\x00\x00\x18ftypmp42" + b"v" * 64,
                                            "application/octet-stream")}, data=form)

    def test_recording_date_is_not_the_upload_date_and_filters_search(self):
        from despatch.factcheck.asof import effective_as_of
        from despatch.factcheck.worker import search_results

        res = self.upload(as_of="2019-01-15")
        self.assertEqual(res.status_code, 200, res.text)
        cfg = sessions.all_sessions()[res.json()["session"]]
        cutoff = effective_as_of({}, cfg)
        self.assertEqual(cutoff.date, "2019-01-15")
        self.assertFalse(cutoff.live)
        self.assertNotEqual(cfg.date, cfg.as_of)
        self.assertEqual(self.listed()[cfg.id]["event_date"], "2019-01-15")
        entries = {day: {"url": f"https://www.ons.gov.uk/{day}", "date": day}
                   for day in ("2019-01-15", "2019-01-16")}
        response = SimpleNamespace(model_dump=lambda **kw: {"outputs": [
            {"type": "tool.execution", "name": "web_search", "info": {"result": json.dumps(entries)}}]})
        self.assertEqual([r["date"] for r in search_results(response, as_of=cutoff)], ["2019-01-15"])
        for fmt in ("md", "html", "email", "briefing_html"):
            report = self.client.get(f"/live/sessions/{cfg.id}/export?format={fmt}")
            self.assertIn("2019-01-15", report.text)

    def test_invalid_dates_are_rejected_before_saving_media(self):
        for fields in ({"as_of": "2019-02-29"}, {"as_of": "2019-1-01"}, {"as_of": "2999-04-04"},
                       {"evidence_mode": "historical"}, {"evidence_mode": "other"}):
            self.assertEqual(self.upload(**fields).status_code, 400, fields)
        self.assertEqual(list(self.video_dir.iterdir()), [])

    def test_upload_keeps_every_desk_field_in_live_mode(self):
        res = self.upload(title="Budget night", layout="split", question="  Should the budget pass?  ",
                          stance_for="Backs it", stance_against="Opposes it", briefing="  Custom context.  ",
                          context_bias="Reeves, OBR\nfiscal rules, OBR", mode="live")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["mode"], "live")
        self.assertIsNone(body["job_id"])
        self.assertEqual(self.jobs.list_jobs(), [])
        cfg = sessions.all_sessions()[body["session"]]
        self.assertEqual(cfg.layout, "split")
        self.assertEqual(cfg.format, "debate")
        self.assertEqual(cfg.question, "Should the budget pass?")
        self.assertEqual(cfg.stance_labels, ("Backs it", "Opposes it"))
        self.assertEqual(cfg.briefing, "Custom context.")
        self.assertEqual(cfg.context_bias, ("Reeves", "OBR", "fiscal rules"))
        self.assertEqual(cfg.source_kind, "upload")
        self.assertIsNotNone(self.archive.get_media_meta(cfg.id))      # media meta recorded (in memory)

    def test_an_unknown_mode_is_refused_before_anything_is_saved(self):
        res = self.upload(mode="turbo")
        self.assertEqual(res.status_code, 400)
        self.assertIn("mode", res.json()["error"])
        self.assertEqual(list(self.video_dir.iterdir()), [])
        self.assertEqual(sessions.load_imported(), {})

    def test_pending_references_survive_reload_and_require_matching_receipts_or_explicit_skip(self):
        with (patch.object(server, "run_batch_analysis", AsyncMock(return_value={"turns": 2})) as run,
              patch.object(server.grounding, "DOCS_DIR", self.root / "docs"), TestClient(server.api) as client):
            for skip in (True, False):
                response = self.upload(client, mode="batch", pending_references=2)
                sid = response.json()["session"]
                path = f"/live/sessions/{sid}/analyse"
                self.assertIsNone(response.json()["job_id"])
                self.assertEqual(sessions.load_imported()[sid].pending_references, 2)
                ids = [client.post(f"/live/sessions/{sid}/docs", json={"label": label, "text": label * 30})
                       .json()["doc"]["id"] for label in ("first", "second")]
                for payload in ({}, {"reference_ids": ids[:1]}, {"reference_ids": [ids[0], "foreign"]},
                                {"reference_ids": [ids[0]] * 2}, {"continue_without_references": "false"}):
                    res = client.post(path, json=payload)
                    self.assertEqual((res.status_code, res.json()["code"]), (409, "references_pending"))
                run.assert_not_called()
                body = {"continue_without_references": True} if skip else {"reference_ids": ids}
                res = client.post(path, json=body)
                self.assertEqual(res.status_code, 200, res.text)
                _wait_until(lambda: self.jobs.get(res.json()["job_id"])["state"] == "ready")
                run.assert_awaited_once()
                self.assertEqual(sessions.load_imported()[sid].pending_references, 0)
                run.reset_mock()

    def test_reference_removed_while_queued_keeps_the_hold_and_prevents_analysis(self):
        cfg = self.add_session("pending", video="recording.mp4", pending_references=1)
        with (patch.object(server, "run_batch_analysis", AsyncMock()) as run,
              patch.object(server.grounding, "list_documents", side_effect=[[{"id": "a"}], []]),
              self.assertLogs("despatch.live.jobs", "WARNING"), TestClient(server.api) as client):
            response = client.post("/live/sessions/pending/analyse", json={"reference_ids": ["a"]})
            self.assertEqual(response.status_code, 200, response.text)
            _wait_until(lambda: self.jobs.get(response.json()["job_id"])["state"] == "failed")
            run.assert_not_called()
        self.assertEqual(sessions.load_imported()[cfg.id].pending_references, 1)

    def test_batch_mode_starts_and_records_a_job(self):
        finished = threading.Event()
        seen = {}

        async def fake_batch(rt, *, on_progress, portraits, auto_briefing):
            seen.update(session=rt.cfg.id, portraits=portraits, auto_briefing=auto_briefing)
            on_progress("transcribing", 0.3, "Transcribing")
            finished.set()
            return {"session": rt.cfg.id, "turns": 3, "claims": 1, "briefing": True}

        async def fake_runtime(session):
            return SimpleNamespace(cfg=sessions.all_sessions()[session])

        with patch.object(server, "run_batch_analysis", fake_batch), patch.object(server, "runtime", fake_runtime), \
                TestClient(server.api) as client:
            res = self.upload(client, mode="batch")
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual(body["mode"], "batch")
            self.assertTrue(body["job_id"])
            job = self.jobs.get(body["job_id"])
            self.assertIsNotNone(job)
            self.assertEqual((job["kind"], job["session"]), ("batch_analyse", body["session"]))
            self.assertTrue(finished.wait(5))
            _wait_until(lambda: self.jobs.get(body["job_id"])["state"] == "ready", message="batch job ready")
            listed = client.get("/live/jobs").json()["jobs"]
            self.assertEqual([j["id"] for j in listed], [body["job_id"]])
            self.assertEqual(listed[0]["state"], "ready")
            self.assertEqual(listed[0]["result"]["turns"], 3)
        self.assertEqual(seen, {"session": body["session"], "portraits": True, "auto_briefing": True})


class PatchSessionTests(_Desk):
    SID = "2026-12-01-upload-editable"

    def setUp(self):
        super().setUp()
        self.add_session(self.SID, video="upload_editable.mp4")

    def test_failed_cutoff_write_keeps_previous_date_and_verdict(self):
        self.hub.publish([_claim(self.SID, "c_1", "t_1", "Budget grew"), _check(self.SID, "c_1", "supported")])
        with patch.object(self.hub, "_append_durable", side_effect=OSError("disk full")):
            res = self.client.patch(f"/live/sessions/{self.SID}", json={"as_of": "2019-01-15"})
        self.assertEqual(res.status_code, 500)
        self.assertIsNone(sessions.all_sessions()[self.SID].as_of)
        self.assertEqual(self.hub.sessions[self.SID].checks["c_1"]["status"], "supported")

    def test_cutoff_change_rejects_late_results_and_retains_the_transcript(self):
        from despatch.factcheck.asof import effective_as_of
        from despatch.factcheck.worker import initial_check

        path = f"/live/sessions/{self.SID}"
        claim = _claim(self.SID, "c_1", "t_1", "Budget grew")
        old = initial_check(claim, sessions.all_sessions()[self.SID])
        self.hub.publish([_turn(self.SID, "t_1", 0, 5), claim, {**old, **_check(self.SID, "c_1", "supported")},
                          {"type": "briefing", "session": self.SID, "headline": "Old finding"}])
        res = self.client.patch(path, json={"as_of": "2019-01-15"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["as_of"], "2019-01-15")
        self.assertEqual(res.json()["evidence_mode"], "historical")
        self.hub.publish([{**old, **_check(self.SID, "c_1", "supported"), "revision": 50},
                          _check(self.SID, "c_1", "supported")])
        st = self.hub.sessions[self.SID]
        self.assertFalse(st.checks)
        self.assertTrue(st.turns and st.claims)
        self.assertIsNone(st.briefing)
        self.assertFalse(server.fold(self.hub.events)["checks"])
        self.assertEqual(self.listed()[self.SID]["summary"]["checks_done"], 0)
        fresh = initial_check(claim, sessions.all_sessions()[self.SID])
        self.hub.publish([{**fresh, **_check(self.SID, "c_1", "context")}])
        self.client.patch(path, json={"as_of": "2019-01-15"})
        self.assertEqual(st.checks["c_1"]["status"], "context")
        current = self.client.patch(path, json={"evidence_mode": "current"}).json()
        self.assertEqual(current["event_date"], "2019-01-15")
        self.assertEqual(current["evidence_mode"], "current")
        self.assertGreater(current["evidence_cutoff"], "2019-01-15")
        cfg = sessions.all_sessions()[self.SID]
        self.assertEqual(effective_as_of(claim, cfg).date, current["evidence_cutoff"])
        self.assertEqual(self.client.patch(path, json={"title": "Renamed"}).json()["evidence_cutoff"],
                         current["evidence_cutoff"])
        self.assertFalse(st.checks)
        cleared = self.client.patch(path, json={"as_of": None}).json()
        self.assertEqual(cleared["evidence_mode"], "unknown")
        self.assertIsNone(cleared["event_date"])
        self.assertEqual(cleared["evidence_cutoff"], cleared["date"])
        dossier = self.client.get(path + "/export?format=json").json()
        imported = self.client.post("/live/sessions/import-dossier", json=dossier).json()["session"]
        self.assertFalse(self.hub.sessions[imported].checks)
        self.assertTrue(self.hub.sessions[imported].turns)
        self.assertEqual(self.hub.sessions[imported].evidence_cutoff, cleared["date"])

    def test_edits_are_saved_and_listed(self):
        res = self.client.patch(f"/live/sessions/{self.SID}", json={
            "title": "  Edited   title ", "layout": "split", "briefing": " New briefing. ",
            "question": " Is it fair? ", "context_bias": ["alpha", "beta", "alpha", " "]})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual((body["title"], body["layout"], body["briefing"], body["question"]),
                         ("Edited title", "split", "New briefing.", "Is it fair?"))
        self.assertEqual(body["context_bias"], ["alpha", "beta"])
        self.assertIn("summary", body)
        saved = json.loads((self.imported / f"{self.SID}.json").read_text())
        self.assertEqual((saved["title"], saved["layout"], saved["briefing"], saved["question"]),
                         ("Edited title", "split", "New briefing.", "Is it fair?"))
        self.assertEqual(saved["context_bias"], ["alpha", "beta"])
        listed = self.listed()[self.SID]
        self.assertEqual((listed["title"], listed["layout"], listed["briefing"], listed["question"],
                          listed["context_bias"]), ("Edited title", "split", "New briefing.", "Is it fair?",
                                                    ["alpha", "beta"]))
        # a comma-separated string and a cleared question
        res = self.client.patch(f"/live/sessions/{self.SID}", json={"context_bias": "x, y", "question": None})
        self.assertEqual(res.status_code, 200, res.text)
        cfg = sessions.all_sessions()[self.SID]
        self.assertEqual((cfg.context_bias, cfg.question), (("x", "y"), None))

    def test_refuses_builtin_unknown_and_invalid_edits(self):
        self.assertEqual(self.client.patch(f"/live/sessions/{CAMERON.id}", json={"title": "Hacked"}).status_code, 403)
        self.assertEqual(self.client.patch("/live/sessions/no-such-sitting", json={"title": "X"}).status_code, 404)
        before = (self.imported / f"{self.SID}.json").read_text()
        for body in ({"title": ""}, {"title": "x" * 81}, {"as_of": "2019-02-29"}, {"as_of": 20190115},
                     {"evidence_mode": "historical"}, {"title": 5}, {"layout": "triple"}, {"briefing": 12},
                     {"briefing": "x" * 20_001}, {"question": 3}, {"context_bias": 7}, {"format": "rally"},
                     {"stance_labels": ["only one"]}, {"source_language": "fr"}):
            with self.subTest(body=body):
                self.assertEqual(self.client.patch(f"/live/sessions/{self.SID}", json=body).status_code, 400)
        res = self.client.patch(f"/live/sessions/{self.SID}", content=b"[1, 2]",
                                headers={"content-type": "application/json"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual((self.imported / f"{self.SID}.json").read_text(), before)


class DeleteSessionTests(_Desk):
    def setUp(self):
        super().setUp()
        docs = patch.object(grounding, "DOCS_DIR", self.root / "_local/docs")
        docs.start()
        self.addCleanup(docs.stop)
        bills = patch.object(server.bill_intake, "forget_session")
        bills.start()
        self.addCleanup(bills.stop)

    def make_files(self, cfg):
        self.thumbs.mkdir(parents=True, exist_ok=True)
        self.media.thumb_path(cfg.id).write_bytes(b"jpeg")
        face_dir = self.faces / cfg.id
        face_dir.mkdir(parents=True, exist_ok=True)
        (face_dir / "speaker_1.jpg").write_bytes(b"face")
        self.archive.set_media_meta(cfg.id, duration_s=100.0, thumbnail=self.media.thumb_url(cfg.id))
        self.hub.publish([_turn(cfg.id, "t_0001", 0, 10, text="Deletable words here")])
        self.archive.sync_from_hub(self.hub, sessions.all_sessions())

    def rows(self, sid):
        db = self.archive._db
        return sum(db.execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (sid,)).fetchone()[0]
                   for table in ("session_meta", "session_summary", "search_docs", "search_items"))

    def test_removes_the_archive_entry_and_unshared_media(self):
        cfg = self.add_session("2026-12-01-upload-doomed", video="upload_doomed.mp4")
        self.make_files(cfg)
        self.assertGreater(self.rows(cfg.id), 0)
        res = self.client.delete(f"/live/sessions/{cfg.id}")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["deleted"], cfg.id)
        self.assertEqual(res.json()["removal"]["recording"], "exclusive")
        self.assertFalse(res.json()["removal"]["purge"])
        self.assertFalse((self.imported / f"{cfg.id}.json").exists())
        self.assertFalse((self.video_dir / cfg.video).exists())
        self.assertFalse(self.media.thumb_path(cfg.id).exists())
        self.assertFalse((self.faces / cfg.id).exists())
        self.assertEqual(self.rows(cfg.id), 0)
        self.assertNotIn(cfg.id, self.listed())
        self.assertEqual(self.client.get("/live/search", params={"q": "Deletable"}).json()["sittings"], [])
        self.archive.sync_from_hub(self.hub, sessions.all_sessions())
        self.assertEqual(self.rows(cfg.id), 0)
        self.assertNotIn(cfg.id, self.listed())

    def test_preview_and_removal_describe_what_remains_after_restart(self):
        cfg = self.add_session("2026-12-01-upload-retained")
        path = f"/live/sessions/{cfg.id}"
        log = self.root / "events.jsonl"
        server.hub = self.hub = Hub(log)
        self.addCleanup(self.hub._log.close)
        self.make_files(cfg)
        record = grounding.add_document(cfg.id, label="Private", text="Private reference document text.")
        backup = self.root / "_local/backups/snapshot"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b"existing backup")
        before = log.read_bytes()
        preview = self.client.get(f"{path}/removal")
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json(), {
            "scope": "archive", "purge": False, "recording": "none", "listed_reference_documents": 1,
            "retained": ["reference_files", "event_history", "backups"],
        })
        self.assertEqual(log.read_bytes(), before)
        self.assertIn(cfg.id, self.listed())
        self.assertEqual(self.client.delete(path).json()["removal"], preview.json())
        self.assertEqual(self.client.delete(f"{path}/docs/{record['id']}").status_code, 404)
        self.assertEqual(grounding.list_documents(cfg.id), [record])
        self.assertEqual(backup.read_bytes(), b"existing backup")
        restored = Hub(log)
        self.addCleanup(restored._log.close)
        self.assertEqual(restored.state(cfg.id)["turns"], [])
        self.assertIn("Deletable words here", log.read_text())

    def test_reference_documents_can_be_removed_before_the_sitting(self):
        cfg = self.add_session("2026-12-01-upload-doc-first")
        path = f"/live/sessions/{cfg.id}"
        record = grounding.add_document(cfg.id, label="Note", text="Separate reference document.")
        self.assertEqual(self.client.delete(f"{path}/docs/{record['id']}").status_code, 200)
        self.assertEqual(self.client.get(f"{path}/removal").json()["listed_reference_documents"], 0)
        self.assertEqual(self.client.delete(path).status_code, 200)
        self.assertEqual(grounding.list_documents(cfg.id), [])

    def test_config_removal_failure_does_not_report_success_or_discard_analysis(self):
        cfg = self.add_session("2026-12-01-upload-locked", video="locked.mp4")
        self.make_files(cfg)
        with patch.object(Path, "unlink", side_effect=PermissionError("read-only")):
            res = self.client.delete(f"/live/sessions/{cfg.id}")
        self.assertEqual(res.status_code, 500)
        self.assertIn(cfg.id, self.listed())
        self.assertTrue(self.hub.state(cfg.id)["turns"])
        self.assertTrue(cfg.video_path.exists())

    def test_refuses_builtin_and_unknown_sittings(self):
        self.assertEqual(self.client.get(f"/live/sessions/{CAMERON.id}/removal").status_code, 403)
        self.assertEqual(self.client.get("/live/sessions/no-such-sitting/removal").status_code, 404)
        self.assertEqual(self.client.delete(f"/live/sessions/{CAMERON.id}").status_code, 403)
        self.assertEqual(self.client.delete("/live/sessions/no-such-sitting").status_code, 404)

    def test_a_shared_recording_stays_until_its_last_sitting_goes(self):
        first = self.add_session("2026-12-01-upload-first", video="upload_shared.mp4")
        second = self.add_session("2026-12-01-upload-second", video="upload_shared.mp4")
        self.assertEqual(self.client.get(f"/live/sessions/{first.id}/removal").json()["recording"], "shared")
        self.assertEqual(self.client.delete(f"/live/sessions/{first.id}").json()["removal"]["recording"], "shared")
        self.assertTrue((self.video_dir / "upload_shared.mp4").exists())
        self.assertEqual(self.client.get(f"/live/sessions/{second.id}/removal").json()["recording"], "exclusive")
        self.assertEqual(self.client.delete(f"/live/sessions/{second.id}").status_code, 200)
        self.assertFalse((self.video_dir / "upload_shared.mp4").exists())

    def test_never_deletes_outside_the_video_folder(self):
        outside = self.root / "_local/escape.mp4"
        outside.write_bytes(b"precious")
        store = MediaStore(video_dir=self.video_dir, thumbs_dir=self.thumbs, faces_dir=self.faces,
                           sessions_dir=self.imported)
        for video in ("../escape.mp4", str(outside), ".."):
            with self.subTest(video=video):
                store.delete_session_files(_cfg("2026-12-01-escape", video=video), [])
                self.assertEqual(outside.read_bytes(), b"precious")
        self.assertTrue(self.video_dir.is_dir())


class SearchTests(_Desk):
    def setUp(self):
        super().setUp()
        self.en = self.add_session("2026-12-01-budget", title="Budget statement", date="2026-12-01")
        self.es = self.add_session("2026-11-20-vivienda", title="Debate sobre vivienda", date="2026-11-20",
                                   source_language="es", country="es", timezone="Europe/Madrid")
        self.zh = self.add_session("2026-03-06-zh", title="经济主题记者会", date="2026-03-06",
                                   source_language="zh", country="cn", timezone="Asia/Shanghai")
        ada = {"type": "speaker", "id": "ada-lovelace", "name": "Ada Lovelace", "party": "Analytical Party",
               "photo": "/faces/ada.jpg"}
        self.hub.publish([
            {**ada, "session": self.en.id},
            _turn(self.en.id, "t_0001", 30, 60, text="Inflation fell to two percent, said Ada."),
            _turn(self.en.id, "t_0002", 60, 90, speaker="Bea Brown", key="bea-brown", side="opposition",
                  text="Unemployment is at a record low."),
            _claim(self.en.id, "c_1", "t_0001", "Inflation fell to two percent", t_audio=42.5),
            _check(self.en.id, "c_1", "contradicted"),
            _claim(self.en.id, "c_2", "t_0002", "Unemployment is at a record low", speaker="Bea Brown",
                   key="bea-brown", t_audio=71.0),
            _check(self.en.id, "c_2", "supported"),
            {**ada, "session": self.es.id},
            _turn(self.es.id, "t_0001", 5, 25, text="Inflation doubled under the last government."),
            _claim(self.es.id, "c_9", "t_0001", "Inflation doubled under the last government", t_audio=12.0),
            _check(self.es.id, "c_9", "misleading"),
            _turn(self.zh.id, "t_0001", 0, 20, speaker="郑栅洁", key="郑栅洁", text="我们讨论经济发展和就业。"),
        ])

    def search(self, **params):
        res = self.client.get("/live/search", params=params)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_matches_sittings_claims_and_speakers(self):
        out = self.search(q="inflation")
        claims = {c["claim_id"]: c for c in out["claims"]}
        self.assertEqual(set(claims), {"c_1", "c_9"})
        self.assertEqual((claims["c_1"]["t_audio"], claims["c_1"]["verdict"], claims["c_1"]["session_id"]),
                         (42.5, "contradicted", self.en.id))
        self.assertEqual(claims["c_1"]["session_title"], "Budget statement")
        self.assertEqual((claims["c_9"]["t_audio"], claims["c_9"]["lang"]), (12.0, "es"))
        self.assertEqual({s["session_id"] for s in out["sittings"]}, {self.en.id, self.es.id})
        ada = next(s for s in out["speakers"] if s["speaker_key"] == "ada-lovelace")
        self.assertEqual(ada["name"], "Ada Lovelace")
        self.assertEqual(ada["photo"], "/faces/ada.jpg")
        self.assertEqual(ada["claims_count"], 2)
        self.assertEqual({s["session_id"] for s in ada["sittings"]}, {self.en.id, self.es.id})
        self.assertEqual((ada["verdicts"]["contradicted"], ada["verdicts"]["misleading"]), (1, 1))

        titled = self.search(q="budget")
        self.assertTrue(next(s for s in titled["sittings"] if s["session_id"] == self.en.id)["matched_title"])

    def test_verdict_and_language_filters(self):
        out = self.search(q="inflation", verdict="contradicted")
        self.assertEqual([c["claim_id"] for c in out["claims"]], ["c_1"])
        self.assertEqual([s["session_id"] for s in out["sittings"]], [self.en.id])
        self.assertEqual([c["claim_id"] for c in self.search(verdict="supported")["claims"]], ["c_2"])
        es = self.search(q="inflation", lang="es")
        self.assertEqual([c["claim_id"] for c in es["claims"]], ["c_9"])
        self.assertEqual({s["session_id"] for s in es["sittings"]}, {self.es.id})

    def test_punctuation_never_reaches_the_query_syntax(self):
        for q in ("?", "*", '"', "'", ":", "-", '?*"\':-', "inflation?*\"':-", 'NEAR("a"', "a OR", "(", "^",
                  "inflation AND", "\\", "%", "_"):
            with self.subTest(q=q):
                out = self.search(q=q)
                self.assertEqual(set(out), {"query", "sittings", "claims", "speakers"})
        self.assertEqual({c["claim_id"] for c in self.search(q="inflation?*\"':-")["claims"]}, {"c_1", "c_9"})

    def test_cjk_substring_search(self):
        for q in ("经济", "经济发展", "就业"):
            with self.subTest(q=q):
                out = self.search(q=q)
                self.assertIn(self.zh.id, [s["session_id"] for s in out["sittings"]])
                self.assertIn("郑栅洁", [s["name"] for s in out["speakers"]])
        self.assertIn(self.zh.id, [s["session_id"] for s in self.search(q="记者会")["sittings"]])

    def test_unknown_cluster_speakers_never_merge_across_sittings(self):
        self.hub.publish([
            _turn(self.en.id, "t_u1", 95, 110, speaker="Unidentified speaker", key="cluster:speaker_1",
                  text="Tariffs will raise consumer costs."),
            _claim(self.en.id, "c_u1", "t_u1", "Tariffs raise costs", speaker="Unidentified speaker",
                   key="cluster:speaker_1", t_audio=98.0),
            _turn(self.es.id, "t_u2", 30, 45, speaker="Unidentified speaker", key="cluster:speaker_1",
                  text="Tariffs were debated last week."),
            _claim(self.es.id, "c_u2", "t_u2", "Tariffs were debated", speaker="Unidentified speaker",
                   key="cluster:speaker_1", t_audio=33.0),
        ])
        out = self.search(q="tariffs")
        self.assertEqual(len(out["speakers"]), 2)
        self.assertTrue(all(len(sp["sittings"]) == 1 for sp in out["speakers"]))


class BriefingFreshnessTests(_Desk):
    SID = "2026-12-01-freshness"

    def setUp(self):
        super().setUp()
        self.cfg = self.add_session(self.SID, title="Original title", as_of="2019-01-15")
        self.turn = _turn(self.SID, "t1", 1, 4, text="The fund is twelve million.")
        self.hub.publish([self.turn, _turn(self.SID, "t2", 5, 9, speaker="Bea", key="bea"),
                          _claim(self.SID, "c1", "t1", "twelve million")])
        self.writer = AsyncMock(side_effect=lambda reader, material: SimpleNamespace(
            model_dump=lambda: {"headline": "First" if "Ada Lovelace" in material else "Corrected",
                                "summary": "Committee report", "quotes": []}))
        for p in (patch("despatch.live.reader.write_briefing", self.writer),
                  patch.object(server.grounding, "DOCS_DIR", self.root / "docs")):
            p.start()
            self.addCleanup(p.stop)

    def post(self, **params):
        res = self.client.post("/live/briefing", params={"session": self.SID, **params})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_identity_and_late_results_invalidate_without_changing_turn_count(self):
        first = self.post(lang="en")
        self.hub.publish([_check(self.SID, "c1", "checking", final=False)])
        self.assertEqual(self.post()["version_id"], first["version_id"])
        self.hub.publish([{**self.turn, "speaker": "Clara", "speaker_key": "clara"}])
        corrected = self.post(lang="en")
        self.assertEqual(corrected["headline"], "Corrected")
        self.assertEqual(self.writer.await_count, 2)
        self.assertEqual(first["pending_checks"], 1)
        self.assertFalse(corrected["stale"])
        self.assertEqual(self.post()["version_id"], corrected["version_id"])
        self.hub.publish([_check(self.SID, "c1", "supported", conclusion="Late evidence")])
        saved = self.post(existing_only=True)
        self.assertTrue(saved["stale"])
        status = self.client.get(f"/live/briefing/status?session={self.SID}").json()
        self.assertEqual(status["version_id"], saved["version_id"])
        self.assertTrue(status["stale"])
        self.assertEqual(status["pending_checks"], 0)
        self.assertEqual(saved["pending_checks"], 0)
        self.assertEqual(self.writer.await_count, 2)
        self.assertTrue(self.client.get(f"/live/state?session={self.SID}&lang=en").json()["briefing"]["stale"])
        for fmt in ("md", "html", "email", "briefing_html", "docx"):
            res = self.client.get(f"/live/sessions/{self.SID}/export?format={fmt}")
            text = (zipfile.ZipFile(io.BytesIO(res.content)).read("word/document.xml").decode()
                    if fmt == "docx" else res.text)
            self.assertIn("Outdated briefing", text)
        latest = self.post()
        self.assertFalse(latest["stale"])
        self.assertEqual(self.writer.await_count, 3)
        self.assertIn("Late evidence", self.writer.await_args.args[1])
        self.assertIn(first["version_id"], latest["previous_versions"])
        self.client.patch(f"/live/sessions/{self.SID}", json={"title": "Later title"})
        path = f"/live/briefing/export?session={self.SID}&format=email&version="
        old = self.client.get(path + first["version_id"])
        self.assertEqual(old.status_code, 200, old.text)
        for part in ("Historical briefing", "Original title", "First", "Pending checks"):
            self.assertIn(part, old.text)
        for part in ("Late evidence", "Corrected", "Later title"):
            self.assertNotIn(part, old.text)
        self.assertEqual(self.client.get(path + "unknown").status_code, 404)
        self.hub.publish([{"type": "session.reset", "session": self.SID}])
        self.assertEqual(self.client.get(path + first["version_id"]).status_code, 404)

    def test_cutoff_hides_current_but_preserves_original_header_and_evidence(self):
        self.hub.publish([_check(self.SID, "c1", "supported", conclusion="Before the change")])
        saved = self.post()
        self.client.patch(f"/live/sessions/{self.SID}", json={"as_of": "2020-03-12"}).raise_for_status()
        self.assertEqual(self.client.get(f"/live/briefing/status?session={self.SID}").status_code, 204)
        new = self.post()
        self.assertIn(saved["version_id"], new["previous_versions"])
        self.assertEqual(new["pending_checks"], 1)
        path = f"/live/briefing/export?session={self.SID}&format=email"
        self.assertNotIn("Before the change", self.client.get(path).text)
        history = self.client.get(path + "&version=" + saved["version_id"])
        self.assertIn("Before the change", history.text)
        self.assertIn("2019-01-15", history.text)
        self.assertNotIn("2020-03-12", history.text)

    def test_sources_config_and_legacy_cache(self):
        self.hub.publish([{"type": "briefing", "session": self.SID, "id": "briefing", "headline": "Legacy",
                           "turns": 2, "until": 9}])
        self.assertTrue(self.post(existing_only=True)["stale"])
        check = _check(self.SID, "c1", "supported")
        self.hub.publish([check])
        current = self.post(lang="en")
        self.assertEqual(self.writer.await_count, 1)
        self.hub.publish([{**check, "revision": 3}, {**self.turn, "revision": 2},
                          {"type": "speaker", "session": self.SID, "id": "ada-lovelace", "photo": "new.jpg"}])
        self.assertEqual(self.post()["version_id"], current["version_id"])
        self.hub.publish([{**check, "revision": 4, "sources": [{"label": "A different source", "url": "https://example.org/paper"}]}])
        self.assertTrue(self.post(existing_only=True)["stale"])
        self.post()
        doc = {"label": "Budget", "text": "New reference for this claim."}
        for expected in (True, False):
            self.client.post(f"/live/sessions/{self.SID}/docs", json=doc).raise_for_status()
            self.assertEqual(self.post(existing_only=True)["stale"], expected)
            self.post()
        self.assertEqual(self.writer.await_count, 3)
        self.client.patch(f"/live/sessions/{self.SID}", json={"question": "A new question?"}).raise_for_status()
        self.assertTrue(self.post(existing_only=True)["stale"])
        self.post()
        self.post(force=True)
        self.assertEqual(self.writer.await_count, 5)

    def test_concurrent_requests_share_work_and_changes_during_generation_keep_saved_version(self):
        async def run():
            await server.runtime(self.SID)
            writer = self.writer.side_effect

            async def slow(reader, material):
                await asyncio.sleep(0)
                return writer(reader, material)

            self.writer.side_effect = slow
            a, b = await asyncio.gather(server.briefing(self.SID), server.briefing(self.SID, lang="en"))
            self.assertEqual(self.writer.await_count, 1)
            self.assertEqual(a["version_id"], b["version_id"])

            async def racing(reader, material):
                self.hub.publish([_check(self.SID, "c1", "supported")])
                return writer(reader, material)

            self.writer.side_effect = racing
            self.assertEqual((await server.briefing(self.SID, force=True)).status_code, 409)
            self.assertEqual(self.hub.sessions[self.SID].briefing["version_id"], a["version_id"])
            self.assertTrue((await server.briefing(self.SID, existing_only=True))["stale"])
        asyncio.run(run())


class BriefingQuoteTests(_Desk):
    SID = "2026-12-01-quotes"

    def setUp(self):
        super().setUp()
        self.cfg = self.add_session(self.SID, source_language="es")
        self.turn = _turn(self.SID, "t1", 17, 25, text="📊 Hoy son 12 millones. Sí, sí.")
        self.hub.publish([self.turn, _turn(self.SID, "t2", 25, 30, speaker="Bea", key="bea", text="De acuerdo.")])
        self.good = {"turn_id": "t1", "speaker": "Ada Lovelace", "quote": "12 millones."}

    def test_writer_needs_the_right_turn_and_literal_speech(self):
        from despatch.live.batch import build_briefing_event
        rt = SimpleNamespace(cfg=self.cfg, reader=None)
        bad = [{**self.good, **change} for change in (
            {"turn_id": "t2"}, {"turn_id": ""}, {"speaker": "Bea"}, {"quote": "2 millones."},
            {"quote": "20 millones."}, {"quote": ""}, {"quote": "De acuerdo."})]
        result = SimpleNamespace(model_dump=lambda: {"quotes": [*bad, self.good]})
        with patch("despatch.live.reader.write_briefing", AsyncMock(return_value=result)) as writer:
            event = asyncio.run(build_briefing_event(rt, server.fold(self.hub.events)))
        self.assertIn("turn_id=t1", writer.await_args.args[1])
        self.assertEqual(event["quotes_for_review"], len(bad))
        q, = event["quotes"]
        self.assertEqual((q["speaker_key"], q["source_lang"], q["t_start"]), ("ada-lovelace", "es", 17))
        self.assertEqual(self.turn["text"][q["start"]:q["end"]], self.good["quote"])
        self.hub.publish([event, {**self.turn, "speaker": "Bea", "speaker_key": "bea", "pass": 2}])
        view = self.client.post("/live/briefing", params={"session": self.SID, "existing_only": True}).json()
        self.assertEqual(view["quotes"], [])
        self.assertEqual(view["quotes_for_review"], len(bad) + 1)
        self.assertEqual(event["quotes"], [q])

    def test_unspaced_text_repeated_words_and_explicit_ranges(self):
        from despatch.live.quotations import anchored_briefing
        turn = {**self.turn, "text": "我们同意投资。我们同意。", "source_lang": "zh"}
        line = {**self.good, "quote": "同意"}
        proposals = [line, {**line, "quote": "投资"}, {**line, "start": 9, "end": 11}]
        view = anchored_briefing({"quotes": proposals}, {"t1": turn}, "es")
        self.assertEqual(view["quotes_for_review"], 1)
        self.assertEqual([(q["quote"], q["start"], q["source_lang"]) for q in view["quotes"]],
                         [("投资", 4, "zh"), ("同意", 9, "zh")])

    def test_legacy_quotes_and_claims_checked_on_read_in_all_formats(self):
        legacy = {"speaker": "Ada Lovelace", "quote": "12 millones."}
        bad = [{**self.good, **change} for change in (
            {"quote": "Invención"}, {"speaker": "Bea"}, {"start": 0, "end": 12}, {"source_lang": "ru"},
            {"speaker_key": "bea"}, {"turn_id": "missing"})]
        event = {"type": "briefing", "session": self.SID, "quotes": [*bad, legacy]}
        self.hub.publish([event, _claim(self.SID, "c1", "t1", "Falsa cita", argument="Una estimación"),
                          _check(self.SID, "c1", "supported")])
        for lang in ("", "es", "en"):
            state = self.client.get("/live/state", params={"session": self.SID, "lang": lang}).json()
            if lang:
                self.assertFalse(state["claims"][0]["quote_verified"])
            q, = state["briefing"]["quotes"]
            self.assertEqual(q["turn_id"], "t1")
            self.assertEqual(state["briefing"]["quotes_for_review"], len(bad))
        for fmt in ("email", "briefing_html", "md", "html", "docx"):
            with self.subTest(fmt=fmt):
                response = self.client.get(f"/live/sessions/{self.SID}/export?format={fmt}")
                self.assertEqual(response.status_code, 200)
                text = (zipfile.ZipFile(io.BytesIO(response.content)).read("word/document.xml").decode()
                        if fmt == "docx" else response.text)
                self.assertIn("12 millones.", text)
                self.assertIn("00:00:17 · es", text)
                self.assertNotIn("Invención", text)
                self.assertNotIn("Falsa cita", text)
                self.assertIn("Una estimación", text)
                self.assertNotIn("Bea: “12", text)
        self.assertEqual(event["quotes"], [*bad, legacy])
        self.hub.publish([_turn(self.SID, "t3", 30, 40, text="12 millones.")])
        state = self.client.get(f"/live/state?session={self.SID}").json()
        self.assertEqual(state["briefing"]["quotes"], [])


class ExportTests(_Desk):
    SID = "2026-12-01-upload-export"

    def publish_sitting(self, *, title="Budget debate", hostile=False):
        cfg = self.add_session(self.SID, title=title, question="Should the budget pass?")
        bad = "<script>alert(1)</script>"
        speaker = bad if hostile else "Ada Lovelace"
        quote = f"Inflation {bad} fell" if hostile else "Inflation fell to two percent"
        self.hub.publish([
            _turn(self.SID, "t_0001", 0, 10, text="Words from before the reset."),
            {"type": "session.reset", "session": self.SID},
            _turn(self.SID, "t_0002", 12, 40, speaker=speaker, text="The new transcript line about inflation."),
            _claim(self.SID, "c_1", "t_0002", quote, speaker=speaker),
            _check(self.SID, "c_1", "contradicted", conclusion="Inflation actually rose.",
                   sources=[{"url": "javascript:alert(1)", "label": "Bad link"},
                            {"url": "https://example.org/report", "label": "Good source"}]),
            {"type": "briefing", "session": self.SID, "id": "briefing", "headline": "Budget clears first hurdle",
             "summary": "A short summary of the sitting."},
        ])
        return cfg

    def export(self, fmt, sid=SID):
        return self.client.get(f"/live/sessions/{sid}/export", params={"format": fmt})

    def test_json_dossier_holds_only_what_came_after_the_last_reset(self):
        self.publish_sitting()
        res = self.export("json")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn("attachment", res.headers["content-disposition"])
        dossier = res.json()
        self.assertEqual(dossier["schema"], "despatch.dossier.v1")
        self.assertEqual(dossier["session"]["id"], self.SID)
        self.assertEqual([e["type"] for e in dossier["events"]], ["turn", "claim", "check", "briefing"])
        self.assertNotIn("Words from before the reset.", json.dumps(dossier))
        self.assertEqual([t["id"] for t in dossier["state"]["turns"]], ["t_0002"])
        self.assertEqual(dossier["state"]["briefing"]["headline"], "Budget clears first hurdle")
        self.assertEqual(dossier["summary"]["status"], "partial")

    def test_correction_drops_old_evidence_even_if_the_old_check_finishes_last(self):
        from despatch.factcheck.prechecked import fingerprint
        from despatch.live.batch import check_progress

        self.add_session(self.SID)
        first = _claim(self.SID, "c_1", "t_1", "The budget rose.", revision=1)
        corrected = _claim(self.SID, "c_1", "t_1", "The budget fell.", revision=2)
        old = _check(self.SID, "c_1", "supported", claim_fp=fingerprint(first)[:16], revision=8)
        self.hub.publish([_turn(self.SID, "t_1", 0, 20), first, old])
        self.assertEqual(self.listed()[self.SID]["summary"]["checks_done"], 1)
        self.hub.publish([corrected, old])
        self.assertEqual(self.hub.state(self.SID)["checks"], [])
        self.assertEqual(check_progress(self.hub.events), (0, 1))
        self.assertEqual(self.listed()[self.SID]["summary"]["checks_done"], 0)
        for params in ({"session": self.SID}, {"session": self.SID, "lang": "es"}):
            self.assertEqual(self.client.get("/live/state", params=params).json()["checks"], [])
        dossier = self.export("json").json()
        self.assertEqual(dossier["state"]["checks"], [])
        self.assertEqual(dossier["events"][-1], old)  # history remains auditable
        for fmt in ("md", "html"):
            report = self.export(fmt).text
            self.assertIn("The budget fell.", report)
            self.assertNotIn(SOURCE[0]["url"], report)
            self.assertNotIn("Rated supported.", report)
        new = _check(self.SID, "c_1", "contradicted", claim_fp=fingerprint(corrected)[:16], revision=1)
        self.hub.publish([new, old, first])
        self.assertEqual(self.hub.state(self.SID)["checks"], [new])
        self.assertEqual(self.export("json").json()["state"]["checks"], [new])
        self.assertEqual(check_progress(self.hub.events), (1, 1))

    def test_markdown_report(self):
        self.publish_sitting()
        res = self.export("md")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.headers["content-type"].startswith("text/markdown"))
        text = res.text
        self.assertTrue(text.startswith("# Budget debate\n"))
        for part in ("## Briefing", "Budget clears first hurdle", "A short summary of the sitting.", "## Claims",
                     "Inflation fell to two percent", "contradicted", "Inflation actually rose.", "## Transcript",
                     "The new transcript line about inflation.", "(<https://example.org/report>)"):
            self.assertIn(part, text)
        self.assertNotIn("javascript:", text)
        self.assertNotIn("Words from before the reset.", text)

    def test_html_report_escapes_everything_and_drops_unsafe_links(self):
        self.publish_sitting(title="<script>alert(1)</script>", hostile=True)
        res = self.export("html")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.headers["content-type"].startswith("text/html"))
        html = res.text
        self.assertNotIn("<script>", html)
        self.assertIn("<title>&lt;script&gt;alert(1)&lt;/script&gt;</title>", html)
        self.assertIn("<h1>&lt;script&gt;alert(1)&lt;/script&gt;</h1>", html)
        self.assertGreaterEqual(html.count("&lt;script&gt;alert(1)&lt;/script&gt;"), 4)    # title, speaker, quote
        self.assertNotIn("javascript:", html)
        self.assertIn("Bad link", html)                    # kept as plain text, never as a link
        self.assertIn('href="https://example.org/report"', html)

    def test_unknown_sitting_and_format(self):
        self.publish_sitting()
        self.assertEqual(self.export("json", sid="no-such-sitting").status_code, 404)
        self.assertEqual(self.export("pdf").status_code, 400)


class ImportDossierTests(_Desk):
    SID = "2026-12-01-upload-original"

    def dossier(self) -> dict:
        self.add_session(self.SID, title="Original sitting", context_bias=("Lovelace",))
        self.hub.publish([
            _turn(self.SID, "t_0001", 0, 20, text="A sentence worth keeping."),
            _claim(self.SID, "c_1", "t_0001", "Exports grew by ten percent"),
            _check(self.SID, "c_1", "supported"),
        ])
        res = self.client.get(f"/live/sessions/{self.SID}/export", params={"format": "json"})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def assert_imported(self, res, payload):
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertNotEqual(body["session"], self.SID)
        self.assertEqual((body["title"], body["events"]), ("Original sitting", 3))
        cfg = sessions.all_sessions()[body["session"]]
        self.assertTrue(cfg.imported)
        self.assertEqual(cfg.context_bias, ("Lovelace",))
        mine = [e for e in self.hub.events if e.get("session") == body["session"]]
        self.assertEqual([e["type"] for e in mine], ["turn", "claim", "check"])
        again = self.client.get(f"/live/sessions/{body['session']}/export", params={"format": "json"}).json()
        self.assertEqual([t["text"] for t in again["state"]["turns"]], ["A sentence worth keeping."])
        self.assertEqual(self.listed()[body["session"]]["summary"]["claims"], 1)
        return body["session"]

    def test_json_body_and_file_upload_round_trip_with_fresh_ids(self):
        payload = self.dossier()
        first = self.assert_imported(self.client.post("/live/sessions/import-dossier", json=payload), payload)
        second = self.assert_imported(self.client.post("/live/sessions/import-dossier", json=payload), payload)
        third = self.assert_imported(self.client.post(
            "/live/sessions/import-dossier",
            files={"file": ("dossier.json", json.dumps(payload).encode(), "application/json")}), payload)
        self.assertEqual(len({self.SID, first, second, third}), 4)

    def test_import_rebinds_only_checks_matching_the_original_claim(self):
        from despatch.factcheck.prechecked import fingerprint

        payload = self.dossier()
        _, claim, check = payload["events"]
        check["claim_fp"] = fingerprint(claim)[:16]
        payload["events"].append({**check, "claim_fp": "deadbeefdeadbeef", "status": "contradicted"})
        sid = self.client.post("/live/sessions/import-dossier", json=payload).json()["session"]
        state = self.hub.state(sid)
        self.assertEqual([k["status"] for k in state["checks"]], ["supported"])
        self.assertEqual(state["checks"][0]["claim_fp"], fingerprint(state["claims"][0])[:16])

    def test_rejects_what_is_not_a_dossier(self):
        bad = [
            dict(content=b"not json", headers={"content-type": "application/json"}),
            dict(json=["a", "list"]),
            dict(json={"schema": "something.else", "session": {}}),
            dict(json={"schema": "despatch.dossier.v1", "session": "nope"}),
            dict(json={"schema": "despatch.dossier.v1", "session": {"title": "T"}, "events": "nope"}),
            dict(files={"other": ("a.json", b"{}", "application/json")}),
        ]
        for kwargs in bad:
            with self.subTest(kwargs=list(kwargs)):
                self.assertEqual(self.client.post("/live/sessions/import-dossier", **kwargs).status_code, 400)
        self.assertEqual(sessions.load_imported(), {})

    def test_strips_a_recording_path_that_leaves_the_video_folder(self):
        (self.video_dir / "kept.mp4").write_bytes(b"video")
        for video, expected in (("../../etc/passwd", ""), ("/etc/passwd", ""), (".hidden.mp4", ""),
                                ("missing.mp4", ""), ("kept.mp4", "kept.mp4")):
            with self.subTest(video=video):
                res = self.client.post("/live/sessions/import-dossier", json={
                    "schema": "despatch.dossier.v1", "session": {"title": "Traversal", "video": video,
                                                                 "voice_refs": {"X": [video, 0, 5]}},
                    "events": []})
                self.assertEqual(res.status_code, 200, res.text)
                cfg = sessions.all_sessions()[res.json()["session"]]
                self.assertEqual(cfg.video, expected)
                self.assertFalse(cfg.mic or cfg.tab_audio or cfg.live)

    def test_strips_unsafe_event_urls_and_blocks_cross_origin_imports(self):
        payload = self.dossier()
        self.assertEqual(
            self.client.post("/live/sessions/import-dossier", json=payload,
                             headers={"origin": "https://evil.example"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/live/sessions/import-dossier", content=b"a=1",
                             headers={"content-type": "application/x-www-form-urlencoded"}).status_code,
            415,
        )
        poisoned = {
            **payload,
            "session": {**payload["session"], "portraits": {"Bad": "//evil.example/p.jpg", "Ok": "/faces/ok.jpg"}},
            "events": [
                payload["events"][0],
                payload["events"][1],
                {**payload["events"][2],
                 "sources": [{"url": "javascript:alert(1)", "label": "Evil"},
                             {"url": "https://www.ons.gov.uk/economy/inflation", "label": "ONS"}]},
                {"type": "speaker", "id": "ada-lovelace", "name": "Ada Lovelace", "photo": "//evil.example/s.jpg"},
                {"type": "division", "id": "div_1", "title": "Motion", "ayes": 10, "noes": 5,
                 "source": "javascript:alert(2)"},
            ],
        }
        res = self.client.post("/live/sessions/import-dossier", json=poisoned)
        self.assertEqual(res.status_code, 200, res.text)
        sid = res.json()["session"]
        self.assertEqual(sessions.all_sessions()[sid].portraits, {"Ok": "/faces/ok.jpg"})
        mine = {e["type"]: e for e in self.hub.events if e.get("session") == sid}
        self.assertEqual([s["url"] for s in mine["check"]["sources"]], ["https://www.ons.gov.uk/economy/inflation"])
        self.assertNotIn("photo", mine["speaker"])
        self.assertNotIn("source", mine["division"])


# ------------------------------------------------------------------------------------------ jobs
class JobManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_never_runs_more_than_the_cap(self):
        manager = JobManager(max_concurrent=2)
        gate = asyncio.Event()
        running, peak = 0, 0

        def work(i):
            async def run(update):
                nonlocal running, peak
                running += 1
                peak = max(peak, running)
                update(stage="working", progress=0.5, message=f"job {i}")
                await gate.wait()
                running -= 1
            return run

        jobs = [manager.submit("test", title=f"Job {i}", session=f"s{i}", coro_factory=work(i)) for i in range(4)]
        for _ in range(20):
            await asyncio.sleep(0)
        self.assertEqual(sorted(j["state"] for j in jobs), ["queued", "queued", "running", "running"])
        self.assertEqual(running, 2)
        gate.set()
        await asyncio.gather(*manager._tasks.values())
        self.assertEqual(peak, 2)
        self.assertEqual([j["state"] for j in jobs], ["ready"] * 4)
        self.assertEqual([j["progress"] for j in jobs], [1.0] * 4)
        self.assertIsNone(manager.active_for_session("s0"))

    async def test_failures_and_cancellation_are_recorded(self):
        manager = JobManager(max_concurrent=1)
        started = asyncio.Event()

        async def forever(update):
            started.set()
            await asyncio.Event().wait()

        async def never(update):
            raise AssertionError("a job cancelled while queued must never start")

        async def broken(update):
            raise RuntimeError("disk full")

        running = manager.submit("test", title="Forever", session="a", coro_factory=forever)
        queued = manager.submit("test", title="Never", session="b", coro_factory=never)
        await started.wait()
        self.assertEqual(manager.active_for_session("a")["id"], running["id"])
        self.assertEqual(manager.cancel(queued["id"])["state"], "cancelled")
        self.assertEqual(manager.cancel(running["id"])["state"], "cancelled")
        results = await asyncio.gather(*manager._tasks.values(), return_exceptions=True)
        self.assertTrue(all(isinstance(r, asyncio.CancelledError) or r is None for r in results))
        self.assertTrue(all(t.done() for t in manager._tasks.values()))
        self.assertIsNone(manager.cancel("job_missing"))

        with self.assertLogs("despatch.live.jobs", "WARNING") as logs:
            failed = manager.submit("test", title="Broken", coro_factory=broken)
            await manager._tasks[failed["id"]]
        self.assertIn("disk full", logs.output[0])
        self.assertEqual((failed["state"], failed["message"], failed["error_code"]),
                         ("failed", "disk full", "job_failed"))
        self.assertEqual(manager.cancel(failed["id"])["state"], "failed")       # finished jobs stay as they ended

    async def test_jobs_stream_sends_every_job_then_each_change(self):
        manager = JobManager(max_concurrent=2)
        disconnected = False

        async def is_disconnected():
            return disconnected

        request = SimpleNamespace(is_disconnected=is_disconnected)
        manager.register_external({"id": "job_before", "state": "running"}, kind="import", title="Before",
                                  session="s1")
        with patch.object(server, "jobs", manager):
            response = await server.jobs_stream(request)
            self.assertEqual(response.media_type, "text/event-stream")
            later = manager.register_external({"id": "job_later", "state": "queued"}, kind="import", title="Later")
            stream = response.body_iterator

            async def chunk():
                return await asyncio.wait_for(anext(stream), timeout=2)

            self.assertEqual(await chunk(), ": connected\n\n")
            snapshot = [json.loads((await chunk()).removeprefix("data: ")) for _ in range(2)]
            self.assertEqual({j["id"] for j in snapshot}, {"job_before", "job_later"})
            pushed = json.loads((await chunk()).removeprefix("data: "))
            self.assertEqual((pushed["id"], pushed["state"]), ("job_later", "queued"))
            later["state"] = "ready"
            manager.notify_external(later)
            pushed = json.loads((await chunk()).removeprefix("data: "))
            self.assertEqual((pushed["id"], pushed["state"]), ("job_later", "ready"))
            disconnected = True                           # the viewer left: the stream ends and unsubscribes
            with self.assertRaises(StopAsyncIteration):
                await chunk()
        self.assertEqual(manager._subs, set())


class JobEndpointTests(_Desk):
    def test_lists_and_cancels_jobs(self):
        self.jobs.register_external({"id": "job_ext", "state": "running"}, kind="import", title="Import", session="x")
        res = self.client.get("/live/jobs")
        self.assertEqual(res.status_code, 200)
        self.assertEqual([j["id"] for j in res.json()["jobs"]], ["job_ext"])
        res = self.client.post("/live/jobs/job_ext/cancel")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["job"]["state"], "cancelled")
        self.assertEqual(self.client.post("/live/jobs/job_nope/cancel").status_code, 404)

    def test_cancelling_a_running_batch_stops_its_task(self):
        cfg = self.add_session("2026-12-01-upload-cancel", video="upload_cancel.mp4")
        started = threading.Event()

        async def endless_batch(rt, **kwargs):
            started.set()
            await asyncio.Event().wait()

        with patch.object(server, "run_batch_analysis", endless_batch), \
                patch.object(server, "runtime", AsyncMock(return_value=SimpleNamespace(cfg=cfg))), \
                TestClient(server.api) as client:
            res = client.post(f"/live/sessions/{cfg.id}/analyse", json={})
            self.assertEqual(res.status_code, 200, res.text)
            job_id = res.json()["job_id"]
            self.assertTrue(started.wait(5))
            self.assertEqual(self.jobs.get(job_id)["state"], "running")
            res = client.post(f"/live/jobs/{job_id}/cancel")
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["job"]["state"], "cancelled")
            _wait_until(lambda: self.jobs._tasks[job_id].done(), message="the cancelled task to finish")
            self.assertTrue(self.jobs._tasks[job_id].cancelled())
            self.assertEqual(client.get("/live/jobs").json()["jobs"][0]["state"], "cancelled")
            self.assertIsNone(self.jobs.active_for_session(cfg.id))

    def test_reset_cancels_active_batch_and_audio_ws_refuses_while_busy(self):
        cfg = self.add_session("2026-12-01-upload-reset", video="upload_reset.mp4")
        started = threading.Event()

        async def endless_batch(rt, **kwargs):
            started.set()
            await asyncio.Event().wait()

        with patch.object(server, "run_batch_analysis", endless_batch), \
                patch.object(server, "runtime", AsyncMock(return_value=SimpleNamespace(cfg=cfg))), \
                TestClient(server.api) as client:
            res = client.post(f"/live/sessions/{cfg.id}/analyse", json={})
            self.assertEqual(res.status_code, 200, res.text)
            job_id = res.json()["job_id"]
            self.assertTrue(started.wait(5))
            with client.websocket_connect("/live/audio") as ws:
                ws.send_json({"session": cfg.id, "offset": 0})
                self.assertEqual(ws.receive_json()["code"], "busy")
            res = client.post("/live/reset", params={"session": cfg.id})
            self.assertEqual(res.status_code, 200, res.text)
            _wait_until(lambda: self.jobs._tasks[job_id].done(), message="reset cancels active batch")
            self.assertIsNone(self.jobs.active_for_session(cfg.id))



# ------------------------------------------------------------------ Bill prints (PR 3): one intake, two routes

from despatch.factcheck import grounding  # noqa: E402
from despatch.factcheck.asof import AsOf  # noqa: E402
from despatch.factcheck.statute import bill_evidence, index as bill_index, intake as bill_intake  # noqa: E402
from despatch.factcheck.statute_fixtures import fixture, fresh_index  # noqa: E402
from despatch.live.access import AccessGate  # noqa: E402

AKN = fixture("akn_bill_4125_hl40_trimmed.xml")
UK_URL = "https://bills.parliament.uk/publications/67252/documents/8626"
BILL_META = {"kind": "bill", "jurisdiction": "uk", "bill_id": "4125", "title": "Civil Aviation Bill",
             "print_label": "HL Bill 40", "published_on": "2026-07-14", "canonical_url": UK_URL}


class BillUploadTests(_Desk):
    def setUp(self):
        super().setUp()
        fresh_index()
        for p in (patch.object(grounding, "DOCS_DIR", self.root / "_local/docs"),
                  patch.object(bill_intake, "UPLOAD_DIR", self.root / "_local/statute/uploads")):
            p.start()
            self.addCleanup(p.stop)
        self.cfg = self.add_session("2026-07-20-lords", house="House of Lords", date="2026-07-20", country="uk")

    def post(self, route: str, fields: dict, *, name="hl-bill-40.xml", body=AKN, sid=None, client=None):
        path = f"/live/sessions/{sid or self.cfg.id}/{route}"
        return (client or self.client).post(path, data=fields, files={"file": (name, body, "application/xml")})

    def evidence(self, sid=None, quote="Clause 7 of the Civil Aviation Bill only asks for a review."):
        cfg = sessions.load_imported()[sid or self.cfg.id]
        claim = {"id": "c", "session": cfg.id, "quote": quote}
        return bill_evidence.bill_items(claim, cfg, AsOf(cfg.date, False, "date"), jurisdiction=cfg.country)

    def test_both_routes_share_one_intake_one_list_and_bind_manually(self):
        for route, day in (("bill-text", "2026-07-14"), ("docs", "2026-07-15")):
            with self.subTest(route=route):
                res = self.post(route, {**BILL_META, "print_label": f"HL Bill 40 via {route}", "published_on": day})
                self.assertEqual(res.status_code, 201, res.text)
                doc = res.json()["doc"]
                self.assertEqual(doc["kind"], "bill")
                self.assertEqual(doc["bill"]["clauses"], 5)
                self.assertNotIn("text", doc)
                self.assertEqual(res.json()["bills"]["resolved"][0]["source"], "manual")
        listed = self.client.get(f"/live/sessions/{self.cfg.id}/docs").json()["docs"]
        self.assertEqual(len(listed), 2, "one reference list; two labelled prints of one Bill")
        self.assertEqual(len(bill_index.session_prints(self.cfg.id)), 2)
        saved = sessions.load_imported()[self.cfg.id]
        self.assertEqual([(b["bill_id"], b["via"]) for b in saved.bills], [("4125", "upload")])
        [row] = bill_index.session_bills(self.cfg.id)
        self.assertEqual((row["source"], row["bill_key"]), ("manual", "bill:uk:4125"))
        [item] = self.evidence()
        self.assertEqual(item["source_type"], "reference")
        self.assertEqual(item["priority"], -1)
        self.assertTrue(item["url"].startswith(UK_URL + "#clause-7"))
        self.assertIn("uploaded by operator", item["label"])

    def test_re_uploading_the_same_print_label_replaces_it(self):
        first = self.post("docs", BILL_META).json()["doc"]
        changed = AKN.replace(b"within six months", b"within three months")
        next_doc = self.post("bill-text", BILL_META, body=changed).json()["doc"]
        path = f"/live/sessions/{self.cfg.id}/docs"
        versions = self.client.get(path).json()
        self.assertEqual([d["id"] for d in versions["docs"]], [next_doc["id"]])
        self.assertEqual([d["id"] for d in versions["history"]], [first["id"]])
        self.assertIn("six months", self.client.get(f"{path}/{first['id']}").text)
        self.assertIn("three months", self.client.get(f"{path}/{next_doc['id']}").text)
        self.assertEqual(self.client.delete(f"{path}/{first['id']}").status_code, 200)
        self.assertEqual(self.client.get(f"{path}/{first['id']}").status_code, 404)
        self.assertEqual(len(bill_index.session_prints(self.cfg.id)), 1)
        self.assertIn("three months", self.evidence()[0]["text"])
        uploads = list((self.root / "_local/statute/uploads").rglob("*.xml"))
        self.assertEqual(len(uploads), 1)

    def test_strict_validation_is_identical_on_both_routes_and_writes_nothing(self):
        bad = {
            "after the sitting": {**BILL_META, "published_on": "2026-07-21"},
            "in the future": {**BILL_META, "published_on": "2099-01-01"},
            "no date": {**BILL_META, "published_on": ""},
            "untrusted url": {**BILL_META, "canonical_url": "https://example.com/bill.xml"},
            "plain http": {**BILL_META, "canonical_url": "http://bills.parliament.uk/x"},
            "credentials": {**BILL_META, "canonical_url": "https://user:pw@bills.parliament.uk/x"},
            "dot segments": {**BILL_META, "canonical_url": "https://bills.parliament.uk/a/../../etc"},
            "other country": {**BILL_META, "jurisdiction": "es"},
            "no title or id": {**BILL_META, "title": "", "bill_id": ""},
            "bad id": {**BILL_META, "bill_id": "41;25"},
        }
        for route in ("bill-text", "docs"):
            for name, fields in bad.items():
                with self.subTest(route=route, case=name):
                    self.assertEqual(self.post(route, fields).status_code, 400)
        self.assertEqual(self.client.get(f"/live/sessions/{self.cfg.id}/docs").json()["docs"], [])
        self.assertEqual(bill_index.session_prints(self.cfg.id), [])
        self.assertEqual(sessions.load_imported()[self.cfg.id].bills, ())
        self.assertFalse(any((self.root / "_local/statute/uploads").rglob("*.*")))
        # the AKN's own publication date counts too: 2026-07-14 is after a 2026-07-13 sitting
        early = self.add_session("2026-07-13-lords", house="House of Lords", date="2026-07-13", country="uk")
        res = self.post("bill-text", {**BILL_META, "published_on": "2026-07-13"}, sid=early.id)
        self.assertEqual(res.status_code, 400)
        self.assertIn("2026-07-14", res.json()["error"])
        # retry with a valid print works after a refusal
        self.assertEqual(self.post("docs", BILL_META).status_code, 201)

    def test_size_page_and_type_limits(self):
        with patch.object(bill_intake, "MAX_BYTES", 2048):
            for route in ("bill-text", "docs"):
                with self.subTest(route=route):
                    self.assertEqual(self.post(route, BILL_META).status_code, 413)
        from io import BytesIO

        from pypdf import PdfWriter
        writer = PdfWriter()
        for _ in range(3):
            writer.add_blank_page(width=200, height=200)
        pdf = BytesIO()
        writer.write(pdf)
        with patch.object(bill_intake, "MAX_PAGES", 2):
            res = self.post("bill-text", BILL_META, name="print.pdf", body=pdf.getvalue())
        self.assertEqual(res.status_code, 400)
        self.assertIn("3 pages", res.json()["error"])
        self.assertEqual(self.post("bill-text", BILL_META, name="print.docx").status_code, 415)
        self.assertEqual(self.post("bill-text", BILL_META, body=b"").status_code, 400)
        unsafe = AKN.replace(b"<?xml version='1.0' encoding='utf-8'?>",
                             b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]>")
        self.assertEqual(self.post("bill-text", BILL_META, body=unsafe).status_code, 400)
        self.assertFalse(any((self.root / "_local/statute/uploads").rglob("*.*")))

    def test_unsafe_file_names_never_leave_the_upload_folder(self):
        res = self.post("bill-text", BILL_META, name="../../../../evil.xml")
        self.assertEqual(res.status_code, 201, res.text)
        self.assertFalse((self.root / "evil.xml").exists())
        stored = list((self.root / "_local/statute/uploads").rglob("*.xml"))
        self.assertEqual(len(stored), 1)
        self.assertEqual(res.json()["doc"]["filename"], "evil.xml")

    def test_json_bill_bodies_are_refused(self):
        res = self.client.post(f"/live/sessions/{self.cfg.id}/docs", json={**BILL_META, "text": "1 Heading\ntext"})
        self.assertEqual(res.status_code, 400)

    def test_deleting_from_the_desk_stops_the_evidence_everywhere(self):
        doc = self.post("docs", BILL_META).json()["doc"]
        generic = self.client.post(f"/live/sessions/{self.cfg.id}/docs",
                                   json={"label": "Notes", "text": "Notes on the airport charges debate."})
        self.assertEqual(generic.status_code, 201)
        self.assertTrue(self.evidence())            # warms the process cache too
        res = self.client.delete(f"/live/sessions/{self.cfg.id}/docs/{doc['id']}")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.evidence(), [])
        self.assertEqual(bill_index.session_prints(self.cfg.id), [])
        self.assertEqual(bill_index.session_bills(self.cfg.id), [])
        self.assertEqual(sessions.load_imported()[self.cfg.id].bills, ())
        self.assertEqual([d["label"] for d in self.client.get(f"/live/sessions/{self.cfg.id}/docs").json()["docs"]],
                         ["Notes"])
        self.assertFalse(any((self.root / "_local/statute/uploads").rglob("*.xml")))

    def test_sessions_are_isolated(self):
        other = self.add_session("2026-07-20-other", house="House of Lords", date="2026-07-20", country="uk")
        doc = self.post("bill-text", BILL_META).json()["doc"]
        self.assertTrue(self.evidence())
        self.assertEqual(self.evidence(other.id), [])
        self.assertEqual(self.client.delete(f"/live/sessions/{other.id}/docs/{doc['id']}").status_code, 404)
        self.assertTrue(self.evidence())
        mine = grounding.session_evidence(self.cfg.id, {"quote": "airport drop-off charges review"})
        self.assertEqual(mine, [], "the print's raw text never enters general retrieval")

    def test_spanish_bocg_upload_and_prepare_reports_bindings(self):
        es = self.add_session("2026-07-20-congreso", house="Congreso", date="2026-07-20", country="es",
                              source_language="es")
        text = ("Artículo 1. Objeto.\nEsta ley regula la vivienda.\n"
                "Artículo 2. Reserva.\nSe reserva el 40 por ciento del suelo.\n").encode()
        res = self.post("docs", {"kind": "bill", "title": "Proyecto de Ley de Vivienda", "published_on": "2026-07-01",
                                 "canonical_url": "https://www.congreso.es/bocg/a-1-1.pdf"},
                        sid=es.id, name="bocg.txt", body=text)
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["doc"]["bill"]["clauses"], 2)
        self.assertEqual(sessions.load_imported()[es.id].country, "es")
        items = self.evidence(es.id, "El artículo 2 del Proyecto de Ley de Vivienda reserva el suelo.")
        self.assertEqual([item["legal"]["provision"] for item in items], ["Artículo 2"])
        prepared = self.client.post(f"/live/prepare?session={es.id}")
        self.assertEqual(prepared.status_code, 200, prepared.text)
        self.assertEqual(prepared.json()["bills"]["resolved"][0]["title"], "Proyecto de Ley de Vivienda")

    def test_deleting_the_sitting_forgets_its_prints(self):
        self.post("bill-text", BILL_META)
        self.assertEqual(self.client.delete(f"/live/sessions/{self.cfg.id}").status_code, 200)
        self.assertEqual(bill_index.session_prints(self.cfg.id), [])
        self.assertEqual(bill_index.session_bills(self.cfg.id), [])
        self.assertFalse((self.root / "_local/statute/uploads" / self.cfg.id).exists())

    def test_access_middleware_guards_both_routes(self):
        gated = TestClient(AccessGate(server.api, key="secret"))
        for route in ("bill-text", "docs"):
            with self.subTest(route=route):
                res = self.post(route, BILL_META, client=gated)
                self.assertEqual(res.status_code, 401)
        self.assertEqual(bill_index.session_prints(self.cfg.id), [])


if __name__ == "__main__":
    unittest.main()


class SpeakerIdentityDeskTests(_Desk):
    def setUp(self):
        super().setUp()
        self.cfg = self.add_session("identity-uk", video="coffey.mp4")
        self.url = f"/live/sessions/{self.cfg.id}/turns/t_1/identity"
        self.turn = _turn(self.cfg.id, "t_1", 0, 25, speaker="Unidentified speaker", key="cluster:speaker_0")
        self.other = {**self.turn, "id": "t_2", "t_start": 26, "t_end": 40}
        self.hub.publish([self.turn, self.other,
                          _claim(self.cfg.id, "c_1", "t_1", "one", speaker="Unidentified speaker",
                                 key="cluster:speaker_0")])
        self.person = {"name": "Baroness Coffey", "member_id": 4098, "date": "2025-09-19",
                       "house": "Lords", "quotes": ["support from gps has fallen"]}
        self.lookup = {"action": "lookup", "date": "2025-09-19", "house": "Lords"}

    def test_confirmation_and_undo_are_scoped_to_the_reviewed_turn(self):
        with patch.object(server.hansard_identity, "candidate", AsyncMock(return_value=self.person)):
            token = self.client.post(self.url, json=self.lookup).json()["token"]
        state = self.hub.sessions[self.cfg.id]
        self.assertEqual(state.turns["t_1"]["speaker"], "Unidentified speaker")
        self.assertEqual(self.client.post(self.url, json={"action": "confirm", "token": "expired"}).status_code, 409)
        self.assertEqual(self.client.post(self.url, json={"action": "confirm", "token": token,
                                                         "name": "Another person"}).status_code, 200)
        self.assertEqual(state.turns["t_1"]["member_id"], 4098)
        self.assertEqual(state.claims["c_1"]["speaker"], "Baroness Coffey")
        self.assertEqual(state.turns["t_2"]["speaker"], "Unidentified speaker")
        self.assertEqual(self.client.post(self.url, json={"action": "undo", "token": token}).status_code, 200)
        self.assertEqual(state.claims["c_1"]["speaker_key"], "cluster:speaker_0")
        self.assertNotIn("identity_evidence", state.turns["t_1"])

    def test_stale_lookups_cannot_confirm_a_replaced_turn(self):
        with patch.object(server.hansard_identity, "candidate", AsyncMock(return_value=self.person)):
            token = self.client.post(self.url, json=self.lookup).json()["token"]
        self.hub.publish([{**self.turn, "text": "This is a new pass with a different transcript."}])
        self.assertEqual(self.client.post(self.url, json={"action": "confirm", "token": token}).status_code, 409)

    def test_absent_match_preserves_the_anonymous_turn(self):
        with patch.object(server.hansard_identity, "candidate", AsyncMock(return_value=None)):
            self.assertEqual(self.client.post(self.url, json=self.lookup).json(), {"candidate": None})
        self.assertEqual(self.client.post(self.url, json={**self.lookup, "date": "yesterday"}).status_code, 400)


class RecordedTurnReviewTests(_Desk):
    def setUp(self):
        super().setUp()
        self.cfg = self.add_session("recorded-panel", video="url_panel.mp4", country="es")
        self.sid = self.cfg.id
        self.rt = server.Runtime(self.cfg, None)
        server.runtimes[self.sid] = self.rt
        self.url = f"/live/sessions/{self.sid}/turns/panel_1/identity"
        self.turn = _turn(
            self.sid,
            "panel_1",
            15.7,
            30.3,
            speaker="Speaker 1",
            key="cluster:speaker_1",
            side="unknown",
            party=None,
            name_source="unknown",
            text="Palabras del turno.",
        )
        self.rt.publish(dict(self.turn))
        self.rt.publish({**self.turn, "id": "panel_2", "t_start": 38, "t_end": 47})
        self.rt.publish(_claim(self.sid, "c1", "panel_1", "Palabras", speaker="Speaker 1", key="cluster:speaker_1"))
        self.state = self.hub.sessions[self.sid]

    def expected(self):
        return {k: self.state.turns["panel_1"].get(k) for k in ("speaker_key", "text", "t_start", "t_end", "revision")}

    def decide(self, name):
        return self.client.post(self.url, json={"action": "recording", "expected": self.expected(), "name": name})

    def test_spoken_introduction_requires_review_and_stays_on_its_turn(self):
        from despatch.live.reader import TurnReading
        quote = "My name is Anna Smith"
        turn = {**self.turn, "text": quote + " and I want to ask about the deficit."}
        self.rt.publish(turn)
        reading = TurnReading.model_construct(introduced_name="Anna Smith", introduced_org=None, introduced_quote=quote)
        hint = self.rt._maybe_publish_self_intro(turn["speaker_key"], reading, turn, [])
        self.assertEqual(hint, {"source": "self_intro", "name": "Anna Smith", "quote": quote})
        self.assertIsNone(reading.introduced_name)
        self.assertNotIn(turn["speaker_key"], self.rt.speaker_profiles)
        self.assertEqual(self.state.turns["panel_1"]["speaker"], "Speaker 1")
        self.assertNotIn("identity_suggestions", self.state.turns["panel_2"])

    def test_voice_match_is_only_a_hint_on_an_external_recording(self):
        from despatch.live.batch import build_turns

        self.rt.voices = {"Persona sugerida": "wav"}
        [(event, _)] = asyncio.run(
            build_turns(
                self.rt,
                [
                    {
                        "start": 0,
                        "end": 6,
                        "text": "Bienvenidos al debate de esta mañana.",
                        "speaker": "Persona sugerida",
                    }
                ],
                6,
            )
        )
        self.assertEqual((event["speaker"], event["name_source"]), ("Speaker 1", "unknown"))
        self.assertEqual(event["identity_suggestions"], [{"source": "voice_reference", "name": "Persona sugerida"}])

    def test_caption_confirmation_claims_keep_and_undo(self):
        from despatch.live import batch, camera
        from despatch.translate.export import speaker_label

        frames = AsyncMock(return_value=b"image")
        visible = {"speaking_visible": True, "chyron": {"name": "Ana Ruiz", "confidence": 0.99}}
        stale = self.expected()
        with (
            patch.dict("os.environ", {"DESPATCH_VIDEO_VISION": "1", "MISTRAL_API_KEY": "x"}),
            patch.object(batch, "_frame", frames),
            patch.object(camera, "locate_video", AsyncMock(return_value=visible)) as read,
        ):
            self.assertEqual(self.client.post(self.url, json={"action": "read_caption", "at": 30.3}).status_code, 400)
            answer = self.client.post(self.url, json={"action": "read_caption", "at": 15.7}).json()
        read.assert_awaited_once_with([b"image"] * 3, who=None)
        self.assertTrue(all(15.7 <= c.args[1] < 30.3 for c in frames.await_args_list))
        self.assertEqual(answer["suggestion"]["name"], "Ana Ruiz")
        self.assertEqual(answer["turn"]["speaker"], "Speaker 1")
        self.assertEqual(
            speaker_label(answer["turn"], {"cluster:speaker_1": {"name": "Somebody else"}}, self.cfg, "es"),
            "Hablante 1",
        )
        self.assertEqual(self.state.claims["c1"]["speaker"], "Speaker 1")
        self.assertEqual(
            self.client.post(self.url, json={"action": "recording", "expected": stale, "name": "Old"}).status_code, 409
        )
        self.assertEqual(self.decide("   ").status_code, 400)
        result = self.decide("Ana Ruiz").json()["turn"]
        self.assertEqual(self.state.claims["c1"]["speaker"], "Ana Ruiz")
        self.assertEqual(self.state.turns["panel_2"]["speaker"], "Speaker 1")
        self.rt.publish(dict(self.turn))
        self.assertEqual(self.state.turns["panel_1"]["speaker"], "Ana Ruiz")
        self.rt.publish(_claim(self.sid, "late", "panel_1", "Otra cita"))
        self.assertEqual(self.state.claims["late"]["speaker_key"], result["speaker_key"])
        self.assertEqual(
            self.client.post(self.url, json={"action": "undo", "token": result["identity_review_id"]}).status_code, 200
        )
        self.assertEqual(self.state.claims["late"]["speaker"], "Speaker 1")
        kept = self.decide(None).json()["turn"]
        self.assertEqual((kept["speaker"], kept["identity_evidence"]["name"]), ("Speaker 1", None))
        self.assertIsNone(self.rt.suggest_turn_identity(self.turn, answer["suggestion"]))
        self.assertEqual(self.client.post(self.url, json={"action": "undo", "token": "wrong"}).status_code, 409)
        self.assertEqual(
            self.client.post(self.url, json={"action": "undo", "token": kept["identity_review_id"]}).status_code, 200
        )
        self.assertIn(answer["suggestion"], self.state.turns["panel_1"]["identity_suggestions"])

    def test_no_caption_or_unavailable_reader_does_not_prevent_manual_review(self):
        from despatch.live import batch, camera

        with (
            patch.dict("os.environ", {"DESPATCH_VIDEO_VISION": "1", "MISTRAL_API_KEY": "x"}),
            patch.object(batch, "_frame", AsyncMock(return_value=b"image")),
            patch.object(
                camera,
                "locate_video",
                AsyncMock(
                    side_effect=[
                        {"speaking_visible": False, "chyron": {"name": "Other person", "confidence": 0.99}},
                        RuntimeError(),
                    ]
                ),
            ),
        ):
            ask = {"action": "read_caption", "at": 20}
            self.assertIsNone(self.client.post(self.url, json=ask).json()["suggestion"])
            self.assertEqual(self.client.post(self.url, json=ask).status_code, 502)
        self.assertEqual(self.decide(None).status_code, 200)


class PublishedClaimTests(unittest.IsolatedAsyncioTestCase):
    async def test_points_and_topic_cards_preserve_checked_claims_across_restart(self):
        from despatch.factcheck.prechecked import fingerprint
        from despatch.live.highlights import video_highlights
        from despatch.translate.schema import RevisionTracker

        for check_first in (True, False):
            with self.subTest(check_first=check_first), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "hub.jsonl"
                hub = Hub(path)
                with patch.object(server, "hub", hub), patch.object(server, "revisions", RevisionTracker()), hub._log:
                    sid = "points"
                    rt = server.Runtime(_cfg(sid), None)
                    quote = "Funding rose by ten percent."
                    turn = _turn(sid, "t1", 0, 30, text=quote)
                    rt.publish(turn)
                    rt.publish(_claim(sid, "c0", "t0", "Another claim on this topic.", t_audio=0))
                    claim = _claim(sid, "c1", "t1", quote)
                    rt.analyzer.analyse = AsyncMock(return_value=[SimpleNamespace(model_dump=claim.copy)])
                    state = hub.sessions[sid]
                    check = _check(sid, "c1", "supported", claim_fp=fingerprint({**claim, "side": turn["side"]})[:16])

                    async def points(*args):
                        if check_first:
                            rt.publish(check)
                        return {"c1": {"point": "Funding up 10%", "kind": "fact"}}

                    rt.reader.points = points
                    rt.reader.brief = AsyncMock(return_value=SimpleNamespace(model_dump=dict))
                    await rt.analyse(turn)
                    await asyncio.gather(*rt.jobs)
                    if not check_first:
                        rt.publish(check)
                    topic_claims = rt.reader.brief.await_args.args[1]
                    self.assertEqual(topic_claims[-1]["point"], "Funding up 10%")
                    moments = video_highlights(state)
                    self.assertEqual(moments[0]["title"], "Funding up 10%")
                    self.assertEqual(moments[0]["kind"], "supported")
                    self.assertTrue(all("point" not in c for c in state.claims.values()))
                restored = Hub(path)
                with restored._log:
                    self.assertEqual(hub.events, restored.events)
                    self.assertEqual(moments, video_highlights(restored.sessions[sid]))


class VideoHighlightsTests(_Desk):
    def test_existing_debate_yields_playable_grounded_highlights_without_a_new_analysis(self):
        cfg = self.add_session("debate-highlights", video="debate.mp4")
        demo = Path(__file__).resolve().parents[1] / "src/despatch/factcheck/demo_2019/replay.jsonl"
        self.hub.publish([{**json.loads(line), "session": cfg.id} for line in demo.read_text().splitlines()])
        path = f"/live/sessions/{cfg.id}/highlights"
        result = self.client.get(path)
        self.assertEqual(result.status_code, 200)
        moments = result.json()["moments"]
        self.assertEqual(len(moments), 6)
        self.assertEqual(self.client.get(path).json()["moments"], moments)
        self.assertTrue({"supported", "misleading"}.issubset({m["kind"] for m in moments}))
        for i, m in enumerate(moments):
            turn = self.hub.sessions[cfg.id].turns[m["turn_id"]]
            self.assertIn(m["quote"], turn["text"])
            self.assertLessEqual(turn["t_start"], m["start"])
            self.assertLess(m["start"], m["end"])
            self.assertLessEqual(m["end"], turn["t_end"])
            self.assertLessEqual(m["end"] - m["start"], 45)
            if i:
                self.assertLessEqual(moments[i - 1]["end"], m["start"])
            check = self.hub.sessions[cfg.id].checks[m["claim_id"]]
            self.assertEqual(m["sources"], check["sources"])
            self.assertIn(m["explanation"], (check.get("conclusion"), check.get("summary")))

    def test_opinions_and_incomplete_checks_have_distinct_labels_and_retractions_take_effect(self):
        from despatch.factcheck.prechecked import fingerprint
        cfg = self.add_session("panel-highlights", video="panel.mp4")
        path = f"/live/sessions/{cfg.id}/highlights"
        self.assertEqual(self.client.get(path).json()["moments"], [])
        quote = "I want more investment in schools."
        claim = _claim(cfg.id, "c1", "t1", quote, checkable=False, stance="proposal")
        fact = _claim(cfg.id, "c2", "t2", "Funding rose by ten percent.")
        self.hub.publish([_turn(cfg.id, "t1", 0, 15, text=quote), claim,
                          _turn(cfg.id, "t2", 20, 60, text=fact["quote"]), fact,
                          _check(cfg.id, "c2", "supported", final=False)])
        def items():
            return {m["claim_id"]: m for m in self.client.get(path).json()["moments"]}
        self.assertEqual(items()["c1"]["kind"], "position")
        self.assertEqual(items()["c1"]["sources"], [])
        self.assertEqual(items()["c2"]["kind"], "unverified")
        self.assertEqual(items()["c2"]["sources"], [])
        self.hub.publish([_check(cfg.id, "c2", "contradicted", claim_fp=fingerprint(fact)[:16])])
        self.assertEqual(items()["c2"]["kind"], "contradicted")
        self.hub.publish([{**fact, "argument": "A different interpretation."}])
        self.assertEqual(items()["c2"]["kind"], "unverified")
        self.hub.publish([{"type": "claim.retract", "session": cfg.id, "id": "c2"}])
        self.assertNotIn("c2", items())
        self.hub.publish([{**claim, "quote": "Words that are absent from the recording."}])
        self.assertEqual(items(), {})
        self.assertEqual(self.client.get("/live/sessions/missing/highlights").status_code, 404)
