"""Signed webhook payloads: HMAC-SHA256 over `<timestamp>.<body>`.

Shared by every outgoing webhook (raw events from the public API, alerts on analysis findings), so a
receiver verifies all of them the same way. The header looks like Stripe's:

    X-Marx-Signature: t=1764160000,v1=5257a869e7ecebeda32affa62cdca3fa51cad7e77a0e56ff536d0ce8e108d8bd

Receivers recompute `hex(hmac_sha256(secret, f"{t}.{raw_body}"))`, compare it in constant time and
reject a `t` more than five minutes old (replays).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time

HEADER = "X-Marx-Signature"
TOLERANCE_S = 300


def new_secret() -> str:
    """A fresh signing secret for a webhook subscription (shown to its owner once)."""
    return "whsec_" + secrets.token_urlsafe(32)


def _digest(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, timestamp: int | None = None) -> str:
    """The value of the signature header for `body` (the exact bytes sent)."""
    t = int(time.time()) if timestamp is None else int(timestamp)
    return f"t={t},v1={_digest(secret, t, body)}"


def verify(secret: str, body: bytes, header: str | None, tolerance: int = TOLERANCE_S,
           now: float | None = None) -> bool:
    """True when `header` signs `body` with `secret` and is recent enough."""
    if not header:
        return False
    parts: dict[str, list[str]] = {}
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        t = int(parts.get("t", [""])[0])
    except ValueError:
        return False
    if abs((time.time() if now is None else now) - t) > tolerance:
        return False
    expected = _digest(secret, t, body)
    return any(hmac.compare_digest(expected, v) for v in parts.get("v1", []))
