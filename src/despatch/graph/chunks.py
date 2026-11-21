"""Chunk pipeline: per-person speech chunks -> contributions -> the live graph.

For each chunk (README `turn` shape):
1. Transport duplicate (same id, identical event): nothing. A different id with the
   same text is a distinct intervention and is kept.
2. Revision order (README §3): pass 2 is the corrected text and replaces pass 1. A
   pass-1 event arriving after an accepted pass 2 for the same id is ignored. Without
   pass numbers, the latest delivery wins (documented limitation: no revision field).
3. Same text, different speaker metadata (e.g. a name resolved): existing
   contributions are re-attributed; no model call.
4. New or corrected text: a deterministic pre-filter skips procedural chunks; the rest
   are queued for extraction. Up to `extract_concurrency` calls run at once per
   session; each result is committed synchronously against the CURRENT registry and
   only if the chunk text is still the version it was computed from.
5. Each validated contribution becomes an internal source record
   `<chunk_id>@<chunk_version>#<n>`. A chunk's previous contributions are all replaced
   in one patch (fewer or zero new contributions remove old material), and every
   affected (session, topic, subtopic, MP) card is refreshed.

Call policy: one extraction call per accepted chunk version (plus at most
`extract_retries` retries), never per streaming delta; upstream publishes whole turns.
Context per call: the 2 chunks immediately preceding in debate order (by t_start),
400 characters each, read-only.
"""
from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .extraction import (Chunk, ExtractRequest, Extractor, FallbackExtractor, Proposal,
                         validate)
from .models import Claim
from .taxonomy import Taxonomy, name_tokens

if TYPE_CHECKING:
    from .engine import LiveGraph

CONTEXT_CHUNKS = 2
CONTEXT_CHARS = 400


@dataclass
class _ChunkSession:
    id: str
    taxonomy: Taxonomy
    chunks: dict[str, Chunk] = field(default_factory=dict)
    derived: dict[str, list[str]] = field(default_factory=dict)      # chunk id -> contribution ids
    from_model: dict[str, bool] = field(default_factory=dict)        # contribution id -> point source
    diagnostics: dict[str, dict] = field(default_factory=dict)       # chunk id -> last extraction report
    queue: "OrderedDict[str, str]" = field(default_factory=OrderedDict)  # chunk id -> version
    workers: int = 0


