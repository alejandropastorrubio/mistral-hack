"""API keys: hashed at rest, scoped, rate-limited per key.

A key looks like `marx_<kid>_<secret>`. Only `sha256(key)` is stored, next to its public id `kid`;
a request's key is found by `kid` and compared with `hmac.compare_digest`. Keys are never logged:
anything that prints a key prints its `kid`.

    uv run --no-sync python -m despatch.api keys create --name newsroom --scopes read,webhooks
    uv run --no-sync python -m despatch.api keys list
    uv run --no-sync python -m despatch.api keys revoke <kid>
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from despatch.live.sessions import ROOT

SCOPES = ("read", "webhooks")
DEFAULT_RATE = 120              # requests per minute
DB_PATH = Path(os.getenv("DESPATCH_API_DB") or ROOT / "_local/api/api.sqlite3")
_DUMMY = hashlib.sha256(b"marx-no-such-key").hexdigest()


@dataclass(frozen=True)
class Principal:
    kid: str
    name: str
    scopes: frozenset[str]
    rate_per_min: int

    def can(self, scope: str) -> bool:
        return scope in self.scopes


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def open_db(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path or DB_PATH)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    if str(path) != ":memory:":
        db.execute("PRAGMA journal_mode=WAL")
    return db


class KeyStore:
    def __init__(self, db: sqlite3.Connection | None = None):
        self.db = db or open_db()
        self._lock = threading.Lock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS api_keys (
            kid TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT NOT NULL, scopes TEXT NOT NULL,
            rate_per_min INTEGER NOT NULL, created_at REAL NOT NULL, revoked_at REAL, last_used_at REAL)""")

    def create(self, name: str, scopes=("read",), rate_per_min: int = DEFAULT_RATE) -> tuple[str, Principal]:
        """A new key: returns the full key (shown once, never stored) and its principal."""
        scopes = frozenset(s.strip() for s in scopes if s.strip())
        unknown = scopes - set(SCOPES)
        if unknown or not scopes:
            raise ValueError(f"scopes must be some of {', '.join(SCOPES)}")
        kid = secrets.token_hex(4)
        key = f"marx_{kid}_{secrets.token_urlsafe(32)}"
        with self._lock:
            self.db.execute("INSERT INTO api_keys(kid, name, hash, scopes, rate_per_min, created_at) VALUES (?,?,?,?,?,?)",
                            (kid, name, _hash(key), ",".join(sorted(scopes)), int(rate_per_min), time.time()))
        return key, Principal(kid, name, scopes, int(rate_per_min))

    def verify(self, key: str | None) -> Principal | None:
        """The principal for a presented key, or None. Constant-time on the secret part."""
        if not key or not key.startswith("marx_") or key.count("_") < 2:
            hmac.compare_digest(_DUMMY, _hash(key or ""))
            return None
        kid = key.split("_", 2)[1]
        with self._lock:
            row = self.db.execute("SELECT * FROM api_keys WHERE kid = ?", (kid,)).fetchone()
        ok = hmac.compare_digest(row["hash"] if row else _DUMMY, _hash(key))
        if not row or not ok or row["revoked_at"]:
            return None
        with self._lock:
            self.db.execute("UPDATE api_keys SET last_used_at = ? WHERE kid = ?", (time.time(), kid))
        return Principal(row["kid"], row["name"], frozenset(row["scopes"].split(",")), row["rate_per_min"])

    def list(self) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT kid, name, scopes, rate_per_min, created_at, revoked_at, last_used_at "
                                   "FROM api_keys ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def revoke(self, kid: str) -> bool:
        with self._lock:
            cur = self.db.execute("UPDATE api_keys SET revoked_at = ? WHERE kid = ? AND revoked_at IS NULL",
                                  (time.time(), kid))
        return cur.rowcount > 0


class RateLimiter:
    """Token bucket per key: `rate` requests a minute, bursts up to `rate`."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def take(self, who: str, rate: int) -> tuple[bool, int, float]:
        """(allowed, remaining, seconds until the next token)."""
        now = self.clock()
        per_s = rate / 60.0
        with self._lock:
            tokens, at = self._buckets.get(who, (float(rate), now))
            tokens = min(float(rate), tokens + (now - at) * per_s)
            if tokens >= 1:
                self._buckets[who] = (tokens - 1, now)
                return True, int(tokens - 1), 0.0
            self._buckets[who] = (tokens, now)
            return False, 0, (1 - tokens) / per_s if per_s else 60.0
