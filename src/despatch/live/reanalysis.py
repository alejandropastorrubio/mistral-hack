"""A private batch attempt. Only a complete replacement reaches the public event log."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from uuid import uuid4

import httpx
from mistralai.client import Mistral

from despatch.hub.store import Hub, SessionState
from despatch.translate import RevisionTracker


def _passage(turn: dict) -> tuple:
    return turn.get("t_start"), turn.get("t_end"), turn.get("text")


class Reanalysis:
    def __init__(self, current: SessionState):
        self.base = current
        self.session = current.session
        self.hub = Hub()
        self.revisions = RevisionTracker()
        self.failed = False
        self.faces: dict[str, bytes] = {}
        self.face_version = uuid4().hex
        self.reviewed = {_passage(t): t for t in current.turns.values() if t.get("identity_review_id")}

    def apply_review(self, turn: dict) -> None:
        """Turn numbering can change. Require the exact recording interval and words."""
        previous = self.reviewed.get(_passage(turn))
        if not previous or turn.get("identity_review_id"):
            return
        fields = previous["identity_previous"]
        turn["identity_previous"] = {key: turn.get(key) for key in fields}
        for key in (*fields, "identity_review_id", "identity_evidence"):
            turn[key] = previous.get(key)

    async def verify(self, rt) -> None:
        """Run the normal checker against unpublished turns before composing the briefing."""
        from despatch.factcheck import worker

        state = self.hub.sessions.get(self.session)
        claims = [c for c in state.claims.values() if c.get("checkable")] if state else []
        if not claims or not worker.session_supported(self.session):
            return
        local = worker.DraftChecks(state.turns, rt.publish)
        semaphore = asyncio.Semaphore(int(os.getenv("DESPATCH_FACTCHECK_CONCURRENCY", "6")))
        async with (Mistral(api_key=os.environ["MISTRAL_API_KEY"]) as mistral,
                    httpx.AsyncClient(headers={"User-Agent": "DespatchFactCheck/0.1"}) as client):
            async with asyncio.TaskGroup() as tasks:
                for claim in claims:
                    tasks.create_task(worker.process(client, mistral, claim, semaphore, session=rt.cfg, draft=local))
        for claim in claims:
            check = state.checks.get(claim["id"])
            if not check or not check.get("final") or worker.transient_failure(check):
                raise RuntimeError("Verification failed. The previous analysis was kept.")

    def validate_turns(self, expected: int) -> SessionState:
        state = self.hub.sessions.get(self.session)
        if (self.failed or not state or not state.turns or len(state.turns) != expected
                or any(not (t.get("text") or "").strip() for t in state.turns.values())
                or any(i.get("analysis") == "failed" for i in state.insights.values())):
            raise RuntimeError("Incomplete analysis. The previous analysis was kept.")

        def reviews(snapshot):
            return sorted(t["identity_review_id"] for t in snapshot.turns.values() if t.get("identity_review_id"))

        # This also catches reviews made or undone while the provider was running.
        if reviews(state) != reviews(self.base):
            raise RuntimeError("Speaker reviews could not be matched. The previous analysis was kept.")
        return state

    def commit(self, live: Hub, result: dict, auto_briefing: bool, faces_dir: Path) -> None:
        if live.sessions.get(self.session) is not self.base:
            raise RuntimeError("The active analysis changed during this attempt.")
        state = self.validate_turns(result.get("turns", 0))
        if auto_briefing and sum(t.get("side") != "chair" for t in state.turns.values()) >= 2 and not state.briefing:
            raise RuntimeError("Briefing failed. The previous analysis was kept.")
        task = asyncio.current_task()
        if task and task.cancelling():
            raise asyncio.CancelledError
        sid = "".join(c for c in self.session if c.isalnum() or c == "-")
        folder = faces_dir / sid / self.face_version
        if self.faces:
            folder.mkdir(parents=True)
        try:
            for name, data in self.faces.items():
                (folder / name).write_bytes(data)
            live.replace_session(self.session, self.hub)
        except BaseException:
            if self.faces:
                shutil.rmtree(folder, ignore_errors=True)
            raise
