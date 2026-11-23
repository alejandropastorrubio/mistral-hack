"""Chunk pipeline: per-person speech chunks -> contributions -> the live graph.

For each chunk (README `turn` shape):
1. Transport duplicate (same id, identical event): nothing. A different id with the
   same text is a distinct intervention and is kept.
2. Revision order (README §3): pass 2 is the corrected text and replaces pass 1. A
   pass-1 event arriving after an accepted pass 2 for the same id is ignored. Without
   pass numbers, the latest delivery wins (documented limitation: no revision field).
3. Same text, different speaker metadata (e.g. a name resolved): existing
   contributions are re-attributed; no model call.
4. New or corrected text: a deterministic pre-filter skips ritual/courtesy chunks and
   the chair's calls (by pattern, never by length); the rest are queued for extraction.
   Up to `extract_concurrency` calls run at once per session; each result is committed
   synchronously against the CURRENT registry and only if the chunk text is still the
   version it was computed from.
5. Each validated contribution becomes an internal source record
   `<chunk_id>@<chunk_version>#<n>`. A chunk's previous contributions are all replaced
   in one patch (fewer or zero new contributions remove old material), and every
   affected (session, topic, subtopic, MP) card is refreshed.

Processing ledger: one entry per (chunk id, text version), with a state:
  received -> pending -> processing -> processed | failed      (model path)
  received -> non_substantive                                   (pre-filter)
  any state -> superseded                                       (a newer version arrived)
`processed` with zero contributions is a valid answer ("nothing substantive"); `failed`
records the actual error (timeout, exception, invalid model output) and that the
deterministic fallback was applied. A version is committed at most once: the job checks
the ledger before calling the model and before applying the result, so retries,
duplicate deliveries and concurrent workers cannot process the same version twice.

Call policy: one extraction call per accepted chunk version (plus at most
`extract_retries` retries), never per streaming delta; upstream publishes whole turns.
Context per call: the 2 chunks immediately preceding in debate order (by t_start),
400 characters each, read-only. Supplementary fields on a chunk (glossaries, notes)
are never sent to the model.
"""
from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .extraction import (REVIEW_ZERO_WORDS, Chunk, ExtractRequest, Extractor,
                         FallbackExtractor, Proposal, is_chair, validate)
from .models import Claim
from .taxonomy import GENERAL, OTHER_SUB, Taxonomy, id_as_label, name_tokens

if TYPE_CHECKING:
    from .engine import LiveGraph

CONTEXT_CHUNKS = 2
CONTEXT_CHARS = 400
OPEN_STATES = ("received", "pending", "processing")


@dataclass
class LedgerEntry:
    chunk_id: str
    version: str
    pass_: int | None
    seq: int
    words: int
    state: str = "received"
    reason: str = ""
    attempts: int = 0
    errors: list[str] = field(default_factory=list)
    contributions: list[str] = field(default_factory=list)
    committed: bool = False
    review: bool = False

    def as_dict(self) -> dict:
        return {"chunk_id": self.chunk_id, "version": self.version, "pass": self.pass_,
                "state": self.state, "reason": self.reason, "attempts": self.attempts,
                "errors": list(self.errors), "contributions": list(self.contributions),
                "review": self.review, "words": self.words}


