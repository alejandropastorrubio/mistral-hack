"""Live graph engine: Topic -> Subtopic -> MP card (with 1–4 neutral bullets).

Visible graph: `topic`, `subtopic` and `mp` nodes; `subtopic_of` and `spoke_on`
membership edges. Claims are internal source material. Nothing in this module reads
`stance`, `check`, `checkable` or `responds_to_turn`, and there is no political
analysis, comparison or relation step anywhere in the live execution path.

Flow
1. `await ingest(claim)` stores the claim and returns the immediate patches.
   A new or content-changed claim is shown at once under "General discussion"
   (an honest fallback group) with source-based bullets and `summary_status: pending`.
2. With a model provider, a per-topic background worker places the claim in a
   content-based subtopic and rewrites that MP's bullets. Its patches go to an
   outbox: read them with `take_patches()` / `next_patch()`; wait with `drain()`.
   Jobs are serialized per topic, bounded and coalesced; every result is checked
   against the source versions it was computed from before it is applied.
3. Patches are diffs between the desired graph and what was already emitted, so
   replaying all patches in order reproduces `snapshot()["nodes"/"edges"]`.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Awaitable, Callable, TypeVar

from . import fidelity
from .embeddings import LabelEmbedder, best_match, default_embedder
from . import salience as sal
from .chunks import ChunkPipeline
from .extraction import Extractor, InvalidModelOutput
from .models import (MAX_BULLETS, Bullet, Claim, Speaker, Statement, fingerprint,
                     looks_neutral, mp_node_id, redact, slug, speaker_of, subtopic_node_id,
                     topic_node_id)
from .summarizers import (GENERAL_LABEL, OTHER_LABEL, FallbackSummarizer, PlaceRequest,
                          PlaceResult, Summarizer, SummaryRequest, fallback_bullets)
from .taxonomy import UNSORTED, UNSORTED_LABEL, subject_of

T = TypeVar("T")
GENERAL = slug(GENERAL_LABEL)   # "general-discussion"
OTHER = slug(OTHER_LABEL)       # "other-discussion"
MAX_BULLET_CHARS = 240
NO_AUDIO = {"status": "not_generated", "url": None, "content_version": None}
SUMMARY_INPUT_CHARS = 6000   # bound on statement text sent per summary call
TOPIC_GROUPING = {"unsorted-speech": "unsorted", "other-topics": "other"}
_STOP = {"and", "or", "of", "the", "a", "an", "on", "for", "in", "to", "with", "about"}


@dataclass
class _Placement:
    sub_key: str
    state: str  # "interim" (refinement queued), "accepted" (model placed), "fallback"


@dataclass
class _Summary:
    version: str
    bullets: list[Bullet]


@dataclass
class _TopicQueue:
    place: "OrderedDict[str, str]" = field(default_factory=OrderedDict)  # claim_id -> live_key
    refresh: "OrderedDict[tuple[str, str], None]" = field(default_factory=OrderedDict)
    busy: set = field(default_factory=set)   # (sub_key, speaker_key) refreshes running now
    task: asyncio.Task | None = None


@dataclass
class _Session:
    id: str
    claims: dict[str, Claim] = field(default_factory=dict)
    checks: dict[str, dict] = field(default_factory=dict)          # stored, never shown live
    placement: dict[str, _Placement] = field(default_factory=dict)
    topic_labels: dict[str, str] = field(default_factory=dict)
    sub_labels: dict[tuple[str, str], str] = field(default_factory=dict)
    summaries: dict[str, _Summary] = field(default_factory=dict)   # mp node id -> model summary
    nodes: dict[str, dict] = field(default_factory=dict)           # as emitted
    patch_seq: int = 0                                             # patches emitted so far
    node_patches: dict[str, list[int]] = field(default_factory=dict)  # node id -> patch numbers
    edges: dict[tuple, dict] = field(default_factory=dict)         # as emitted
    queues: dict[str, _TopicQueue] = field(default_factory=dict)
    # Salience gate (salience.py). Only claims with a placement are visible; held, filtered,
    # merged and pending claims stay in `claims` and in this ledger, never on the map.
    raw: dict[str, dict] = field(default_factory=dict)             # claim id -> event as received
    salience: dict[str, sal.Decision] = field(default_factory=dict)
    merged: dict[str, str] = field(default_factory=dict)           # repetition -> visible claim id
    gating: dict[str, str] = field(default_factory=dict)           # hidden, awaiting the model verdict
    retired: dict[str, dict] = field(default_factory=dict)         # removed claims' last decision

    def queue(self, topic_id: str) -> _TopicQueue:
        return self.queues.setdefault(topic_id, _TopicQueue())

    def sub_label(self, topic_id: str, sub_key: str) -> str:
        return self.sub_labels.get((topic_id, sub_key)) or {
            GENERAL: GENERAL_LABEL, OTHER: OTHER_LABEL}.get(sub_key, sub_key)


def _version(claims: list[Claim]) -> str:
    return fingerprint(sorted((c.id, c.live_key()) for c in claims))


def _tokens(label: str) -> set[str]:
    return {w for w in slug(label).split("-") if w and w not in _STOP}


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "?", "!", '"')) else text + "."


class LiveGraph:
    """Session-scoped neutral live graph. See the module docstring for the flow."""

    mode = "live"

    # Delivery: patches are diffs, so consumers must apply them in emission order.
    # - Push: pass `on_patch`; it receives every patch (immediate and background)
    #   synchronously, in emission order. Ignore `ingest`'s return value then.
    # - Pull: publish `take_patches()` first, then the list `ingest` returned.

    def __init__(self, summarizer: Summarizer | None = None, *, timeout: float = 30.0,
                 max_subtopics_per_topic: int = 12, max_queue_per_topic: int = 200,
                 concurrency: int = 3, log: Callable[[str], None] | None = None,
                 summary_concurrency: int = 2, refresh_debounce: float = 0.75,
                 on_patch: Callable[[dict], None] | None = None,
                 extractor: Extractor | None = None, max_topics: int = 20,
                 extract_concurrency: int = 2, extract_retries: int = 1, gate: bool = True,
                 embedder: LabelEmbedder | None | str = "auto"):
        self.summarizer: Summarizer = summarizer or FallbackSummarizer()
        self.gate = gate   # salience gate (salience.py); False only for comparisons and tests
        self.refining = self.summarizer.name != "fallback"
        self.timeout = timeout
        self.max_subtopics = max_subtopics_per_topic
        self.max_queue = max_queue_per_topic
        base_log = log or (lambda msg: print(f"[graph] {msg}", file=sys.stderr))
        self.log = lambda msg: base_log(redact(msg))
        # Subtopic-name embeddings (embeddings.py): "auto" = on with the Mistral summarizer only.
        self.embedder: LabelEmbedder | None = (default_embedder(self.summarizer, self.log)
                                               if embedder == "auto" else embedder)
        # Two pools: new content (extraction, placement) never waits behind summary refreshes.
        self._sem = asyncio.Semaphore(concurrency)
        self._sem_summary = asyncio.Semaphore(max(1, summary_concurrency))
        self.refresh_debounce = max(0.0, refresh_debounce)
        self._on_patch = on_patch
        self._outbox: asyncio.Queue[dict] = asyncio.Queue()
        self._tasks: set[asyncio.Task] = set()
        self._sessions: dict[str, _Session] = {}
        self._chunks = ChunkPipeline(self, extractor, max_topics, max_subtopics_per_topic,
                                     max_queue_per_topic, extract_concurrency, extract_retries)

    # ================================================================== public API

    def sessions(self) -> list[str]:
        return sorted(self._sessions)

    async def ingest(self, raw: dict | Claim) -> list[dict]:
        """Accept one event. Returns the patches to publish now.

        `claim` events drive the graph. `check` events are stored for compatibility and
        produce nothing in live mode. Raises `ValueError`/`ValidationError` on malformed input.
        """
        if isinstance(raw, dict) and raw.get("type") == "check":
            self._store_check(raw)
            return []
        if isinstance(raw, dict) and raw.get("type") == "claim.retract":
            # Proposed event (INTEGRATION.md §6): withdraw a claim, e.g. one a re-analysed
            # turn no longer produces. Patches arrive through on_patch / take_patches().
            if not raw.get("session") or not raw.get("id"):
                raise ValueError("claim.retract needs 'session' and 'id'")
            if raw["session"] in self._sessions and raw["id"] in self._sessions[raw["session"]].claims:
                self.apply_contributions(raw["session"], [raw["id"]], [])
            return []
        if isinstance(raw, dict) and raw.get("type") in ("turn", "chunk"):
            # Per-person speech chunk: patches arrive through on_patch / take_patches().
            await self._chunks.ingest(raw)
            return []
        claim = raw if isinstance(raw, Claim) else Claim.model_validate(raw)
        s = self._sessions.setdefault(claim.session, _Session(claim.session))

        dump = claim.model_dump()
        if s.raw.get(claim.id) == dump:
            return []                                   # exact duplicate
        s.raw[claim.id] = dump
        claim = claim.project_english()
        claim = self._scoped(claim)
        old = s.claims.get(claim.id)
        s.claims[claim.id] = claim                      # full replacement, no merge
        if old is not None and old.live_key() == claim.live_key():
            return []                                   # stance/check-type change only
        s.topic_labels[claim.topic_id] = claim.topic
        kicks = self._admit(s, claim, old)

        patches = self._emit(s, claim.t_audio)
        if self._on_patch:
            for p in patches:
                self._on_patch(copy.deepcopy(p))
        for topic_id in sorted(kicks):
            self._kick(s, topic_id)
        return patches

    def regate(self, session: str) -> None:
        """Re-run the salience gate over every active source record (e.g. after the rules
        changed, or on a projection built without the gate) and reconcile the projection
        through the normal diff: excluded branches are removed, supported ones keep their
        IDs. Model verdicts already given are kept. Patches go to on_patch / take_patches()."""
        s = self._sessions.get(session)
        if s is None:
            return
        kicks: set[str] = set()
        for c in sorted(s.claims.values(), key=lambda c: (c.t_audio, c.id)):
            if c.id not in s.claims:
                continue
            before = s.salience.get(c.id)
            dec = self._gate(s, c, content_changed=False)
            if before is not None and (before.state, before.duplicate_of) == (dec.state, dec.duplicate_of):
                continue
            if c.type == "contribution":
                kicks |= self._admit_contribution(s, c, dec)
            else:
                kicks |= self._admit(s, c, None)
        for p in self._emit(s, None):
            self._deliver(p)
        for topic_id in sorted(kicks):
            self._kick(s, topic_id)

    # ------------------------------------------------------------------ salience gate

    def _scoped(self, claim: Claim) -> Claim:
        """A substantive claim filed under a procedural category ("Parliamentary business")
        moves to the honest holding topic instead of creating a procedural branch."""
        if not self.gate or not (sal.procedural_slug(claim.topic_id) or sal.procedural_slug(claim.topic)):
            return claim
        if sal.stage_a(claim) is not None:
            return claim        # routine: filtered under its own label, never shown
        return claim.model_copy(update={"topic": UNSORTED_LABEL, "topic_id": UNSORTED,
                                        "original_topic": claim.topic, "original_topic_id": claim.topic_id})

    def _visible_same(self, s: _Session, claim: Claim) -> list[Claim]:
        spk = speaker_of(claim).key
        return [c for c in self._claims_where(s, topic_id=claim.topic_id, speaker_key=spk) if c.id != claim.id]

    def _gate(self, s: _Session, claim: Claim, content_changed: bool) -> sal.Decision:
        if not self.gate:
            return sal.Decision(sal.VISIBLE, 2, "policy-claim", "ungated")
        a = sal.stage_a(claim)
        if a is not None:
            return a
        prior = s.salience.get(claim.id)
        if not content_changed and prior is not None and prior.source in ("model", "promoted", "basis"):
            if prior.state != sal.MERGED:
                return prior
            target = s.claims.get(prior.duplicate_of or "")
            if (target is not None and prior.duplicate_of in s.placement
                    and speaker_of(target).key == speaker_of(claim).key):
                return prior
        dup = sal.find_duplicate(claim, self._visible_same(s, claim))
        if dup:
            return sal.Decision(sal.MERGED, 2, "repetition", "rules", dup,
                                detail="same MP, same topic, same point and figures")
        basis = getattr(claim, "basis", None)
        if claim.type == "contribution" and basis and not str(getattr(claim, "extracted_by", "fallback")).startswith("fallback"):
            # The extraction model already applied the membership criterion (mention and
            # routine units are dropped in validate()); its basis is the verdict.
            imp, reason = sal.heuristic(claim)
            if reason != "rhetoric":
                return sal.decide(2, sal.BASIS_REASON.get(basis, "policy-claim"), "basis")
            return sal.decide(imp, reason, "heuristic", detail=f"extracted as {basis!r}, but generic rhetoric")
        imp, reason = sal.heuristic(claim)
        return sal.decide(imp, reason, "heuristic")

    def _record(self, s: _Session, cid: str, dec: sal.Decision) -> None:
        prior = s.salience.get(cid)
        history = list(prior.history) if prior is not None else []
        step = f"{dec.state}:{dec.source}:{dec.reason}"
        if not history or history[-1] != step:
            history.append(step)
        dec = copy.copy(dec)
        dec.history = history[-10:]
        s.salience[cid] = dec
        s.retired.pop(cid, None)

    def _admit(self, s: _Session, claim: Claim, old: Claim | None) -> set[str]:
        """Claims path: decide visibility, then place, refresh or hide. Returns topics to kick."""
        cid = claim.id
        prev = s.placement.get(cid)
        src = old if old is not None else claim
        old_entry = (src.topic_id, prev.sub_key, speaker_of(src).key) if prev is not None else None
        content_changed = old is None or old.content_key() != claim.content_key()
        was_gating = cid in s.gating
        dec = self._gate(s, claim, content_changed)
        self._record(s, cid, dec)
        s.merged.pop(cid, None)
        s.gating.pop(cid, None)
        kicks = {claim.topic_id} | ({old_entry[0]} if old_entry else set())
        ask_model = (self.refining and dec.source == "heuristic" and dec.state in (sal.VISIBLE, sal.HELD)
                     and (content_changed or was_gating))
        if dec.state == sal.VISIBLE:
            if prev is None or content_changed:
                # New content: shown at once in the fallback group, refined in the background.
                if self.refining:
                    s.placement[cid] = _Placement(GENERAL, "interim")
                    self._enqueue_place(s, claim)
                else:
                    s.placement[cid] = _Placement(GENERAL, "fallback")
            elif prev.state == "interim":
                self._enqueue_place(s, claim)           # attribution changed while queued
            elif self.refining:
                # Attribution-only correction: keep the accepted subtopic, refresh the card.
                self._enqueue_refresh(s, claim.topic_id, prev.sub_key, speaker_of(claim).key)
        else:
            s.placement.pop(cid, None)
            if dec.state == sal.MERGED:
                s.merged[cid] = dec.duplicate_of
            elif ask_model:
                # Held by the deterministic rules: hidden, but the model's verdict (on the
                # placement call it would get anyway) can still admit it.
                s.gating[cid] = claim.live_key()
                self._enqueue_place(s, claim)
        new_entry = (claim.topic_id, s.placement[cid].sub_key, speaker_of(claim).key) if cid in s.placement else None
        if old_entry and old_entry != new_entry and self.refining:
            self._enqueue_refresh(s, *old_entry)
        if dec.state == sal.VISIBLE:
            kicks |= self._promote(s, claim)
        elif old_entry:
            kicks |= self._release(s, cid, old_entry[1])[1]
        if old is not None and (speaker_of(old).key, old.topic_id) != (speaker_of(claim).key, claim.topic_id):
            # Repetitions merged into this point belong to its previous speaker/topic.
            kicks |= self._release(s, cid, old_entry[1] if old_entry else GENERAL)[1]
        return kicks

    def _admit_contribution(self, s: _Session, c: Claim, dec: sal.Decision) -> set[str]:
        """Regate on the turns path: hide, or show in its previous / holding subtopic."""
        self._record(s, c.id, dec)
        s.merged.pop(c.id, None)
        prev = s.placement.pop(c.id, None)
        entries = set()
        if dec.state == sal.VISIBLE:
            sub = getattr(c, "reconciled_subtopic", None) or GENERAL
            s.placement[c.id] = prev or _Placement(sub, "accepted")
            s.topic_labels.setdefault(c.topic_id, c.topic)
            s.sub_labels.setdefault((c.topic_id, s.placement[c.id].sub_key),
                                    getattr(c, "reconciled_subtopic_label", None) or s.sub_label(c.topic_id, sub))
            entries.add((c.topic_id, s.placement[c.id].sub_key, speaker_of(c).key))
        elif dec.state == sal.MERGED:
            s.merged[c.id] = dec.duplicate_of
        if prev is not None:
            entries.add((c.topic_id, prev.sub_key, speaker_of(c).key))
            if dec.state != sal.VISIBLE:
                entries |= self._release(s, c.id, prev.sub_key)[0]
        for topic_id, sub_key, spk in entries:
            if self.refining and self._claims_where(s, topic_id=topic_id, sub_key=sub_key, speaker_key=spk):
                self._enqueue_refresh(s, topic_id, sub_key, spk)
        return {e[0] for e in entries}

    def _promote(self, s: _Session, claim: Claim, sub_key: str | None = None) -> set[str]:
        """A held point becomes visible when the same MP later makes a substantive point on
        the same subject (same topic, shared content words). The chair's are never promoted."""
        spk, kicks = speaker_of(claim).key, set()
        for cid, d in list(s.salience.items()):
            if d.state != sal.HELD or d.reason == "chair" or cid == claim.id or cid in s.gating:
                continue
            h = s.claims.get(cid)
            if (h is None or h.topic_id != claim.topic_id or speaker_of(h).key != spk
                    or h.t_audio > claim.t_audio or not sal.same_subject(h, claim)):
                continue
            self._record(s, cid, sal.Decision(sal.VISIBLE, 2, d.reason, "promoted",
                                              detail=f"same MP, same subject as {claim.id}"))
            if sub_key is not None:                       # turns path: the promoting subtopic
                s.placement[cid] = _Placement(sub_key, "accepted")
                if self.refining:
                    self._enqueue_refresh(s, h.topic_id, sub_key, spk)
            elif self.refining:
                s.placement[cid] = _Placement(GENERAL, "interim")
                self._enqueue_place(s, h)
            else:
                s.placement[cid] = _Placement(GENERAL, "fallback")
            kicks.add(h.topic_id)
        return kicks

    def _release(self, s: _Session, target: str, hint: str) -> tuple[set[tuple[str, str, str]], set[str]]:
        """Repetitions merged into a point that is no longer visible stand on their own again."""
        entries: set[tuple[str, str, str]] = set()
        kicks: set[str] = set()
        for m in sorted(m for m, t in s.merged.items() if t == target):
            del s.merged[m]
            c = s.claims.get(m)
            if c is None:
                continue
            if c.type == "contribution":
                dec = self._gate(s, c, content_changed=True)
                self._record(s, m, dec)
                if dec.state == sal.MERGED:
                    s.merged[m] = dec.duplicate_of
                elif dec.state == sal.VISIBLE:
                    s.placement[m] = _Placement(hint, "accepted")
                    entries.add((c.topic_id, hint, speaker_of(c).key))
            else:
                kicks |= self._admit(s, c, None)
            kicks.add(c.topic_id)
        return entries, kicks

    def _verdict(self, s: _Session, claim: Claim, result: PlaceResult) -> sal.Decision | None:
        """The model's salience verdict from the placement call, validated by the code."""
        if result.importance is None:
            return None
        d = s.salience.get(claim.id)
        if d is not None and d.source == "promoted":
            return None
        dup = result.duplicate_of
        if dup and not (dup != claim.id and dup in s.placement and dup in s.claims
                        and s.claims[dup].topic_id == claim.topic_id
                        and speaker_of(s.claims[dup]).key == speaker_of(claim).key):
            dup = None
        importance, reason, detail = result.importance, result.reason, ""
        if dup and (why := sal.meaning_differs(claim, s.claims[dup])):
            # The model proposed a repetition, but the points differ in meaning: keep both,
            # rated on their own (a rejected "repetition" label must not hide the point).
            dup, detail = None, f"model proposed a repetition of {result.duplicate_of}; kept apart: {why}"
            if (reason or "").strip().lower() == "repetition":
                imp, reason = sal.heuristic(claim)
                importance = max(importance, imp)
        elif not dup and (reason or "").strip().lower() == "repetition":
            # "Repetition" with no valid target is not a verdict on the content itself.
            imp, reason = sal.heuristic(claim)
            importance = max(importance, imp)
            detail = "model said repetition without a valid earlier point: rated on its own"
        if importance == 1 and not dup and sal.real_numbers(claim.numbers):
            importance, detail = 2, "model rated it minor; kept: it carries a figure"
        return sal.decide(importance, reason, "model", dup, detail)

    def salience_report(self, session: str) -> dict:
        s = self._sessions.get(session) or _Session(session)
        rows = []
        for cid, c in sorted(s.claims.items(), key=lambda kv: (kv[1].t_audio, kv[0])):
            d = s.salience.get(cid)
            if d is None:
                continue
            state = sal.PENDING if cid in s.gating else d.state
            rows.append({"claim_id": cid, "turn_id": c.turn_id, "speaker_id": speaker_of(c).speaker_id,
                         "topic_id": c.topic_id, "original_topic_id": getattr(c, "original_topic_id", None),
                         "argument": c.argument[:240], **d.as_dict(), "state": state,
                         "on_map": cid in s.placement or cid in s.merged})
        retired = [{"claim_id": cid, **r} for cid, r in sorted(s.retired.items())]
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["state"]] = counts.get(r["state"], 0) + 1
        sources: dict[str, int] = {}
        for r in rows:
            sources[r["source"]] = sources.get(r["source"], 0) + 1
        return {"counts": counts, "sources": sources, "ledger": rows, "retired": retired,
                "gate": "on" if self.gate else "off",
                "stage_b": ("model verdict on the placement call; deterministic decision until it arrives"
                            if self.refining else "deterministic heuristic (no model configured)")}

    def take_patches(self) -> list[dict]:
        """Background (refinement) patches produced since the last call, in order."""
        out = []
        while not self._outbox.empty():
            out.append(self._outbox.get_nowait())
        return out

    async def next_patch(self) -> dict:
        """Wait for the next background patch."""
        return await self._outbox.get()

    def pending_jobs(self) -> int:
        return self._chunks.pending() + sum(
            len(qd.place) + len(qd.refresh) + len(qd.busy) + (qd.task is not None)
            for s in self._sessions.values() for qd in s.queues.values())

    async def drain(self, timeout: float | None = None) -> bool:
        """Wait until all background work is finished. Returns False on timeout."""
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            tasks = [t for t in self._tasks if not t.done()]
            if not tasks:
                return True
            remaining = None if deadline is None else max(0.0, deadline - loop.time())
            done, _ = await asyncio.wait(tasks, timeout=remaining)
            if deadline is not None and loop.time() >= deadline and not done:
                return False

    async def close(self) -> None:
        """Cancel background work (pending claims keep their fallback placement)."""
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._chunks.on_close()
        for s in self._sessions.values():
            for qd in s.queues.values():
                for cid in list(qd.place):
                    p = s.placement.get(cid)
                    if p and p.state == "interim":
                        p.state = "fallback"
                qd.place.clear()
                qd.refresh.clear()
                qd.busy.clear()
                qd.task = None
            for cid in list(s.gating):      # the model never answered: keep the rules' decision
                s.gating.pop(cid)
                if cid in s.salience:
                    s.salience[cid].detail = "cancelled before the model verdict: deterministic decision kept"
            for p in self._emit(s, None):
                self._deliver(p)

    def snapshot(self, session: str) -> dict:
        s = self._sessions.get(session) or _Session(session)
        nodes = sorted(copy.deepcopy(list(s.nodes.values())), key=lambda n: n["id"])
        edges = sorted(copy.deepcopy(list(s.edges.values())),
                       key=lambda e: (e["source"], e["target"], e["kind"]))
        return {
            "type": "graph.snapshot", "session": session, "mode": "live",
            "nodes": nodes, "edges": edges,
            "active_claims": len(s.claims),
            "visible_claims": len(s.placement),
            "active_chunks": len(self._chunks.sessions[session].chunks) if session in self._chunks.sessions else 0,
            # Internal source records behind the bullets (not graph nodes), for traceability.
            "contributions": {c.id: {"chunk_id": c.turn_id, "chunk_version": getattr(c, "chunk_version", None),
                                     "point": c.argument, "evidence": c.quote, "t_audio": c.t_audio}
                              for c in sorted(s.claims.values(), key=lambda c: c.id)
                              if c.type == "contribution"},
            "pending_jobs": sum(len(qd.place) + len(qd.refresh) + len(qd.busy) for qd in s.queues.values()),
            "narration": {n["id"]: self.narration(session, n["id"]) for n in nodes},
            "pipeline": {**self._chunks.report(session), "salience": self.salience_report(session)},
            "memberships": self.memberships(session),
        }

    def memberships(self, session: str) -> dict[str, list[dict]]:
        """For every MP card (= one subtopic membership): the source records behind it,
        with their evidence, character spans, basis, assignment and referent."""
        out: dict[str, list[dict]] = {}
        for row in self.trace(session):
            out.setdefault(row["mp_node_id"], []).append(
                {k: row[k] for k in ("contribution_id", "chunk_id", "evidence", "evidence_spans",
                                     "basis", "assignment", "referent", "point")})
        return dict(sorted(out.items()))

    def trace(self, session: str) -> list[dict]:
        """One row per active source record: chunk/version -> evidence -> contribution ->
        topic/subtopic -> canonical speaker -> MP card -> bullets citing it -> patches."""
        s = self._sessions.get(session) or _Session(session)
        rows = []
        for cid, c in sorted(s.claims.items(), key=lambda kv: (kv[1].t_audio, kv[0])):
            p = s.placement.get(cid)
            if p is None and cid in s.merged:   # a repetition: it sits on the card it repeats
                p = s.placement.get(s.merged[cid])
            if p is None:
                continue
            spk = speaker_of(c)
            mid = mp_node_id(c.topic_id, p.sub_key, spk.key)
            card = s.nodes.get(mid, {})
            rows.append({
                "chunk_id": getattr(c, "chunk_id", c.turn_id), "chunk_version": getattr(c, "chunk_version", None),
                "evidence": c.quote, "evidence_spans": getattr(c, "evidence_spans", None),
                "contribution_id": cid, "point": c.argument,
                "topic_id": c.topic_id, "subtopic_id": p.sub_key, "speaker_id": spk.speaker_id,
                "mp_node_id": mid,
                "bullets": [i for i, b in enumerate(card.get("bullets", [])) if cid in b["source_claim_ids"]],
                "patches": s.node_patches.get(mid, []),
                "context_chunk_ids": getattr(c, "context_chunk_ids", []),
                "basis": getattr(c, "basis", None), "assignment": getattr(c, "assignment", None),
                "referent": getattr(c, "referent", None),
                "proposed_topic": getattr(c, "proposed_topic", None),
                "proposed_subtopic": getattr(c, "proposed_subtopic", None),
                "salience": s.salience[cid].as_dict() if cid in s.salience else None,
            })
        return rows

    def narration(self, session: str, node_id: str) -> dict:
        """Neutral narration text for a topic, subtopic or MP card (no audio is generated)."""
        s = self._sessions.get(session) or _Session(session)
        node = s.nodes.get(node_id)
        if node is None:
            raise KeyError(f"{node_id} is not in session {session}")
        if node["kind"] == "mp":
            text, mps = self._mp_text(s, node, with_subtopic=True), [node]
        elif node["kind"] == "subtopic":
            text, mps = self._subtopic_text(s, node)
        else:
            subs = sorted((n for n in s.nodes.values()
                           if n["kind"] == "subtopic" and n["parent"] == node_id),
                          key=lambda n: (self._first_t(s, n["id"]), n["id"]))
            parts, mps = [f"{node['label']}, so far in the debate."], []
            for sub in subs:
                t, m = self._subtopic_text(s, sub)
                parts.append(t)
                mps += m
            text = " ".join(parts)
        sources = [cid for mp in mps for cid in mp["source_claim_ids"]]
        version = fingerprint([text, [mp["content_version"] for mp in mps]])
        return {"scope": node["kind"], "session": session, "node_id": node_id, "text": text,
                "content_version": version, "source_claim_ids": sources,
                "audio": dict(NO_AUDIO)}

    def seed_emitted(self, session: str, nodes: list[dict], edges: list[dict]) -> int:
        """Recovery: declare what a consumer (e.g. the hub's `GET /state`) already holds,
        so the next diff also removes stale nodes. Only live node/edge kinds are kept, and
        only membership edges consistent with the child's `parent`. Returns nodes kept."""
        s = self._sessions.setdefault(session, _Session(session))
        kept = {n["id"]: copy.deepcopy(n) for n in nodes
                if isinstance(n, dict) and n.get("kind") in ("topic", "subtopic", "mp") and n.get("id")}
        s.nodes = kept
        s.edges = {(e["source"], e["target"], e["kind"]): copy.deepcopy(e) for e in edges
                   if isinstance(e, dict) and e.get("kind") in ("subtopic_of", "spoke_on")
                   and e.get("source") in kept and kept[e["source"]].get("parent") == e.get("target")}
        return len(kept)

    def apply_contributions(self, session: str, remove_ids: list[str],
                            adds: list[tuple[Claim, str, str, bool]]) -> None:
        """Chunk path: replace derived contributions atomically and refresh affected cards.

        `adds` holds (claim, subtopic key, subtopic label, point_from_model). Categories are
        already reconciled by the taxonomy; the claim is placed directly (no placement call).
        A contribution whose content is unchanged keeps its current subtopic.
        """
        s = self._sessions.setdefault(session, _Session(session))
        touched: set[tuple[str, str, str]] = set()
        released: list[tuple[str, str]] = []
        for cid in remove_ids:
            c, p = s.claims.pop(cid, None), s.placement.pop(cid, None)
            d = s.salience.pop(cid, None)
            s.merged.pop(cid, None)
            s.gating.pop(cid, None)
            s.raw.pop(cid, None)
            if d is not None:   # nothing is deleted from the record: the last decision is kept
                s.retired[cid] = {**d.as_dict(), "removed": "retracted or superseded by a newer version",
                                  "argument": c.argument[:240] if c else None}
            if c is not None and p is not None:
                touched.add((c.topic_id, p.sub_key, speaker_of(c).key))
                released.append((cid, p.sub_key))
        model_points: set[str] = set()
        for claim, sub_key, sub_label, from_model in adds:
            old, prev = s.claims.get(claim.id), s.placement.get(claim.id)
            if old is not None and prev is not None:
                touched.add((old.topic_id, prev.sub_key, speaker_of(old).key))
            content_changed = old is None or old.content_key() != claim.content_key()
            s.claims[claim.id] = claim
            if old is not None and (speaker_of(old).key, old.topic_id) != (speaker_of(claim).key, claim.topic_id):
                released.append((claim.id, prev.sub_key if prev is not None else GENERAL))
            dec = self._gate(s, claim, content_changed)
            self._record(s, claim.id, dec)
            s.merged.pop(claim.id, None)
            if dec.state != sal.VISIBLE:
                # Held, filtered or merged: no topic, subtopic, card or bullet of its own.
                s.placement.pop(claim.id, None)
                if dec.state == sal.MERGED:
                    s.merged[claim.id] = dec.duplicate_of
                    target = s.claims[dec.duplicate_of]
                    touched.add((target.topic_id, s.placement[dec.duplicate_of].sub_key, speaker_of(target).key))
                if prev is not None:
                    released.append((claim.id, prev.sub_key))
                continue
            s.topic_labels[claim.topic_id] = claim.topic
            s.sub_labels.setdefault((claim.topic_id, sub_key), sub_label)
            keep = old is not None and prev is not None and old.content_key() == claim.content_key()
            s.placement[claim.id] = _Placement(prev.sub_key if keep else sub_key, "accepted")
            touched.add((claim.topic_id, s.placement[claim.id].sub_key, speaker_of(claim).key))
            if from_model:
                model_points.add(claim.id)
            before = {cid for cid in s.placement}
            self._promote(s, claim, s.placement[claim.id].sub_key)
            for cid in set(s.placement) - before:
                c = s.claims[cid]
                touched.add((c.topic_id, s.placement[cid].sub_key, speaker_of(c).key))
        for cid, hint in released:
            touched |= self._release(s, cid, hint)[0]
        for topic_id, sub_key, spk in sorted(touched):
            mid = mp_node_id(topic_id, sub_key, spk)
            claims = self._claims_where(s, topic_id=topic_id, sub_key=sub_key, speaker_key=spk)
            if not claims:
                s.summaries.pop(mid, None)
            elif len(claims) == 1 and claims[0].id in model_points:
                s.summaries[mid] = _Summary(_version(claims), [Bullet(claims[0].argument, [claims[0].id])])
            elif len(claims) >= 2 and self.refining:
                self._enqueue_refresh(s, topic_id, sub_key, spk)
        t = max((c.t_audio for c, *_ in adds), default=None)
        for p in self._emit(s, t):
            self._deliver(p)
        for topic_id in sorted({k[0] for k in touched}):
            self._kick(s, topic_id)

    def _deliver(self, patch: dict) -> None:
        if self._on_patch:
            self._on_patch(patch)
        else:
            self._outbox.put_nowait(patch)

    # ================================================================== input helpers

    def _store_check(self, raw: dict) -> None:
        session, claim_id = raw.get("session"), raw.get("claim_id")
        if not session or not claim_id:
            raise ValueError("check event needs 'session' and 'claim_id'")
        s = self._sessions.setdefault(session, _Session(session))
        s.checks[claim_id] = copy.deepcopy(raw)   # kept for compatibility; unused live

    # ================================================================== background work

    def _enqueue_place(self, s: _Session, claim: Claim) -> None:
        qd = s.queue(claim.topic_id)
        qd.place[claim.id] = claim.live_key()
        qd.place.move_to_end(claim.id)
        while len(qd.place) > self.max_queue:
            cid, _ = qd.place.popitem(last=False)
            p = s.placement.get(cid)
            if p and p.state == "interim":
                p.state = "fallback"
            if s.gating.pop(cid, None) is not None and cid in s.salience:
                s.salience[cid].detail = "queue full: deterministic decision kept"
            self.log(f"queue full for topic {claim.topic_id!r}: {cid} stays in {GENERAL_LABEL}")

    def _enqueue_refresh(self, s: _Session, topic_id: str, sub_key: str, speaker_key: str) -> None:
        s.queue(topic_id).refresh[(sub_key, speaker_key)] = None

    def _kick(self, s: _Session, topic_id: str) -> None:
        qd = s.queues.get(topic_id)
        if qd is None or qd.task is not None or not (qd.place or any(k not in qd.busy for k in qd.refresh)):
            return
        qd.task = self._track(self._worker(s, topic_id))

    def _track(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _worker(self, s: _Session, topic_id: str) -> None:
        qd = s.queues[topic_id]
        try:
            # Placements change the topic's subtopics, so they run one at a time. Summary
            # refreshes of different cards are independent: they run in parallel (bounded by
            # the shared model-call semaphore), one per card at a time.
            while qd.place or any(k not in qd.busy for k in qd.refresh):
                if qd.place:
                    t_hint = None
                    cid, key = qd.place.popitem(last=False)
                    try:
                        t_hint = await self._run_place(s, cid, key)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # a bug in one job must not stop the worker
                        self.log(f"placement job failed in topic {topic_id!r}: {type(exc).__name__}: {exc}")
                    for p in self._emit(s, t_hint):
                        self._deliver(p)
                    continue
                for key in [k for k in qd.refresh if k not in qd.busy]:
                    del qd.refresh[key]
                    qd.busy.add(key)
                    self._track(self._refresh_task(s, topic_id, key))
        finally:
            qd.task = None

    async def _refresh_task(self, s: _Session, topic_id: str, key: tuple[str, str]) -> None:
        qd = s.queues[topic_id]
        t_hint = None
        try:
            if self.refresh_debounce:
                # Let a burst of claims for this card land first, then summarise once.
                await asyncio.sleep(self.refresh_debounce)
                qd.refresh.pop(key, None)
            t_hint = await self._run_refresh(s, topic_id, *key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log(f"refresh job failed in topic {topic_id!r}: {type(exc).__name__}: {exc}")
        finally:
            qd.busy.discard(key)
        for p in self._emit(s, t_hint):
            self._deliver(p)
        self._kick(s, topic_id)   # a refresh re-queued for this card while it ran

    async def _call(self, coro: Awaitable[T], what: str, pool: str = "content") -> T | None:
        return (await self._call_ex(coro, what, pool))[0]

    async def _call_ex(self, coro: Awaitable[T], what: str, pool: str = "content") -> tuple[T | None, str | None]:
        """(result, None) on success; (None, reason) on timeout, exception or invalid
        model output. An empty result list is a success, not an error. `pool` is "content"
        (extraction, placement) or "summary" (card refreshes)."""
        async with (self._sem_summary if pool == "summary" else self._sem):
            try:
                return await asyncio.wait_for(coro, self.timeout), None
            except asyncio.TimeoutError:
                reason = f"timeout after {self.timeout:g}s"
            except asyncio.CancelledError:
                raise
            except InvalidModelOutput as exc:
                reason = f"invalid model output: {exc}"
            except Exception as exc:
                reason = f"exception: {type(exc).__name__}: {exc}"
        self.log(f"{what}: model call failed ({reason})")
        return None, redact(reason)

    async def _run_place(self, s: _Session, cid: str, key: str) -> float | None:
        claim, p = s.claims.get(cid), s.placement.get(cid)
        gating = s.gating.get(cid) == key       # hidden, waiting for the model's verdict
        if claim is None or claim.live_key() != key:
            return None
        if not gating and (p is None or p.state != "interim"):
            return None
        speaker = speaker_of(claim)
        used = self._subtopics_in_use(s, claim.topic_id)
        by_sub: dict[str, list[Statement]] = {}
        for c in self._claims_where(s, topic_id=claim.topic_id, speaker_key=speaker.key):
            cp = s.placement[c.id]
            if cp.state == "accepted":
                by_sub.setdefault(cp.sub_key, []).append(Statement.of(c))
        req = PlaceRequest(
            topic=claim.topic,
            # The holding groups are not subtopics: offering them made the model file
            # everything under "General discussion" (first real-API run, 21 Nov).
            existing_subtopics=[{"id": k, "label": s.sub_label(claim.topic_id, k)}
                                for k in sorted(used) if k not in (GENERAL, OTHER)],
            speaker=speaker.label, party=speaker.party,
            statements_by_subtopic=by_sub, new_statement=Statement.of(claim))

        result: PlaceResult | None = await self._call(self.summarizer.place(req), f"place {cid}")
        if result is not None and self.embedder is not None and result.new_subtopic_label \
                and result.subtopic_id not in used:
            # Vectors for `_resolve_subtopic` (synchronous); the staleness checks below cover this await.
            await self.embedder.prefetch([result.new_subtopic_label]
                                         + [s.sub_label(claim.topic_id, k) for k in used])
        if s.claims.get(cid) is not claim or s.placement.get(cid) is not p:
            return None                                   # superseded while the model worked
        if (s.gating.get(cid) == key) != gating or (p is not None and p.state != "interim"):
            return None
        if result is None:
            # A failed call is not evidence that the speech was procedural: the
            # deterministic decision stays, labelled as such.
            d = s.salience.get(cid)
            if d is not None:
                d.detail = "model call failed: deterministic decision kept"
            if gating:
                s.gating.pop(cid, None)
            else:
                p.state = "fallback"
            return claim.t_audio

        verdict = self._verdict(s, claim, result)
        if verdict is not None:
            self._record(s, cid, verdict)
        if verdict is not None and verdict.state != sal.VISIBLE:
            s.gating.pop(cid, None)
            if verdict.state == sal.MERGED:
                s.merged[cid] = verdict.duplicate_of
            if p is not None:
                del s.placement[cid]
                left = self._claims_where(s, topic_id=claim.topic_id, sub_key=p.sub_key, speaker_key=speaker.key)
                if any(s.placement[c.id].state != "interim" for c in left):
                    self._enqueue_refresh(s, claim.topic_id, p.sub_key, speaker.key)
                self._release(s, cid, p.sub_key)
            return claim.t_audio
        if gating:
            s.gating.pop(cid, None)
            if verdict is None:
                return None                               # no verdict: stays held by the rules
            p = s.placement[cid] = _Placement(GENERAL, "interim")

        sub_key = self._resolve_subtopic(s, claim.topic_id, result, used)
        departure = p.sub_key
        p.sub_key, p.state = sub_key, "accepted"
        dest = self._claims_where(s, topic_id=claim.topic_id, sub_key=sub_key, speaker_key=speaker.key)
        expected = {st.claim_id for st in by_sub.get(sub_key, [])} | {cid}
        if {c.id for c in dest} == expected:
            bullets = self._validated(result.bullets, dest, f"place {cid}")
            if bullets:
                s.summaries[mp_node_id(claim.topic_id, sub_key, speaker.key)] = _Summary(_version(dest), bullets)
        else:
            self._enqueue_refresh(s, claim.topic_id, sub_key, speaker.key)
        if departure != sub_key:
            left = self._claims_where(s, topic_id=claim.topic_id, sub_key=departure, speaker_key=speaker.key)
            if any(s.placement[c.id].state != "interim" for c in left):
                self._enqueue_refresh(s, claim.topic_id, departure, speaker.key)
        self._promote(s, claim)
        return claim.t_audio

    async def _run_refresh(self, s: _Session, topic_id: str, sub_key: str, spk: str) -> float | None:
        claims = self._claims_where(s, topic_id=topic_id, sub_key=sub_key, speaker_key=spk)
        if not claims or any(s.placement[c.id].state == "interim" for c in claims):
            return None  # empty, or a pending placement will refresh this card itself
        version = _version(claims)
        speaker = speaker_of(claims[-1])
        req = SummaryRequest(s.topic_labels.get(topic_id, topic_id), s.sub_label(topic_id, sub_key),
                             speaker.label, speaker.party, self._bounded(claims, f"{sub_key}/{spk}"))
        bullets = await self._call(self.summarizer.summarize(req), f"refresh {sub_key}/{spk}", pool="summary")
        now = self._claims_where(s, topic_id=topic_id, sub_key=sub_key, speaker_key=spk)
        if bullets is not None and now and _version(now) == version:
            valid = self._validated(bullets, now, f"refresh {sub_key}/{spk}")
            if valid:
                s.summaries[mp_node_id(topic_id, sub_key, spk)] = _Summary(version, valid)
        return max(c.t_audio for c in claims)

    def _bounded(self, claims: list[Claim], what: str) -> list[Statement]:
        """Statements for one summary call within SUMMARY_INPUT_CHARS: the earliest two are
        always kept (early distinct points are not forgotten), then the most recent ones.
        Source records are never deleted; only the prompt is bounded."""
        sts = [Statement.of(c) for c in claims]
        size = lambda xs: sum(len(x.argument) + len(x.quote or "") for x in xs)
        if size(sts) <= SUMMARY_INPUT_CHARS:
            return sts
        head, tail = sts[:2], []
        for st in reversed(sts[2:]):
            if size(head + tail + [st]) > SUMMARY_INPUT_CHARS:
                break
            tail.insert(0, st)
        self.log(f"summary {what}: {len(sts) - len(head) - len(tail)} middle statement(s) left out of the prompt")
        return head + tail

    def _resolve_subtopic(self, s: _Session, topic_id: str, result: PlaceResult,
                          used: set[str]) -> str:
        if result.subtopic_id and result.subtopic_id in used:
            return result.subtopic_id
        # A label naming a side ("Opposition welfare proposals") keeps only its subject.
        label = subject_of(result.new_subtopic_label) or ""
        if (not label or len(label) > 60 or len(label.split()) > 8 or not looks_neutral(label)
                or sal.procedural_slug(label)):
            return GENERAL
        key = slug(label)
        if key in used:
            return key
        toks = _tokens(label)
        for k in sorted(used):  # a paraphrase of an existing subtopic reuses it
            other = _tokens(s.sub_label(topic_id, k))
            if toks and other and len(toks & other) / len(toks | other) >= 0.6:
                return k
        match = best_match(self.embedder, label,
                           {k: s.sub_label(topic_id, k) for k in used if k not in (GENERAL, OTHER)})
        if match is not None:
            self.log(f"subtopic {label!r} reuses {s.sub_label(topic_id, match[0])!r} "
                     f"(embedding similarity {match[1]:.2f})")
            return match[0]
        if key not in (GENERAL, OTHER) and \
                len([k for k in used if k not in (GENERAL, OTHER)]) >= self.max_subtopics:
            return OTHER
        s.sub_labels.setdefault((topic_id, key), label)
        return key

    def _validated(self, bullets: list[Bullet], claims: list[Claim], what: str) -> list[Bullet] | None:
        """Accept a generated summary only if every bullet is usable; otherwise keep the fallback."""
        allowed = {c.id for c in claims}
        cap = min(MAX_BULLETS, 2 * len(claims))
        out: list[Bullet] = []
        seen: set[str] = set()
        for b in bullets:
            text = " ".join((b.text or "").split())
            ids = [i for i in dict.fromkeys(b.source_claim_ids or []) if i in allowed]
            if not text or len(text) > MAX_BULLET_CHARS or not ids or text.lower() in seen:
                continue
            if not looks_neutral(text):
                self.log(f"{what}: generated bullet flagged by the neutrality heuristic; "
                         f"keeping source-based fallback: {text!r}")
                return None
            cited = " ".join(f"{c.argument} {c.quote or ''}" for c in claims if c.id in ids)
            problems = fidelity.issues(text, cited)
            if problems:
                self.log(f"{what}: generated bullet changes its sources' figures ({'; '.join(problems)}); "
                         f"keeping source-based fallback: {text!r}")
                return None
            seen.add(text.lower())
            out.append(Bullet(text, ids))
            if len(out) == cap:
                break
        if not out:
            return None
        uncovered = allowed - {i for b in out for i in b.source_claim_ids}
        if uncovered:
            self.log(f"{what}: summary does not cite {sorted(uncovered)}")
        return out

    # ================================================================== projection

    def _claims_where(self, s: _Session, *, topic_id: str, sub_key: str | None = None,
                      speaker_key: str | None = None) -> list[Claim]:
        out = []
        for cid, p in s.placement.items():
            c = s.claims[cid]
            if c.topic_id != topic_id or (sub_key is not None and p.sub_key != sub_key):
                continue
            if speaker_key is not None and speaker_of(c).key != speaker_key:
                continue
            out.append(c)
        return sorted(out, key=lambda c: (c.t_audio, c.id))

    def _subtopics_in_use(self, s: _Session, topic_id: str) -> set[str]:
        return {p.sub_key for cid, p in s.placement.items()
                if s.claims[cid].topic_id == topic_id and p.state != "interim"}

    def _desired(self, s: _Session) -> tuple[dict[str, dict], dict[tuple, dict]]:
        groups: dict[tuple[str, str, str], list[Claim]] = {}
        for cid, p in s.placement.items():
            c = s.claims[cid]
            groups.setdefault((c.topic_id, p.sub_key, speaker_of(c).key), []).append(c)

        repeats: dict[str, list[str]] = {}      # visible claim -> same-MP repetitions merged into it
        for m, target in s.merged.items():
            # Defensive: a repetition is only ever shown on its own speaker's card, same topic.
            if (target in s.placement and m in s.claims and target in s.claims
                    and speaker_of(s.claims[m]).key == speaker_of(s.claims[target]).key
                    and s.claims[m].topic_id == s.claims[target].topic_id):
                repeats.setdefault(target, []).append(m)

        nodes: dict[str, dict] = {}
        edges: dict[tuple, dict] = {}
        for (topic_id, sub_key, spk), claims in groups.items():
            claims.sort(key=lambda c: (c.t_audio, c.id))
            speaker: Speaker = speaker_of(claims[-1])
            tid, sid = topic_node_id(topic_id), subtopic_node_id(topic_id, sub_key)
            mid = mp_node_id(topic_id, sub_key, spk)
            sub_label = s.sub_label(topic_id, sub_key)
            nodes[tid] = {"id": tid, "kind": "topic", "label": s.topic_labels.get(topic_id, topic_id),
                          "topic_id": topic_id, "depth": 0,
                          "grouping": TOPIC_GROUPING.get(topic_id, "specific")}
            nodes[sid] = {"id": sid, "kind": "subtopic", "label": sub_label, "topic_id": topic_id,
                          "subtopic_id": sub_key, "parent": tid, "depth": 1,
                          "grouping": {GENERAL: "general", OTHER: "other"}.get(sub_key, "specific")}

            version = _version(claims)
            model = s.summaries.get(mid)
            if model is not None and model.version == version:
                bullets, source = model.bullets, "model"
            else:
                bullets, source = fallback_bullets([Statement.of(c) for c in claims]), "fallback"
            qd = s.queues.get(topic_id)
            pending = (any(s.placement[c.id].state == "interim" for c in claims) or
                       (qd is not None and ((sub_key, spk) in qd.refresh or (sub_key, spk) in qd.busy)))
            status = "pending" if pending else ("partial" if len(bullets) < 3 else "ready")
            extra = sorted((m for c in claims for m in repeats.get(c.id, [])),
                           key=lambda m: (s.claims[m].t_audio, m))
            if extra:
                # A repetition is another source for the bullet it repeats, never a new bullet.
                bullets = [Bullet(b.text, b.source_claim_ids + [m for m in extra
                                                                if s.merged[m] in b.source_claim_ids])
                           for b in bullets]
            bullet_dicts = [b.as_dict() for b in bullets]
            sources = claims + [s.claims[m] for m in extra]
            nodes[mid] = {
                "id": mid, "kind": "mp", "label": speaker.label,
                "speaker_id": speaker.speaker_id, "member_id": speaker.member_id,
                "party": speaker.party, "photo": speaker.photo,
                "topic_id": topic_id, "subtopic_id": sub_key, "parent": sid, "depth": 2,
                "bullets": bullet_dicts, "summary_source": source, "summary_status": status,
                # statement_count = distinct active source records (contributions or claims) in
                # this card; source_chunk_count = distinct interventions (turns) behind them.
                "statement_count": len(sources),
                "source_chunk_count": len({c.turn_id or c.id for c in sources}),
                "source_claim_ids": [c.id for c in sources],
                "turn_ids": list(dict.fromkeys(c.turn_id for c in sources if c.turn_id)),
                "t_audio_first": claims[0].t_audio, "t_audio_last": claims[-1].t_audio,
                "content_version": fingerprint([version, speaker.label, speaker.party,
                                                sub_label, bullet_dicts]),
                "audio": dict(NO_AUDIO),
            }
            edges[(sid, tid, "subtopic_of")] = {"source": sid, "target": tid, "kind": "subtopic_of"}
            edges[(mid, sid, "spoke_on")] = {"source": mid, "target": sid, "kind": "spoke_on"}
        return nodes, edges

    def _emit(self, s: _Session, t_hint: float | None) -> list[dict]:
        nodes, edges = self._desired(s)
        order = {"topic": 0, "subtopic": 1, "mp": 2}  # parents before children
        add = [n for nid, n in nodes.items() if nid not in s.nodes]
        update = [n for nid, n in nodes.items() if nid in s.nodes and s.nodes[nid] != n]
        remove = sorted(nid for nid in s.nodes if nid not in nodes)
        add_edges = [e for k, e in edges.items() if k not in s.edges]
        # Edges are derived from node IDs, so a dropped edge always loses an endpoint.
        assert all(k[0] in remove or k[1] in remove for k in s.edges if k not in edges)
        times = [n["t_audio_last"] for n in add + update if n["kind"] == "mp"]
        times += [s.nodes[nid]["t_audio_last"] for nid in remove
                  if isinstance(s.nodes[nid].get("t_audio_last"), (int, float))]
        s.nodes, s.edges = copy.deepcopy(nodes), copy.deepcopy(edges)
        if not (add or update or remove or add_edges):
            return []
        if t_hint is not None:
            times.append(t_hint)
        s.patch_seq += 1
        for n in add + update:
            s.node_patches.setdefault(n["id"], []).append(s.patch_seq)
        for nid in remove:
            s.node_patches.setdefault(nid, []).append(s.patch_seq)
        return [{
            "type": "graph.patch", "session": s.id, "mode": "live",
            "t_audio": max(times) if times else 0.0,
            "add_nodes": copy.deepcopy(sorted(add, key=lambda n: (order[n["kind"]], n["id"]))),
            "add_edges": copy.deepcopy(sorted(add_edges, key=lambda e: (e["source"], e["target"]))),
            "update_nodes": copy.deepcopy(sorted(update, key=lambda n: (order[n["kind"]], n["id"]))),
            "remove_nodes": remove,
        }]

    # ================================================================== narration text

    def _first_t(self, s: _Session, sub_node_id: str) -> float:
        return min((n["t_audio_first"] for n in s.nodes.values()
                    if n["kind"] == "mp" and n["parent"] == sub_node_id), default=0.0)

    def _mp_text(self, s: _Session, node: dict, with_subtopic: bool) -> str:
        who = node["label"] + (f", {node['party']}" if node["party"] else "")
        where = f", on {s.nodes[node['parent']]['label']}" if with_subtopic else ""
        body = " ".join(_sentence(b["text"]) for b in node["bullets"])
        return f"{who}{where}: {body}"

    def _subtopic_text(self, s: _Session, sub: dict) -> tuple[str, list[dict]]:
        mps = sorted((n for n in s.nodes.values() if n["kind"] == "mp" and n["parent"] == sub["id"]),
                     key=lambda n: (n["t_audio_first"], n["id"]))
        parts = [f"On {sub['label']}:"] + [self._mp_text(s, mp, with_subtopic=False) for mp in mps]
        return " ".join(parts), mps