class ChunkPipeline:
    def __init__(self, graph: "LiveGraph", extractor: Extractor | None, max_topics: int,
                 max_subtopics: int, max_queue: int, extract_concurrency: int = 2,
                 extract_retries: int = 1):
        self.graph = graph
        self.extractor: Extractor = extractor or FallbackExtractor()
        self._fallback = FallbackExtractor()
        self.max_topics, self.max_subtopics, self.max_queue = max_topics, max_subtopics, max_queue
        self.concurrency, self.retries = max(1, extract_concurrency), max(0, extract_retries)
        self.sessions: dict[str, _ChunkSession] = {}
        self.stats: Counter = Counter()

    def session(self, sid: str) -> _ChunkSession:
        return self.sessions.setdefault(sid, _ChunkSession(sid, Taxonomy(self.max_topics, self.max_subtopics)))

    def pending(self) -> int:
        return sum(len(cs.queue) + cs.workers for cs in self.sessions.values())

    async def ingest(self, raw: dict) -> None:
        chunk = Chunk.model_validate(raw)
        cs = self.session(chunk.session)
        old = cs.chunks.get(chunk.id)
        if old is not None and old.model_dump(by_alias=True) == chunk.model_dump(by_alias=True):
            self.stats["duplicate_events"] += 1
            return
        if old is not None and old.pass_ == 2 and chunk.pass_ == 1:
            self.stats["stale_pass1_ignored"] += 1
            self.graph.log(f"chunk {chunk.id}: pass 1 arrived after the accepted pass 2; ignored")
            return
        cs.chunks[chunk.id] = chunk
        self.stats["accepted_versions"] += 1
        if old is not None and old.version == chunk.version:
            if old.meta_key() != chunk.meta_key() and chunk.id not in cs.queue:
                self._reattribute(cs, chunk)
            return  # a queued/running extraction uses the current metadata when it commits
        reason = chunk.skip_reason()
        if reason or self.extractor.name == "fallback":
            proposals = [] if reason else await self._fallback.extract(self._request(cs, chunk))
            self._apply(cs, chunk, proposals, "skipped: " + reason if reason else "fallback")
            return
        if chunk.id not in cs.queue:
            cs.queue[chunk.id] = chunk.version     # new: to the back
        else:
            cs.queue[chunk.id] = chunk.version     # correction: keeps its place, newest text
            self.stats["coalesced"] += 1
        while len(cs.queue) > self.max_queue:
            dropped, _ = cs.queue.popitem(last=False)
            self.stats["queue_overflow_fallback"] += 1
            self.graph.log(f"extraction queue full: chunk {dropped} uses the fallback")
            c = cs.chunks[dropped]
            self._apply(cs, c, await self._fallback.extract(self._request(cs, c)), "fallback: queue full")
        while cs.workers < min(self.concurrency, len(cs.queue)):
            cs.workers += 1
            self.graph._track(self._worker(cs))

    async def on_close(self) -> None:
        """Unfinished extractions: apply the deterministic fallback (honestly labelled)."""
        for cs in self.sessions.values():
            cs.workers = 0
            while cs.queue:
                cid, version = cs.queue.popitem(last=False)
                c = cs.chunks.get(cid)
                if c is not None and c.version == version:
                    self._apply(cs, c, await self._fallback.extract(self._request(cs, c)),
                                "fallback: cancelled")

    def report(self, sid: str) -> dict:
        cs = self.sessions.get(sid)
        return {"stats": dict(self.stats), "diagnostics": dict(cs.diagnostics) if cs else {},
                "taxonomy": cs.taxonomy.as_payload() if cs else [],
                "aliases": {f"{t}/{a}" if t else a: k for (t, a), k in (cs.taxonomy.aliases.items() if cs else [])}}

    # ------------------------------------------------------------------ internals

    def _context(self, cs: _ChunkSession, chunk: Chunk) -> list[dict]:
        """The chunks immediately before this one in debate order (read-only)."""
        def when(c: Chunk) -> float:
            return c.t_start if c.t_start is not None else c.t_audio
        earlier = sorted((c for c in cs.chunks.values()
                          if c.id != chunk.id and when(c) <= when(chunk)), key=when)
        return [{"chunk_id": c.id, "speaker": c.speaker, "excerpt": c.text[-CONTEXT_CHARS:]}
                for c in earlier[-CONTEXT_CHUNKS:]]

    def _request(self, cs: _ChunkSession, chunk: Chunk) -> ExtractRequest:
        state = self.graph._sessions.get(chunk.session)
        in_use = ({(c.topic_id, state.placement[cid].sub_key) for cid, c in state.claims.items()
                   if cid in state.placement} if state else set())
        return ExtractRequest(chunk.speaker or "Unknown speaker", chunk.party, chunk.text,
                              cs.taxonomy.as_payload(in_use), self._context(cs, chunk))

    async def _worker(self, cs: _ChunkSession) -> None:
        try:
            while cs.queue:
                cid, version = cs.queue.popitem(last=False)
                try:
                    chunk = cs.chunks.get(cid)
                    if chunk is None or chunk.version != version:
                        continue
                    req = self._request(cs, chunk)
                    proposals = None
                    for attempt in range(1 + self.retries):
                        proposals = await self.graph._call(self.extractor.extract(req), f"extract {cid}")
                        if proposals is not None:
                            break
                        self.stats["extract_failures"] += 1
                    current = cs.chunks.get(cid)
                    if current is None or current.version != version:
                        self.stats["superseded_results"] += 1
                        continue  # text changed while the model worked; the newer job decides
                    if proposals is None:
                        self._apply(cs, current, await self._fallback.extract(req), "fallback: model failed")
                    else:
                        self.stats["model_extractions"] += 1
                        self._apply(cs, current, proposals, self.extractor.name, req.context)
                except asyncio.CancelledError:
                    cs.queue[cid] = version
                    cs.queue.move_to_end(cid, last=False)
                    raise
                except Exception as exc:
                    self.graph.log(f"extraction job for {cid} failed: {type(exc).__name__}: {exc}")
        finally:
            cs.workers = max(0, cs.workers - 1)

    def _claim_for(self, chunk: Chunk, cid: str, topic: tuple[str, str], point: str,
                   evidence: str, **extra) -> Claim:
        return Claim(type="contribution", id=cid, session=chunk.session, turn_id=chunk.id,
                     speaker=chunk.speaker, member_id=chunk.member_id, party=chunk.party,
                     topic=topic[1], topic_id=topic[0], argument=point, quote=evidence,
                     t_audio=chunk.t_audio, chunk_id=chunk.id, chunk_version=chunk.version, **extra)

    def _apply(self, cs: _ChunkSession, chunk: Chunk, proposals: list[Proposal], source: str,
               context: list[dict] | None = None) -> None:
        contributions, diag = validate(proposals, chunk, self.graph.log)
        forbidden = name_tokens(chunk.speaker)
        adds, new_ids = [], []
        for i, c in enumerate(contributions):
            p = c.proposal
            topic = cs.taxonomy.topic(p.topic_id, p.new_topic_label, forbidden)
            sub_key, sub_label = cs.taxonomy.subtopic(topic[0], p.subtopic_id, p.new_subtopic_label, forbidden)
            cs.taxonomy.note_example(topic[0], sub_key, p.evidence)
            cid = f"{chunk.id}@{chunk.version}#{i}"
            new_ids.append(cid)
            cs.from_model[cid] = c.point_from_model and source == self.extractor.name != "fallback"
            adds.append((self._claim_for(chunk, cid, topic, c.point, p.evidence,
                                         evidence_spans=[list(s) for s in c.spans],
                                         evidence_ambiguous=c.ambiguous,
                                         context_chunk_ids=[x["chunk_id"] for x in (context or [])]),
                         sub_key, sub_label, cs.from_model[cid]))
        obsolete = [x for x in cs.derived.get(chunk.id, []) if x not in new_ids]
        for x in obsolete:
            cs.from_model.pop(x, None)
        cs.derived[chunk.id] = new_ids
        cs.diagnostics[chunk.id] = {"version": chunk.version, "pass": chunk.pass_, "source": source,
                                    "contributions": new_ids, **diag.as_dict()}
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
        self.stats["reattributed_chunks"] += 1
        if adds:
            self.graph.apply_contributions(chunk.session, [], adds)