@dataclass
class _ChunkSession:
    id: str
    taxonomy: Taxonomy
    chunks: dict[str, Chunk] = field(default_factory=dict)
    derived: dict[str, list[str]] = field(default_factory=dict)      # chunk id -> contribution ids
    from_model: dict[str, bool] = field(default_factory=dict)        # contribution id -> point source
    diagnostics: dict[str, dict] = field(default_factory=dict)       # chunk id -> last extraction report
    ledger: dict[tuple[str, str], LedgerEntry] = field(default_factory=dict)
    queue: "OrderedDict[str, str]" = field(default_factory=OrderedDict)  # chunk id -> version
    workers: int = 0
    seq: int = 0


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
        if sid not in self.sessions:
            self.sessions[sid] = _ChunkSession(sid, Taxonomy(self.max_topics, self.max_subtopics,
                                                             embedder=self.graph.embedder))
        return self.sessions[sid]

    def pending(self) -> int:
        return sum(len(cs.queue) + cs.workers for cs in self.sessions.values())

    # ------------------------------------------------------------------ ledger

    def _entry(self, cs: _ChunkSession, chunk: Chunk) -> LedgerEntry:
        key = (chunk.id, chunk.version)
        if key not in cs.ledger:
            cs.seq += 1
            cs.ledger[key] = LedgerEntry(chunk.id, chunk.version, chunk.pass_, cs.seq, len(chunk.text.split()))
        return cs.ledger[key]

    def _supersede_others(self, cs: _ChunkSession, chunk: Chunk) -> None:
        for (cid, version), e in cs.ledger.items():
            if cid == chunk.id and version != chunk.version and e.state != "superseded":
                was = e.state
                e.state = "superseded"
                e.reason = (f"replaced by version {chunk.version} before processing finished"
                            if was in OPEN_STATES else f"replaced by version {chunk.version} (was {was})")
                self.stats["superseded_versions"] += 1

    # ------------------------------------------------------------------ input

    async def ingest(self, raw: dict) -> None:
        chunk = Chunk.model_validate(raw)
        cs = self.session(chunk.session)
        old = cs.chunks.get(chunk.id)
        if old is not None and old.model_dump(by_alias=True) == chunk.model_dump(by_alias=True):
            self.stats["duplicate_events"] += 1
            return
        if old is not None and old.pass_ == 2 and chunk.pass_ == 1 and old.version != chunk.version:
            self.stats["stale_pass1_ignored"] += 1
            e = self._entry(cs, chunk)
            if not e.committed:
                e.state, e.reason = "superseded", "pass 1 arrived after the accepted pass 2; ignored"
            self.graph.log(f"chunk {chunk.id}: pass 1 arrived after the accepted pass 2; ignored")
            return
        cs.chunks[chunk.id] = chunk
        self.stats["accepted_versions"] += 1
        entry = self._entry(cs, chunk)
        if old is not None and old.version == chunk.version:
            if old.meta_key() != chunk.meta_key() and chunk.id not in cs.queue:
                self._reattribute(cs, chunk)
            return  # a queued/running extraction uses the current metadata when it commits
        self._supersede_others(cs, chunk)
        if entry.state == "superseded":
            # The text went back to an earlier version (A -> B -> A): a new revision of the
            # chunk, so A is processed again. Only a current, committed version is skipped.
            entry.committed, entry.contributions, entry.review = False, [], False
            entry.state, entry.reason = "received", "re-received after being superseded"
        elif entry.committed:
            return
        reason = chunk.skip_reason()
        if reason:
            entry.state, entry.reason = "non_substantive", reason
            self._apply(cs, chunk, [], "skipped: " + reason, entry=entry)
            return
        if self.extractor.name == "fallback":
            self._apply(cs, chunk, await self._fallback.extract(self._request(cs, chunk)), "fallback", entry=entry)
            entry.state = "processed"
            entry.reason = (f"no model configured: {len(entry.contributions)} verbatim excerpt(s)"
                            if entry.contributions else
                            "no model configured: the chair's speech is not excerpted"
                            if is_chair(chunk.speaker, chunk.party) else
                            "no model configured and no non-procedural sentence")
            return
        entry.state = "pending"
        if chunk.id in cs.queue:
            self.stats["coalesced"] += 1   # a correction keeps its queue position, newest text
        cs.queue[chunk.id] = chunk.version
        while len(cs.queue) > self.max_queue:
            dropped, version = cs.queue.popitem(last=False)
            self.stats["queue_overflow_fallback"] += 1
            self.graph.log(f"extraction queue full: chunk {dropped} uses the fallback")
            c = cs.chunks[dropped]
            e = cs.ledger[(dropped, version)]
            self._apply(cs, c, await self._fallback.extract(self._request(cs, c)), "fallback: queue full", entry=e)
            e.state, e.reason = "failed", "not sent to the model: extraction queue full; fallback applied"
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
                e = cs.ledger.get((cid, version))
                if c is not None and c.version == version and e is not None and not e.committed:
                    self._apply(cs, c, await self._fallback.extract(self._request(cs, c)),
                                "fallback: cancelled", entry=e)
                    e.state, e.reason = "failed", "cancelled before extraction finished; fallback applied"
            for e in cs.ledger.values():
                if e.state == "processing" and not e.committed:
                    c = cs.chunks.get(e.chunk_id)
                    if c is not None and c.version == e.version:
                        self._apply(cs, c, await self._fallback.extract(self._request(cs, c)),
                                    "fallback: cancelled", entry=e)
                        e.state, e.reason = "failed", "cancelled during extraction; fallback applied"

    def report(self, sid: str) -> dict:
        cs = self.sessions.get(sid)
        if cs is None:
            return {"stats": dict(self.stats), "diagnostics": {}, "taxonomy": [], "aliases": {},
                    "ledger": [], "no_contributions": []}
        ledger = sorted(cs.ledger.values(), key=lambda e: e.seq)
        current = {cid: c.version for cid, c in cs.chunks.items()}
        no_contrib = []
        for e in ledger:
            if current.get(e.chunk_id) != e.version or e.contributions:
                continue
            d = cs.diagnostics.get(e.chunk_id, {})
            no_contrib.append({"chunk_id": e.chunk_id, "version": e.version, "state": e.state,
                               "reason": e.reason, "review": e.review,
                               "dropped": d.get("dropped", []), "unassigned": d.get("unassigned", [])})
        return {"stats": dict(self.stats), "diagnostics": dict(cs.diagnostics),
                "taxonomy": cs.taxonomy.as_payload(),
                "aliases": {f"{t}/{a}" if t else a: k for (t, a), k in cs.taxonomy.aliases.items()},
                "embedding_merges": list(cs.taxonomy.embed_merges),
                "ledger": [e.as_dict() for e in ledger], "no_contributions": no_contrib}

    # ------------------------------------------------------------------ internals

    async def _prefetch_labels(self, cs: _ChunkSession, proposals: list[Proposal] | None) -> None:
        """Fetch vectors for the subtopic names the commit may compare (it cannot await)."""
        emb = cs.taxonomy.embedder
        if emb is None or not proposals:
            return
        labels = [l for subs in cs.taxonomy.subtopics.values() for k, l in subs.items()
                  if k not in (GENERAL, OTHER_SUB)]
        for p in proposals:
            for cand in (p.new_subtopic_label, id_as_label(p.subtopic_id)):
                if cand:
                    labels.append(cand)
                    if p.referent:   # the taxonomy may prefix a generic label with the referent
                        labels.append(f"{p.referent} {cand.lower()}")
        await emb.prefetch(labels)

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
                entry = cs.ledger.get((cid, version))
                try:
                    chunk = cs.chunks.get(cid)
                    if entry is None or entry.state != "pending" or entry.committed:
                        self.stats["duplicate_jobs_skipped"] += 1
                        continue
                    if chunk is None or chunk.version != version:
                        continue  # superseded; the ledger already says so
                    entry.state = "processing"
                    req = self._request(cs, chunk)
                    proposals = None
                    for _ in range(1 + self.retries):
                        entry.attempts += 1
                        proposals, error = await self.graph._call_ex(self.extractor.extract(req), f"extract {cid}")
                        if error is None:
                            break
                        entry.errors.append(error)
                        self.stats["extract_failures"] += 1
                    # Before the staleness checks below, so they also cover this await.
                    await self._prefetch_labels(cs, proposals)
                    current = cs.chunks.get(cid)
                    if current is None or current.version != version or entry.state == "superseded":
                        self.stats["superseded_results"] += 1
                        if entry.state != "superseded":
                            entry.state, entry.reason = "superseded", "text changed while the model worked"
                        continue
                    if entry.committed:
                        self.stats["duplicate_jobs_skipped"] += 1
                        continue
                    if proposals is None:
                        self._apply(cs, current, await self._fallback.extract(req), "fallback: model failed", entry=entry)
                        entry.state = "failed"
                        entry.reason = (f"{entry.errors[-1] if entry.errors else 'model failed'}; "
                                        f"fallback applied ({len(entry.contributions)} excerpt(s))")
                    else:
                        self.stats["model_extractions"] += 1
                        self._apply(cs, current, proposals, self.extractor.name, req.context, entry=entry)
                        entry.state = "processed"
                        n = len(entry.contributions)
                        if n:
                            entry.reason = f"{n} contribution(s)"
                        else:
                            entry.reason = ("model returned no substantive contributions" if not proposals
                                            else "all proposed contributions were rejected (see diagnostics)")
                            entry.review = entry.words >= REVIEW_ZERO_WORDS
                except asyncio.CancelledError:
                    if entry is not None and not entry.committed and entry.state == "processing":
                        entry.state = "pending"
                    cs.queue[cid] = version
                    cs.queue.move_to_end(cid, last=False)
                    raise
                except Exception as exc:
                    self.graph.log(f"extraction job for {cid} failed: {type(exc).__name__}: {exc}")
                    if entry is not None and not entry.committed:
                        entry.state, entry.reason = "failed", f"internal error: {type(exc).__name__}: {exc}"
        finally:
            cs.workers = max(0, cs.workers - 1)

    def _claim_for(self, chunk: Chunk, cid: str, topic: tuple[str, str], point: str,
                   evidence: str, **extra) -> Claim:
        return Claim(type="contribution", id=cid, session=chunk.session, turn_id=chunk.id,
                     speaker=chunk.speaker, member_id=chunk.member_id, party=chunk.party,
                     topic=topic[1], topic_id=topic[0], argument=point, quote=evidence,
                     t_audio=chunk.t_audio, chunk_id=chunk.id, chunk_version=chunk.version, **extra)

    def _apply(self, cs: _ChunkSession, chunk: Chunk, proposals: list[Proposal], source: str,
               context: list[dict] | None = None, *, entry: LedgerEntry) -> None:
        if entry.committed:  # a version is committed at most once
            self.stats["duplicate_commits_prevented"] += 1
            return
        contributions, diag = validate(proposals, chunk, self.graph.log)
        forbidden = name_tokens(chunk.speaker)
        adds, new_ids = [], []
        for i, c in enumerate(contributions):
            p = c.proposal
            if c.uncertain:   # kept, but not forced into a category
                topic = cs.taxonomy.topic(None, None, forbidden)
                sub_key, sub_label = cs.taxonomy.subtopic(topic[0], None, None, forbidden)
            else:
                topic = cs.taxonomy.topic(p.topic_id, p.new_topic_label, forbidden)
                sub_key, sub_label = cs.taxonomy.subtopic(topic[0], p.subtopic_id, p.new_subtopic_label,
                                                          forbidden, referent=c.referent)
            cs.taxonomy.note_example(topic[0], sub_key, p.evidence)
            cid = f"{chunk.id}@{chunk.version}#{i}"
            new_ids.append(cid)
            cs.from_model[cid] = c.point_from_model and source == self.extractor.name != "fallback"
            adds.append((self._claim_for(chunk, cid, topic, c.point, p.evidence,
                                         evidence_spans=[list(s) for s in c.spans],
                                         evidence_ambiguous=c.ambiguous,
                                         basis=c.basis, assignment="uncertain" if c.uncertain else "clear",
                                         extracted_by=source,
                                         # Where the taxonomy filed it: used if the salience gate
                                         # holds it now and it becomes visible later.
                                         reconciled_subtopic=sub_key, reconciled_subtopic_label=sub_label,
                                         referent=c.referent,
                                         proposed_topic=p.new_topic_label or p.topic_id,
                                         proposed_subtopic=p.new_subtopic_label or p.subtopic_id,
                                         context_chunk_ids=[x["chunk_id"] for x in (context or [])]),
                         sub_key, sub_label, cs.from_model[cid]))
        obsolete = [x for x in cs.derived.get(chunk.id, []) if x not in new_ids]
        for x in obsolete:
            cs.from_model.pop(x, None)
        cs.derived[chunk.id] = new_ids
        entry.contributions = list(new_ids)
        entry.committed = True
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
            if cid in state.placement:
                sub_key = state.placement[cid].sub_key
                label = state.sub_label(old.topic_id, sub_key)
            else:   # held, filtered or merged by the salience gate: not on the map right now
                sub_key = getattr(old, "reconciled_subtopic", None) or GENERAL
                label = getattr(old, "reconciled_subtopic_label", None) or state.sub_label(old.topic_id, sub_key)
            adds.append((claim, sub_key, label, cs.from_model.get(cid, False)))
        self.stats["reattributed_chunks"] += 1
        if adds:
            self.graph.apply_contributions(chunk.session, [], adds)
