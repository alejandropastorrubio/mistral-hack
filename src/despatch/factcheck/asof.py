"""The one cutoff every retrieval path uses: what could be known on the sitting date, and nothing later."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from despatch.live.sessions import SessionConfig

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def iso_date(value, *, prefix: bool = False) -> str | None:
    """`YYYY-MM-DD` if `value` is a valid ISO calendar date (or, with `prefix`, starts with one); otherwise None."""
    if isinstance(value, date):
        return value.isoformat()[:10]
    if not isinstance(value, str):
        return None
    candidate = value[:10] if prefix else value.strip()
    if not _ISO_DATE.fullmatch(candidate):
        return None
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError:
        return None


@dataclass(frozen=True)
class AsOf:
    date: str | None  # ISO YYYY-MM-DD; None = no cutoff known (legacy ad-hoc claims)
    live: bool  # the sitting is being captured live right now
    source: Literal["evaluated_on", "as_of", "date", "session_id", "none"]


def effective_as_of(claim: dict | None, session: SessionConfig | None = None) -> AsOf:
    """The evidence cutoff for a claim.

    Date: explicit current assessment, recording date, session date, then session-id prefix.
    `live` comes ONLY from how the sitting is captured (`live`, `mic`, `tab_audio`), never from date == today:
    a historical recording uploaded today is a replay, and replays drop evidence they cannot date.
    """
    live = bool(session is not None and any(getattr(session, flag, False) is True for flag in ("live", "mic", "tab_audio")))
    found = iso_date(getattr(session, "evaluated_on", None))
    if found:
        return AsOf(found, live, "evaluated_on")
    found = iso_date(getattr(session, "as_of", None))
    if found:
        return AsOf(found, live, "as_of")
    found = iso_date(getattr(session, "date", None), prefix=True)
    if found:
        return AsOf(found, live, "date")
    found = iso_date(str((claim or {}).get("session") or ""), prefix=True)
    if found:
        return AsOf(found, live, "session_id")
    return AsOf(None, live, "none")


def coerce_as_of(value: AsOf | str | date | None, claim: dict | None = None) -> AsOf:
    """Accept an `AsOf`, a legacy ISO date string (or `date`), or None (derived from the claim alone).

    A bare legacy date carries no capture mode, so it keeps the historical behaviour: dated items after it are
    dropped, undated items are kept (`live=True`). Callers that want replay strictness pass an `AsOf`.
    """
    if isinstance(value, AsOf):
        return value
    if value is None:
        return effective_as_of(claim, None)
    found = iso_date(value, prefix=True)
    return AsOf(found, True, "date") if found else AsOf(None, True, "none")


def cache_date(as_of: AsOf | None) -> str | None:
    """The cache-key component: a replay is pinned to its date; a live sitting (or no cutoff) shares one entry."""
    if as_of is None or as_of.live:
        return None
    return as_of.date
