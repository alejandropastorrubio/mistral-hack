"""Where the MCP tools get their answers.

* `LocalBackend`: in the same process as the hub (the /mcp endpoint of the live server, tests,
  or `python -m despatch.mcp --events file.jsonl` for offline use).
* `HttpBackend`: a running Marx server's public API (/api/v1) with an API key, which is what the
  stdio server uses by default, so Claude Desktop or Vibe on a laptop see the live sittings.

Search (/live/search) and alerts (/live/alerts) are other agents' features: both backends call them
over HTTP and say plainly when the server does not have them yet.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx

from despatch.api.service import MarxData, NotFound

SEARCH_PATH = "/live/search"     # served by despatch.memory (q, session, speaker, limit)
ALERTS_PATH = "/alerts"          # served by despatch.alerts: /alerts/propose, then /alerts/rules


class BackendError(Exception):
    pass


async def _proxy(client: httpx.AsyncClient, method: str, url: str, what: str, **kw) -> Any:
    try:
        r = await client.request(method, url, **kw)
    except httpx.HTTPError as e:
        raise BackendError(f"{what} is unavailable: could not reach {url} ({type(e).__name__})") from None
    if r.status_code in (404, 405):
        raise BackendError(f"{what} is not available on this Marx server yet ({method} {url} → {r.status_code}).")
    if r.status_code >= 400:
        raise BackendError(f"{what} failed: HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


class LocalBackend:
    def __init__(self, data: MarxData, live_base: str | None = None):
        self.data = data
        self.live_base = (live_base or f"http://127.0.0.1:{os.getenv('DESPATCH_PORT', '8080')}").rstrip("/")

    async def call(self, name: str, *args, **kwargs) -> Any:
        try:
            return getattr(self.data, name)(*args, **kwargs)
        except NotFound as e:
            raise BackendError(str(e)) from None

    async def search(self, params: dict) -> Any:
        async with httpx.AsyncClient(timeout=20) as c:
            return await _proxy(c, "GET", self.live_base + SEARCH_PATH, "Search across sittings",
                                params={k: v for k, v in params.items() if v is not None})

    async def alerts_create(self, body: dict) -> Any:
        async with httpx.AsyncClient(timeout=30) as c:
            return await create_alert(c, self.live_base, body)


def alert_rule(draft: dict, body: dict) -> dict:
    """An alerts rule from the alerts service's draft (/alerts/propose), narrowed by the MCP arguments."""
    rule = dict(draft.get("rule") or draft)
    if body.get("session"):
        rule["sessions"] = [body["session"]]
    if body.get("speaker"):
        rule["people"] = sorted({*(rule.get("people") or []), body["speaker"]})
    if body.get("webhook_url"):
        rule["channels"] = [*(rule.get("channels") or []), {"kind": "webhook", "url": body["webhook_url"]}]
    rule.setdefault("sentence", body.get("description") or "")
    return rule


async def create_alert(c: httpx.AsyncClient, base: str, body: dict) -> Any:
    draft = await _proxy(c, "POST", base + ALERTS_PATH + "/propose", "Alerts", json={"sentence": body.get("description") or ""})
    rule = await _proxy(c, "POST", base + ALERTS_PATH + "/rules", "Alerts", json=alert_rule(draft, body))
    return {"rule": rule, "explanation": (draft or {}).get("explanation"), "source": (draft or {}).get("source")}


class HttpBackend:
    """Same answers as LocalBackend, fetched from /api/v1 of a running server."""

    ROUTES = {
        "sittings": lambda since=None, until=None, house=None: ("/sittings", {"since": since, "until": until,
                                                                             "house": house, "limit": 500}),
        "sitting_detail": lambda s: (f"/sittings/{s}", {}),
        "turns": lambda s, speaker=None, q=None, include_chair=True: (
            f"/sittings/{s}/turns", {"speaker": speaker, "q": q, "include_chair": include_chair, "limit": 500}),
        "claims": lambda s, verdict=None, speaker=None, checkable_only=False: (
            f"/sittings/{s}/claims", {"verdict": verdict, "speaker": speaker, "checkable_only": checkable_only,
                                      "limit": 500}),
        "answers": lambda s, quality=None, speaker=None, role="either": (
            f"/sittings/{s}/answers", {"quality": quality, "speaker": speaker, "role": role, "limit": 500}),
        "dodges": lambda s, speaker=None: (
            f"/sittings/{s}/answers", {"quality": "ambivalent,clear_non_reply", "speaker": speaker,
                                       "role": "answerer", "limit": 500}),
        "commitments": lambda s, speaker=None: (f"/sittings/{s}/commitments", {"speaker": speaker, "limit": 500}),
        "positions": lambda s: (f"/sittings/{s}/positions", {}),
        "scoreboard": lambda s: (f"/sittings/{s}/scoreboard", {}),
        "briefing": lambda s, version=None: (f"/sittings/{s}/briefing", {"v": version}),
        "speaker_profile": lambda s, who: (f"/sittings/{s}/speakers/{who}", {}),
    }

    def __init__(self, base: str, api_key: str | None, client: httpx.AsyncClient | None = None):
        self.base = base.rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = client or httpx.AsyncClient(timeout=30, headers=headers)
        self._lock = asyncio.Lock()

    async def call(self, name: str, *args, **kwargs) -> Any:
        path, params = self.ROUTES[name](*args, **kwargs)
        params = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in params.items() if v is not None}
        try:
            r = await self.client.get(f"{self.base}/api/v1{path}", params=params)
        except httpx.HTTPError as e:
            raise BackendError(f"cannot reach the Marx server at {self.base} ({type(e).__name__}); "
                               "is it running? (uv run --no-sync python -m despatch.live)") from None
        if r.status_code == 401:
            raise BackendError("the Marx server wants an API key: set MARX_API_KEY")
        if r.status_code >= 400:
            detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text
            raise BackendError(f"{detail}")
        out = r.json()
        if isinstance(out, dict) and "items" in out and name not in ("sitting_detail", "briefing", "speaker_profile"):
            return out["items"]
        return out

    async def search(self, params: dict) -> Any:
        return await _proxy(self.client, "GET", self.base + SEARCH_PATH, "Search across sittings",
                            params={k: v for k, v in params.items() if v is not None})

    async def alerts_create(self, body: dict) -> Any:
        return await create_alert(self.client, self.base, body)
