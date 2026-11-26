"""The memory service: keeps the index in step with the event log and answers searches.

`refresh()` re-indexes only the sittings whose events changed since last time (a signature per
sitting), at most every few seconds, so calling it before every search is cheap. Semantic search
is optional: documents are embedded in the background (mistral-embed, cached on disk) and a search
with `semantic=True` fuses the full-text and the vector rankings (reciprocal rank fusion).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time

from .embed import Embedder
from .index import Filters, Hit, SqliteIndex, split_snippet, _short
from .records import Doc, chapters_of, sitting_docs, speaker_profiles
from .sources import Source, sitting_meta

log = logging.getLogger("despatch.memory")

try:                                   # vectors are scored with numpy when it is there
    import numpy as np
except ImportError:                    # pragma: no cover
    np = None


def embed_text(d: Doc) -> str:
    return f"{d.speaker}: {d.text}"


class Memory:
    def __init__(self, sources: list[Source], index: SqliteIndex, embedder: Embedder | None = None,
                 min_interval: float = 3.0, embed_in_background: bool | None = None):
        self.sources = sources
        self.index = index
        self.embedder = embedder
        self.min_interval = min_interval
        self.last = 0.0
        self.embedding: asyncio.Task | None = None
        self.embed_in_background = (os.getenv("DESPATCH_MEMORY_EMBED", "1") == "1") if embed_in_background is None else embed_in_background

    # -- keeping up with the log ------------------------------------------------------------------
    def _owner(self, session: str) -> Source | None:
        for src in self.sources:
            if session in src.sessions():
                return src
        return None

    def refresh(self, force: bool = False) -> dict:
        """Index the sittings that changed. Returns how many were (re)indexed."""
        now = time.monotonic()
        if not force and now - self.last < self.min_interval:
            return {"indexed": 0}
        self.last = now
        known = self.index.signatures()
        seen, changed = set(), 0
        for src in self.sources:
            for session in src.sessions():
                if session in seen:
                    continue
                seen.add(session)
                sig = src.signature(session)
                if known.get(session) == sig and not force:
                    continue
                events = src.events(session)
                meta = sitting_meta(session)
                docs = sitting_docs(session, events, meta)
                if not docs and session not in known:
                    continue
                self.index.replace_session(session, docs, meta, sig)
                changed += 1
        if changed:
            log.info("memory: %d sitting(s) indexed", changed)
            self._embed_later()
        return {"indexed": changed}

    def _embed_later(self) -> None:
        if not (self.embedder and self.embed_in_background and self.embedder.available):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self.embedding and not self.embedding.done():
            return
        self.embedding = loop.create_task(self.embed_pending())

    async def embed_pending(self, limit: int = 20000) -> int:
        """Embed every indexed document that has no vector yet. Returns how many were sent."""
        if not self.embedder:
            return 0
        docs = self.index.docs(Filters(), limit=limit)
        texts = [embed_text(d) for d in docs]
        have = self.embedder.cached(texts)
        todo = [t for t in texts if self.embedder.key(t) not in have]
        for i in range(0, len(todo), 256):
            await self.embedder.vectors(todo[i:i + 256])
        return len(todo)

    # -- what other parts read ------------------------------------------------------------------
    def events(self, session: str) -> list[dict]:
        src = self._owner(session)
        return src.events(session) if src else []

    def chapters(self, session: str) -> list[dict]:
        return chapters_of(self.events(session))

    def speakers(self, session: str) -> dict[str, dict]:
        return speaker_profiles(self.events(session))

    # -- search -------------------------------------------------------------------------------
    async def semantic(self, query: str, filters: Filters, limit: int = 50) -> list[tuple[Doc, float]]:
        """Nearest documents to the query among those already embedded (never embeds the corpus inline)."""
        if not (self.embedder and self.embedder.available and query.strip()):
            return []
        qv = (await self.embedder.vectors([query]))[0]
        if qv is None:
            return []
        cands = self.index.docs(filters, limit=50000)
        have = self.embedder.cached([embed_text(d) for d in cands])
        pairs = [(d, have.get(self.embedder.key(embed_text(d)))) for d in cands]
        pairs = [(d, v) for d, v in pairs if v is not None]
        if not pairs:
            return []
        if np is not None:
            m = np.asarray([v for _, v in pairs], dtype=np.float32)
            scores = m @ np.asarray(qv, dtype=np.float32)
            order = np.argsort(-scores)[:limit]
            return [(pairs[i][0], float(scores[i])) for i in order]
        scored = sorted(((d, sum(a * b for a, b in zip(v, qv))) for d, v in pairs), key=lambda x: -x[1])
        return scored[:limit]

    async def search(self, query: str, filters: Filters, limit: int = 20, offset: int = 0,
                     semantic: bool = False, min_similarity: float = 0.72) -> dict:
        self.refresh()
        hits, total = self.index.search(query, filters, limit=max(limit + offset, 50) if semantic else limit, offset=0 if semantic else offset)
        mode = "fulltext"
        if semantic and query.strip():
            near = [(d, s) for d, s in await self.semantic(query, filters, limit=50) if s >= min_similarity]
            if near:
                mode = "hybrid"
                fused = fuse(hits, near, query)
                total = max(total, len(fused))
                hits = fused[offset:offset + limit]
        return {"query": query, "mode": mode, "total": total, "results": [h.as_dict() for h in hits]}


def fuse(text_hits: list[Hit], near: list[tuple[Doc, float]], query: str, k: int = 60) -> list[Hit]:
    """Reciprocal rank fusion of the full-text and the vector rankings."""
    score: dict[str, float] = {}
    by_id: dict[str, Hit] = {}
    for rank, h in enumerate(text_hits):
        score[h.doc.doc_id] = score.get(h.doc.doc_id, 0) + 1 / (k + rank + 1)
        by_id[h.doc.doc_id] = h
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 3]
    for rank, (d, sim) in enumerate(near):
        score[d.doc_id] = score.get(d.doc_id, 0) + 1 / (k + rank + 1)
        if d.doc_id not in by_id:
            by_id[d.doc_id] = Hit(d, sim, split_snippet(_mark(_short(d.text, 260), words)))
    ordered = sorted(score, key=lambda i: -score[i])
    out = []
    for i in ordered:
        h = by_id[i]
        out.append(Hit(h.doc, score[i], h.snippet))
    return out


def _mark(text: str, words: list[str]) -> str:
    if not words:
        return text
    return re.sub(r"\b(" + "|".join(map(re.escape, words)) + r")\w*", lambda m: f"\x02{m.group(0)}\x03", text, flags=re.I)
