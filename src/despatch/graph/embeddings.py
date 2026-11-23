"""Label embeddings: a second way for two subtopic names to count as the same subject.

The word rule (`taxonomy._similar`) misses paraphrases such as "Political response to online
abuse" / "Government action on online abuse" or "Farm funding" / "Farm support". Measured on
the PMQs fixture (18 Nov 2026): word rule 7/22 correct merges; word rule OR mistral-embed
cosine >= 0.86 caught 11/22 with 0 wrong merges out of 1,482 pairs that should stay apart.
The first wrong merge appeared at 0.84, so the threshold keeps a small margin.

Rules
- Only for subtopic names under the same parent topic. Topic names are 1-3 words and embed
  too closely to separate ("Science" ~ "Sports" 0.78), so topics keep the word rule only.
- The word rule always runs first; embeddings can only ADD a merge it missed.
- Decisions are synchronous (the taxonomy commits without awaiting), so vectors are fetched
  beforehand with `prefetch` and looked up from the cache. A label with no cached vector
  (API down, timeout, no key) simply gets no embedding match: the word rule alone decides.
- An embedding failure never blocks or drops content.
"""
from __future__ import annotations

import asyncio
import math
import os
from typing import Callable, Protocol

MODEL = "mistral-embed"
THRESHOLD = 0.86
TIMEOUT = 5.0


def key(label: str) -> str:
    """Cache key AND the exact text embedded: sentence case, as `Taxonomy._clean` stores names.
    Case changes the vectors a lot: lowercasing everything dropped "Farm funding" ~ "Farm
    support" from 0.87 to 0.76, below the threshold measured on sentence-case names."""
    text = " ".join(label.split()).strip(" .:;-")
    return text[:1].upper() + text[1:]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class LabelEmbedder(Protocol):
    name: str

    async def prefetch(self, labels: list[str]) -> None: ...

    def similarity(self, a: str, b: str) -> float | None: ...


class CachedEmbedder:
    """Cache + similarity; subclasses provide `_embed(texts) -> vectors`."""

    name = "cached"

    def __init__(self, log: Callable[[str], None] | None = None, timeout: float = TIMEOUT):
        self._vec: dict[str, list[float]] = {}
        self.log = log or (lambda _m: None)
        self.timeout = timeout
        self.calls = self.failures = 0

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    async def prefetch(self, labels: list[str]) -> None:
        todo = list(dict.fromkeys(k for k in (key(l) for l in labels if l) if k and k not in self._vec))
        if not todo:
            return
        self.calls += 1
        try:
            vectors = await asyncio.wait_for(self._embed(todo), self.timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:   # the word rule still decides; nothing is dropped
            self.failures += 1
            self.log(f"embeddings unavailable ({type(exc).__name__}: {exc}); word rule only")
            return
        for k, v in zip(todo, vectors):
            self._vec[k] = list(v)

    def similarity(self, a: str, b: str) -> float | None:
        va, vb = self._vec.get(key(a)), self._vec.get(key(b))
        return cosine(va, vb) if va is not None and vb is not None else None


class MistralEmbedder(CachedEmbedder):
    name = "mistral-embed"

    def __init__(self, log: Callable[[str], None] | None = None, timeout: float = TIMEOUT):
        super().__init__(log, timeout)
        self._client = None

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if self._client is None:
            from mistralai.client import Mistral

            api_key = os.environ.get("MISTRAL_API_KEY")
            if not api_key:
                raise RuntimeError("MISTRAL_API_KEY is not set")
            self._client = Mistral(api_key=api_key, timeout_ms=int(self.timeout * 1000))
        out: list[list[float]] = []
        for i in range(0, len(texts), 64):
            res = await self._client.embeddings.create_async(model=MODEL, inputs=texts[i:i + 64])
            out += [d.embedding for d in res.data]
        return out


def best_match(embedder: LabelEmbedder | None, label: str, candidates: dict[str, str],
               threshold: float = THRESHOLD) -> tuple[str, float] | None:
    """The candidate key whose label is closest to `label`, if at or above the threshold.
    `candidates` maps key -> label; labels without a cached vector are skipped."""
    if embedder is None:
        return None
    best: tuple[str, float] | None = None
    for k, other in sorted(candidates.items()):
        sim = embedder.similarity(label, other)
        if sim is not None and sim >= threshold and (best is None or sim > best[1]):
            best = (k, sim)
    return best


def default_embedder(summarizer, log: Callable[[str], None]) -> LabelEmbedder | None:
    """On with the Mistral summarizer (model mode) unless DESPATCH_GRAPH_EMBED=0; off otherwise,
    so offline runs and tests never call an API."""
    from .summarizers import MistralSummarizer

    if os.getenv("DESPATCH_GRAPH_EMBED", "1") == "0" or not isinstance(summarizer, MistralSummarizer):
        return None
    return MistralEmbedder(log=log)
