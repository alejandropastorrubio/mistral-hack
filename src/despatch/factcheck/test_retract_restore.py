import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from despatch.factcheck import worker
from despatch.factcheck.prechecked import fingerprint, matches_fingerprint
from despatch.factcheck.worker import Verdict
from despatch.hub.store import Hub
from despatch.live import server
from despatch.translate.schema import RevisionTracker

SESSION = "2016-02-22-retract"
CLAIM = {"type": "claim", "id": "c_1", "session": SESSION, "checkable": True, "topic": "eu", "topic_id": "t_eu",
         "argument": "The deal gives the UK a special status", "t_audio": 3.0}
SOURCE = {"label": "GOV.UK", "url": "https://www.gov.uk/government/publications/x", "quote": "A special status"}


def _hub_transport(hub: Hub, posted: list, stream: httpx.AsyncByteStream | None = None) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, stream=stream)
        if request.method == "GET":
            return httpx.Response(200, json=hub.state(request.url.params["session"]))
        event = json.loads(request.content)
        hub.publish([event])
        posted.append(event)
        return httpx.Response(200, json={"seq": [hub.seq]})
    return httpx.MockTransport(handle)


class RetractTests(unittest.IsolatedAsyncioTestCase):
    async def test_retract_cancels_in_flight_check_and_publishes_nothing_after(self):
        hub = Hub()
        hub.publish([CLAIM])
        posted: list[dict] = []
        investigating, cancelled, retracted = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_investigate(*args, **kwargs):
            investigating.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        class EventStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield f"data: {json.dumps(CLAIM)}\n\n".encode()
                await investigating.wait()
                hub.publish([{"type": "claim.retract", "id": CLAIM["id"], "session": SESSION}])
                retracted.set()
                yield f"data: {json.dumps({'type': 'claim.retract', 'id': CLAIM['id'], 'session': SESSION})}\n\n".encode()
                await asyncio.Future()

        client = httpx.AsyncClient(transport=_hub_transport(hub, posted, EventStream()))
        with (
            patch.dict(os.environ, {"MISTRAL_API_KEY": "offline-test"}),
            patch.dict(worker.prechecked, {}, clear=True),
            patch.object(worker, "load_prechecked", return_value={}),
            patch.object(worker, "Mistral"),
            patch.object(worker.httpx, "AsyncClient", return_value=client),
            patch.object(worker.library, "preload", new_callable=AsyncMock),
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "DEEP_FALLBACK", False),
            patch.object(worker, "RETRIEVER", "official"),
            patch.object(worker, "all_sessions", return_value={}),
            patch.object(worker, "investigate", side_effect=slow_investigate),
        ):
            task = asyncio.create_task(worker.main())
            try:
                await asyncio.wait_for(cancelled.wait(), timeout=2)
                posted_at_retract = len(posted)
                await asyncio.sleep(0.05)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertTrue(retracted.is_set())
        self.assertEqual([event["status"] for event in posted], ["checking"])
        self.assertEqual(len(posted), posted_at_retract)

    def test_fold_ignores_a_check_that_lands_after_the_retract(self):
        check = {"type": "check", "claim_id": "c_1", "session": SESSION, "status": "context", "summary": "Late",
                 "sources": [SOURCE], "revision": 2}
        retract = {"type": "claim.retract", "id": "c_1", "session": SESSION}
        state, _, _ = server._fold_with_meta([CLAIM, {**check, "revision": 1}, retract, check])
        self.assertNotIn("c_1", state["claims"])
        self.assertNotIn("c_1", state["checks"])
        # A claim re-issued after the retract is live again, and its checks count.
        reissued = {**CLAIM, "revision": 5}
        state, _, _ = server._fold_with_meta([CLAIM, retract, reissued, {**check, "revision": 3}])
        self.assertIn("c_1", state["checks"])
        # Unrelated claims are unaffected.
        other = {**check, "claim_id": "c_2"}
        state, _, _ = server._fold_with_meta([retract, other])
        self.assertIn("c_2", state["checks"])

    def test_legacy_check_is_unambiguous_only_until_the_wording_changes(self):
        legacy = {"type": "check", "session": SESSION, "claim_id": "c_1", "status": "context"}
        corrected = {**CLAIM, "argument": "The deal gives no special status."}
        hub = Hub()
        hub.publish([CLAIM, legacy, {**CLAIM, "point": "Display only"}])
        self.assertEqual(hub.state(SESSION)["checks"], [legacy])
        hub.publish([corrected, legacy])
        self.assertEqual(hub.state(SESSION)["checks"], [])
        self.assertEqual(server.fold(hub.events)["checks"], {})
        self.assertEqual(server.fold(server._with_claim_fps(hub.events))["checks"], {})
        hub.publish([{"type": "session.reset", "session": SESSION}, corrected, legacy])
        self.assertEqual(hub.state(SESSION)["checks"], [legacy])

    async def test_stream_reconnect_skips_late_verdict_and_keeps_fresh_one(self):
        hub = Hub()
        corrected = {**CLAIM, "argument": "The deal gives no special status."}
        old = {"type": "check", "session": SESSION, "claim_id": "c_1", "status": "context",
               "claim_fp": fingerprint(CLAIM)[:16], "revision": 8}
        new = {**old, "claim_fp": fingerprint(corrected)[:16], "revision": 1}
        hub.publish([CLAIM, old, corrected, old, new, old])
        with patch.object(server, "hub", hub):
            response = await server.stream(session=SESSION, lang="en", since=2)
            it = response.body_iterator
            try:
                self.assertIn(": connected", await anext(it))
                for seq in (3, 5):
                    chunk = await asyncio.wait_for(anext(it), timeout=2)
                    self.assertTrue(chunk.startswith(f"id: {seq}\n"), chunk)
                    event = json.loads(chunk.split("data: ", 1)[1])
                    self.assertEqual(event["evidence_fp"], new["claim_fp"])
            finally:
                await it.aclose()
        self.assertNotIn("evidence_fp", corrected)
        self.assertNotIn("evidence_fp", new)

    def test_out_of_order_checks_are_revalidated_when_the_claim_arrives(self):
        hub = Hub()
        old = {"type": "check", "session": SESSION, "claim_id": "c_1", "status": "context",
               "claim_fp": fingerprint(CLAIM)[:16]}
        corrected = {**CLAIM, "argument": "Different claim", "revision": 2}
        hub.publish([old, corrected])
        self.assertEqual(hub.state(SESSION)["checks"], [])
        self.assertEqual(server.fold(hub.events)["checks"], {})
        hub.publish([{**old, "claim_fp": None}])
        self.assertEqual(hub.state(SESSION)["checks"], [])
        hub.publish([{**old, "claim_fp": fingerprint(corrected)[:16]}])
        self.assertEqual(len(hub.state(SESSION)["checks"]), 1)

    async def test_hub_ignores_a_late_check_so_a_reemitted_claim_is_checked_again(self):
        hub = Hub()
        claim_fp = fingerprint(CLAIM)[:16]
        hub.publish([CLAIM, {"type": "claim.retract", "id": CLAIM["id"], "session": SESSION}])
        late = {"type": "check", "claim_id": CLAIM["id"], "session": SESSION, "status": "unverified", "final": True,
                "summary": "Late verdict from before the retract.", "conclusion": "", "sources": [],
                "claim_fp": claim_fp, "revision": 4}
        hub.publish([late])  # stored in the log, but it must not attach to the retracted claim
        self.assertEqual(hub.state(SESSION)["checks"], [])
        hub.publish([CLAIM])  # re-emitted with the same id and fingerprint
        state = hub.state(SESSION)
        self.assertEqual([claim["id"] for claim in state["claims"]], [CLAIM["id"]])
        self.assertEqual(state["checks"], [])

        posted: list[dict] = []
        with (
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "all_sessions", return_value={}),
            patch.dict(worker.prechecked, {}, clear=True),
            patch.object(worker, "DEEP_FALLBACK", False),
            patch.object(worker, "RETRIEVER", "official"),
            patch.object(worker, "investigate", new_callable=AsyncMock,
                         return_value=Verdict(status="context", summary="Context", sources=[SOURCE])) as investigate_mock,
        ):
            async with httpx.AsyncClient(transport=_hub_transport(hub, posted)) as client:
                await worker.process(client, MagicMock(), CLAIM, asyncio.Semaphore(1))
        investigate_mock.assert_awaited()
        self.assertEqual(posted[0]["status"], "checking")
        self.assertTrue(posted[-1]["final"])
        self.assertEqual(hub.state(SESSION)["checks"][0]["status"], "context")

        # A check now counts again; a session reset forgets the retraction.
        hub.publish([{"type": "claim.retract", "id": CLAIM["id"], "session": SESSION},
                     {"type": "session.reset", "session": SESSION}, late])
        self.assertEqual(hub.state(SESSION)["checks"][0]["summary"], late["summary"])


class RestoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_point_fingerprint_reuses_only_the_original_claim(self):
        claim = {**CLAIM, "point": "The UK has special status."}
        legacy = hashlib.sha256(json.dumps(claim, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]
        self.assertEqual(fingerprint(CLAIM), fingerprint(claim))
        self.assertEqual(fingerprint(CLAIM), fingerprint({**claim, "point": None}))
        self.assertTrue(matches_fingerprint(claim, legacy))
        self.assertFalse(matches_fingerprint({**claim, "argument": "No special status."}, legacy))
        self.assertFalse(matches_fingerprint({**claim, "speaker": "Other speaker"}, fingerprint(claim)[:16]))
        hub = Hub()
        hub.publish([claim, {"type": "check", "session": SESSION, "claim_id": claim["id"], "status": "supported",
                             "final": True, "sources": [SOURCE], "claim_fp": legacy}])
        posted = []
        with (patch.object(worker, "all_sessions", return_value={}),
              patch.object(worker, "check_revisions", RevisionTracker()),
              patch.object(worker, "verify_budget", worker.SessionVerifyBudget()),
              patch.object(worker, "DEEP_FALLBACK", False),
              patch.object(worker, "investigate", new_callable=AsyncMock) as investigate):
            async with httpx.AsyncClient(transport=_hub_transport(hub, posted)) as client:
                await worker.process(client, MagicMock(), claim, asyncio.Semaphore(1))
        self.assertEqual(posted, [])
        investigate.assert_not_awaited()

    def test_restore_injects_claim_fp_into_legacy_checks(self):
        older = {**CLAIM, "revision": 1, "argument": "Older wording"}
        latest = {**CLAIM, "revision": 2}
        legacy = {"type": "check", "claim_id": "c_1", "session": SESSION, "status": "supported", "final": True,
                  "sources": [SOURCE], "revision": 4}
        stamped = {**legacy, "claim_id": "c_9", "claim_fp": "0123456789abcdef"}
        orphan = {**legacy, "claim_id": "c_404"}
        out = server._with_claim_fps([older, legacy, latest, legacy, stamped, orphan])
        self.assertEqual(out[1]["claim_fp"], fingerprint(older)[:16])
        self.assertNotIn("claim_fp", out[3])  # either version could have produced this late result
        self.assertEqual(out[4]["claim_fp"], "0123456789abcdef")
        self.assertNotIn("claim_fp", out[5])
        self.assertNotIn("claim_fp", legacy)  # the snapshot's own events are not mutated

    async def test_restored_final_check_is_not_overwritten_by_replayed_claim(self):
        final = {"type": "check", "id": "k_1", "claim_id": "c_1", "session": SESSION, "status": "supported",
                 "summary": "Backed by the deal text.", "conclusion": "Supported.", "sources": [SOURCE],
                 "final": True, "revision": 7, "t_audio": 3.0, "source_lang": "en"}
        hub = Hub()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshot = root / f"_local/live/pitch-snapshot-{server.PORT}.jsonl"
            snapshot.parent.mkdir(parents=True)
            snapshot.write_text("\n".join(json.dumps(event) for event in (CLAIM, final)) + "\n")

            def reset(session):
                hub.publish([{"type": "session.reset", "session": session}])

            with (
                patch.object(server, "ROOT", root),
                patch.object(server, "hub", hub),
                patch.object(server, "known", return_value=True),
                patch.object(server, "_reset_session_state", side_effect=reset),
                patch.object(server, "revisions", RevisionTracker()),
                patch.object(server, "runtime", AsyncMock(return_value=SimpleNamespace(coverage=[]))),
            ):
                result = await server.restore(SESSION)
        self.assertEqual(result["restored"], SESSION)
        restored = hub.state(SESSION)["checks"][0]
        self.assertEqual(restored["claim_fp"], fingerprint(CLAIM)[:16])

        posted: list[dict] = []
        with (
            patch.object(worker, "check_revisions", RevisionTracker()),
            patch.object(worker, "all_sessions", return_value={}),
            patch.object(worker, "investigate", new_callable=AsyncMock) as investigate_mock,
        ):
            async with httpx.AsyncClient(transport=_hub_transport(hub, posted)) as client:
                await worker.process(client, MagicMock(), CLAIM, asyncio.Semaphore(1))
                self.assertEqual(posted, [])
                investigate_mock.assert_not_awaited()
                # A changed claim (different fingerprint) is checked again.
                changed = {**CLAIM, "argument": "A different claim", "revision": 9}
                hub.publish([changed])
                investigate_mock.return_value = Verdict(status="context", summary="Context")
                with patch.object(worker, "DEEP_FALLBACK", False), patch.object(worker, "RETRIEVER", "official"):
                    await worker.process(client, MagicMock(), changed, asyncio.Semaphore(1))
        self.assertEqual(posted[0]["status"], "checking")
        self.assertEqual({event["claim_fp"] for event in posted}, {fingerprint(changed)[:16]})

    async def test_superseded_claim_version_is_not_checked(self):
        hub = Hub()
        newer = {**CLAIM, "argument": "Newer wording", "revision": 2}
        hub.publish([{**CLAIM, "revision": 1}, newer])
        posted: list[dict] = []
        with patch.object(worker, "check_revisions", RevisionTracker()), \
             patch.object(worker, "all_sessions", return_value={}), \
             patch.object(worker, "investigate", new_callable=AsyncMock) as investigate_mock:
            async with httpx.AsyncClient(transport=_hub_transport(hub, posted)) as client:
                await worker.process(client, MagicMock(), {**CLAIM, "revision": 1}, asyncio.Semaphore(1))
        self.assertEqual(posted, [])
        investigate_mock.assert_not_awaited()

    async def test_prechecked_result_carries_claim_fp(self):
        hub = Hub()
        hub.publish([CLAIM])
        posted: list[dict] = []
        ready = {"status": "context", "summary": "Precomputed", "sources": [SOURCE]}
        with patch.dict(worker.prechecked, {fingerprint(CLAIM): ready}, clear=True), \
             patch.object(worker, "check_revisions", RevisionTracker()), \
             patch.object(worker, "all_sessions", return_value={}):
            async with httpx.AsyncClient(transport=_hub_transport(hub, posted)) as client:
                await worker.process(client, MagicMock(), CLAIM, asyncio.Semaphore(1))
                self.assertEqual([event["status"] for event in posted], ["checking", "context"])
                self.assertTrue(all(event["claim_fp"] == fingerprint(CLAIM)[:16] for event in posted))
                # Replaying the same claim after the final prechecked result publishes nothing more.
                await worker.process(client, MagicMock(), CLAIM, asyncio.Semaphore(1))
        self.assertEqual(len(posted), 2)


if __name__ == "__main__":
    unittest.main()
