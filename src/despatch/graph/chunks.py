"""Chunk pipeline: per-person speech chunks -> contributions -> the live graph.

For each chunk (README `turn` shape):
1. Exact duplicate: nothing. Same text, different speaker metadata (e.g. a name
   resolved): the existing contributions are re-attributed, with no model call.
2. New or corrected text: queue an extraction job. Jobs run one at a time per session
   (the taxonomy is session-wide), bounded, with a timeout and a stale check.
3. Each validated contribution becomes an internal source record
   `<chunk_id>@<chunk_version>#<n>` placed directly in its reconciled topic/subtopic.
   A corrected chunk's earlier contributions are all replaced in the same patch,
   and every affected MP card is refreshed.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .extraction import (Chunk, ExtractRequest, Extractor, FallbackExtractor, Proposal,
                         validate)
from .models import Claim
from .taxonomy import Taxonomy

if TYPE_CHECKING:
    from .engine import LiveGraph

CONTEXT_CHARS = 400


@dataclass
class _ChunkSession:
    id: str
    taxonomy: Taxonomy
    chunks: dict[str, Chunk] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    derived: dict[str, list[str]] = field(default_factory=dict)      # chunk id -> contribution ids
    from_model: dict[str, bool] = field(default_factory=dict)        # contribution id -> point source
    queue: "OrderedDict[str, str]" = field(default_factory=OrderedDict)  # chunk id -> version
    task: asyncio.Task | None = None


class ChunkPipeline:
    def __init__(self, graph: "LiveGraph", extractor: Extractor | None,
                 max_topics: int, max_subtopics: int, max_queue: int):
        self.graph = graph
        self.extractor: Extractor = extractor or FallbackExtractor()
        self._fallback = FallbackExtractor()
        self.max_topics, self.max_subtopics, self.max_queue = max_topics, max_subtopics, max_queue
        self.sessions: dict[str, _ChunkSession] = {}

    def session(self, sid: str) -> _ChunkSession:
        return self.sessions.setdefault(sid, _ChunkSession(sid, Taxonomy(self.max_topics, self.max_subtopics)))

    def pending(self) -> int:
        return sum(len(cs.queue) + (cs.task is not None) for cs in self.sessions.values())

    async def ingest(self, raw: dict) -> None:
        chunk = Chunk.model_validate(raw)
        cs = self.session(chunk.session)
        old = cs.chunks.get(chunk.id)
        if old is not None and old.model_dump(by_alias=True) == chunk.model_dump(by_alias=True):
            return
        cs.chunks[chunk.id] = chunk
        if chunk.id not in cs.order:
            cs.order.append(chunk.id)
        if old is not None and old.version == chunk.version:
            if old.meta_key() != chunk.meta_key() and chunk.id not in cs.queue:
                self._reattribute(cs, chunk)
            return  # a queued extraction will use the current metadata when it applies
        if self.extractor.name == "fallback":
            self._apply(cs, chunk, await self._fallback.extract(self._request(cs, chunk)))
            return
        cs.queue[chunk.id] = chunk.version
        cs.queue.move_to_end(chunk.id)
        while len(cs.queue) > self.max_queue:
            dropped, _ = cs.queue.popitem(last=False)
            self.graph.log(f"extraction queue full: chunk {dropped} uses the fallback")
            c = cs.chunks[dropped]
            self._apply(cs, c, await self._fallback.extract(self._request(cs, c)))
        if cs.task is None:
            cs.task = self.graph._track(self._worker(cs))

    async def on_close(self) -> None:
        """Cancelled or unfinished extractions: apply the deterministic fallback."""
        for cs in self.sessions.values():
            cs.task = None
            while cs.queue:
                cid, version = cs.queue.popitem(last=False)
                c = cs.chunks.get(cid)
                if c is not None and c.version == version:
                    self._apply(cs, c, await self._fallback.extract(self._request(cs, c)))

    # ------------------------------------------------------------------ internals

    def _request(self, cs: _ChunkSession, chunk: Chunk) -> ExtractRequest:
        context = None
        idx = cs.order.index(chunk.id)
        if idx > 0:
            prev = cs.chunks[cs.order[idx - 1]]
            context = {"speaker": prev.speaker, "excerpt": prev.text[-CONTEXT_CHARS:]}
        return ExtractRequest(chunk.speaker or "Unknown speaker", chunk.party, chunk.text,
                              cs.taxonomy.as_payload(), context)

    async def _worker(self, cs: _ChunkSession) -> None:
        try:
            while cs.queue:
                cid, version = cs.queue.popitem(last=False)
                try:
                    chunk = cs.chunks.get(cid)
                    if chunk is None or chunk.version != version:
                        continue
                    req = self._request(cs, chunk)
                    proposals = await self.graph._call(self.extractor.extract(req), f"extract {cid}")
                    current = cs.chunks.get(cid)
                    if current is None or current.version != version:
                        continue  # text changed while the model worked; newer job is queued
                    if proposals is None:
                        proposals = await self._fallback.extract(req)
                    self._apply(cs, current, proposals)
                except asyncio.CancelledError:
                    cs.queue[cid] = version  # let on_close apply the fallback
                    cs.queue.move_to_end(cid, last=False)
                    raise
                except Exception as exc:
                    self.graph.log(f"extraction job for {cid} failed: {type(exc).__name__}: {exc}")
        finally:
            cs.task = None

    def _claim_for(self, chunk: Chunk, cid: str, topic: tuple[str, str], point: str,
                   evidence: str) -> Claim:
        return Claim(type="contribution", id=cid, session=chunk.session, turn_id=chunk.id,
                     speaker=chunk.speaker, member_id=chunk.member_id, party=chunk.party,
                     topic=topic[1], topic_id=topic[0], argument=point, quote=evidence,
                     t_audio=chunk.t_audio, chunk_id=chunk.id, chunk_version=chunk.version)

    def _apply(self, cs: _ChunkSession, chunk: Chunk, proposals: list[Proposal]) -> None:
        contributions = validate(proposals, chunk, self.graph.log)
        adds, new_ids = [], []
        for i, c in enumerate(contributions):
            p = c.proposal
            topic = cs.taxonomy.topic(p.topic_id, p.new_topic_label)
            sub_key, sub_label = cs.taxonomy.subtopic(topic[0], p.subtopic_id, p.new_subtopic_label)
            cid = f"{chunk.id}@{chunk.version}#{i}"
            new_ids.append(cid)
            cs.from_model[cid] = c.point_from_model and self.extractor.name != "fallback"
            adds.append((self._claim_for(chunk, cid, topic, c.point, p.evidence),
                         sub_key, sub_label, cs.from_model[cid]))
        obsolete = [x for x in cs.derived.get(chunk.id, []) if x not in new_ids]
        for x in obsolete:
            cs.from_model.pop(x, None)
        cs.derived[chunk.id] = new_ids
        self.graph.apply_contributions(chunk.session, obsolete, adds)

    def _reattribute(self, cs: _ChunkSession, chunk: Chunk) -> None:
        state = self.graph._sessions.get(chunk.session)
        if state is None:
            return
        adds = []
        for cid in cs.derived.get(chunk.id, []):
            old = state.claims.get(cid)
            if old is None:
                continue
            claim = old.model_copy(update={"speaker": chunk.speaker, "member_id": chunk.member_id,
                                           "party": chunk.party, "t_audio": chunk.t_audio})
            sub_key = state.placement[cid].sub_key
            adds.append((claim, sub_key, state.sub_label(old.topic_id, sub_key), cs.from_model.get(cid, False)))
        if adds:
            self.graph.apply_contributions(chunk.session, [], adds)
