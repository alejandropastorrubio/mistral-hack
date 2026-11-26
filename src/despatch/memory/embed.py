"""mistral-embed vectors for semantic search, cached on disk by the text's hash.

A text is embedded once, ever: the cache is keyed by sha256(model + text), so re-indexing a sitting,
restarting the server or indexing the same sitting from another log costs nothing. Vectors are
float32 blobs in SQLite (`_local/memory/embeddings.sqlite3`). mistral-embed costs $0.10 per million
tokens: a two-hour sitting (~1,000 documents, ~150k tokens) is about 1.5 cents, once.
"""

from __future__ import annotations

import array
import hashlib
import logging
import math
import os
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

log = logging.getLogger("despatch.memory")
MODEL = "mistral-embed"
PRICE_PER_MTOK = 0.10          # USD, mistral-embed
MAX_CHARS = 6000               # ~1,500 tokens: long speeches are embedded by their opening


def _hash(text: str, model: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()


def pack(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def unpack(blob: bytes) -> list[float]:
    a = array.array("f")
    a.frombytes(blob)
    return a.tolist()


def normalise(vec: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))       # both normalised


EmbedFn = Callable[[list[str]], Awaitable[tuple[list[list[float]], int]]]


async def mistral_embed(texts: list[str]) -> tuple[list[list[float]], int]:
    """Vectors and tokens used, from the Mistral API (64 texts per call)."""
    from mistralai.client import Mistral

    client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=60_000)
    out: list[list[float]] = []
    tokens = 0
    for i in range(0, len(texts), 64):
        res = await client.embeddings.create_async(model=MODEL, inputs=texts[i:i + 64])
        out.extend(d.embedding for d in res.data)
        tokens += getattr(res.usage, "total_tokens", 0) or 0
    return out, tokens


class Embedder:
    """Text -> unit vector, from the disk cache or the API."""

    def __init__(self, path: Path | None, embed: EmbedFn | None = None, model: str = MODEL):
        self.model = model
        self.embed = embed or mistral_embed
        self.lock = threading.Lock()
        self.mem: dict[str, list[float]] = {}
        self.tokens = 0                 # spent by this process (for the cost report)
        self.db: sqlite3.Connection | None = None
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS vectors (h TEXT PRIMARY KEY, model TEXT, v BLOB)")

    @property
    def available(self) -> bool:
        return self.embed is not mistral_embed or bool(os.getenv("MISTRAL_API_KEY"))

    def cached(self, texts: list[str]) -> dict[str, list[float]]:
        """hash -> vector for the texts already embedded (no API call)."""
        hashes = {_hash(t[:MAX_CHARS], self.model) for t in texts}
        out = {h: self.mem[h] for h in hashes if h in self.mem}
        missing = [h for h in hashes if h not in out]
        if self.db and missing:
            with self.lock:
                for i in range(0, len(missing), 500):
                    chunk = missing[i:i + 500]
                    rows = self.db.execute(f"SELECT h, v FROM vectors WHERE h IN ({','.join('?' * len(chunk))})", chunk)
                    for h, blob in rows:
                        out[h] = self.mem[h] = unpack(blob)
        return out

    def key(self, text: str) -> str:
        return _hash(text[:MAX_CHARS], self.model)

    async def vectors(self, texts: list[str]) -> list[list[float] | None]:
        """A unit vector per text (None if the API failed for it)."""
        have = self.cached(texts)
        todo = list(dict.fromkeys(t[:MAX_CHARS] for t in texts if self.key(t) not in have))
        if todo:
            try:
                vecs, tokens = await self.embed(todo)
            except Exception as exc:     # semantic search is optional: full-text still answers
                log.warning("embeddings unavailable (%s: %s)", type(exc).__name__, exc)
                vecs, tokens = [], 0
            self.tokens += tokens
            rows = []
            for text, vec in zip(todo, vecs):
                h, unit = self.key(text), normalise(list(vec))
                have[h] = self.mem[h] = unit
                rows.append((h, self.model, pack(unit)))
            if self.db and rows:
                with self.lock:
                    self.db.executemany("INSERT OR REPLACE INTO vectors(h, model, v) VALUES (?,?,?)", rows)
        return [have.get(self.key(t)) for t in texts]

    def cost_usd(self) -> float:
        return self.tokens * PRICE_PER_MTOK / 1e6
