"""Webhooks for the raw event stream: subscribe by event type and sitting, signed, retried, logged.

Every durable hub event that matches a subscription is POSTed as JSON:

    {"id": "dlv_…", "webhook_id": "wh_…", "seq": 1234, "type": "check", "session": "2026-11-18-pmqs",
     "created_at": "2026-11-18T12:07:31Z", "event": {…the hub event…}}

with `X-Marx-Signature: t=<unix>,v1=<hex hmac-sha256(secret, "<t>.<body>")>` (despatch.common.signing),
`X-Marx-Event`, `X-Marx-Delivery` and `X-Marx-Webhook`. A 2xx is success; 408, 429, 5xx and network
errors are retried with backoff (by default after 5 s, 30 s, 2 min and 10 min); other 4xx give up at once.
Every attempt is logged (GET /api/v1/webhooks/{id}/deliveries). Retries live in memory: after a restart
a receiver catches up with GET /api/v1/events?since=<last seq it saw>.

Alert webhooks (findings, not raw events) are a separate feature and share only the signing helper.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
import threading
import time
from collections.abc import Sequence
from datetime import datetime, timezone

import httpx

from despatch.common import signing
from despatch.common.netsafe import Resolver, check_webhook_url, system_resolver

log = logging.getLogger("despatch.api.webhooks")
BACKOFF = (0.0, 5.0, 30.0, 120.0, 600.0)
MAX_TYPES = 30
USER_AGENT = "Marx-Webhooks/1"


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class WebhookStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self._lock = threading.Lock()
        db.execute("""CREATE TABLE IF NOT EXISTS webhooks (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL,
            types TEXT NOT NULL, session TEXT, description TEXT, active INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS webhook_deliveries (
            id TEXT NOT NULL, webhook_id TEXT NOT NULL, seq INTEGER, event_type TEXT, attempt INTEGER NOT NULL,
            at REAL NOT NULL, status_code INTEGER, ok INTEGER NOT NULL, error TEXT, duration_ms INTEGER,
            final INTEGER NOT NULL DEFAULT 0)""")
        db.execute("CREATE INDEX IF NOT EXISTS deliveries_hook ON webhook_deliveries(webhook_id, at)")
        self._hooks: list[dict] | None = None

    @staticmethod
    def _public(row: sqlite3.Row | dict, secret: bool = False) -> dict:
        r = dict(row)
        out = {"id": r["id"], "url": r["url"], "types": json.loads(r["types"]), "session": r["session"],
               "description": r["description"], "active": bool(r["active"]), "created_at": _iso(r["created_at"])}
        if secret:
            out["secret"] = r["secret"]
        return out

    def create(self, owner: str, url: str, types: Sequence[str] | None, session: str | None = None,
               description: str | None = None, resolve: Resolver | None = system_resolver) -> dict:
        url = check_webhook_url(url, resolve)
        types = [t.strip() for t in (types or ["*"]) if isinstance(t, str) and t.strip()]
        if not types or len(types) > MAX_TYPES or any(len(t) > 64 for t in types):
            raise ValueError(f"types must be 1 to {MAX_TYPES} event types (or '*')")
        row = {"id": "wh_" + secrets.token_hex(8), "owner": owner, "url": url, "secret": signing.new_secret(),
               "types": json.dumps(sorted(set(types))), "session": session or None,
               "description": (description or "")[:200] or None, "active": 1, "created_at": time.time()}
        with self._lock:
            self.db.execute("INSERT INTO webhooks(id, owner, url, secret, types, session, description, active, "
                            "created_at) VALUES (:id,:owner,:url,:secret,:types,:session,:description,:active,"
                            ":created_at)", row)
            self._hooks = None
        return self._public(row, secret=True)

    def list(self, owner: str) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT * FROM webhooks WHERE owner = ? ORDER BY created_at", (owner,)).fetchall()
        return [self._public(r) for r in rows]

    def get(self, owner: str, hook_id: str) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM webhooks WHERE owner = ? AND id = ?", (owner, hook_id)).fetchone()
        return self._public(r) if r else None

    def delete(self, owner: str, hook_id: str) -> bool:
        with self._lock:
            cur = self.db.execute("DELETE FROM webhooks WHERE owner = ? AND id = ?", (owner, hook_id))
            self._hooks = None
        return cur.rowcount > 0

    def matching(self, event: dict) -> list[dict]:
        with self._lock:
            if self._hooks is None:
                self._hooks = [dict(r) | {"types": set(json.loads(r["types"]))}
                               for r in self.db.execute("SELECT * FROM webhooks WHERE active = 1").fetchall()]
            hooks = self._hooks
        return [h for h in hooks if ("*" in h["types"] or event.get("type") in h["types"])
                and (not h["session"] or h["session"] == event.get("session"))]

    def record(self, delivery_id: str, hook_id: str, seq: int | None, event_type: str | None, attempt: int,
               status: int | None, ok: bool, error: str | None, duration_ms: int, final: bool) -> None:
        with self._lock:
            self.db.execute("INSERT INTO webhook_deliveries(id, webhook_id, seq, event_type, attempt, at, status_code, "
                            "ok, error, duration_ms, final) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (delivery_id, hook_id, seq, event_type, attempt, time.time(), status, int(ok),
                             (error or "")[:300] or None, duration_ms, int(final)))

    def deliveries(self, owner: str, hook_id: str, limit: int = 50) -> list[dict] | None:
        if not self.get(owner, hook_id):
            return None
        with self._lock:
            rows = self.db.execute("SELECT * FROM webhook_deliveries WHERE webhook_id = ? ORDER BY at DESC, attempt DESC "
                                   "LIMIT ?", (hook_id, limit)).fetchall()
        return [{"delivery_id": r["id"], "seq": r["seq"], "event_type": r["event_type"], "attempt": r["attempt"],
                 "at": _iso(r["at"]), "status_code": r["status_code"], "ok": bool(r["ok"]), "error": r["error"],
                 "duration_ms": r["duration_ms"], "final": bool(r["final"])} for r in rows]


class Dispatcher:
    """Listens to the hub and delivers matching events to their webhooks."""

    def __init__(self, hub, store: WebhookStore, client: httpx.AsyncClient | None = None,
                 backoff: Sequence[float] = BACKOFF, resolver: Resolver | None = system_resolver,
                 timeout: float = 10.0, concurrency: int = 16, sleep=asyncio.sleep):
        self.hub, self.store = hub, store
        self.client = client
        self._own_client = client is None
        self.backoff, self.resolver, self.timeout = tuple(backoff), resolver, timeout
        self.sleep = sleep
        self._sem = asyncio.Semaphore(concurrency)
        self._task: asyncio.Task | None = None
        self._sub = None
        self.inflight: set[asyncio.Task] = set()

    def start(self) -> None:
        if self._task:
            return
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=self.timeout, follow_redirects=False,
                                            headers={"User-Agent": USER_AGENT})
        self._sub = self.hub.subscribe(None, None)
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        if self._sub is not None:
            self.hub.unsubscribe(self._sub)
            self._sub = None
        for t in list(self.inflight):
            t.cancel()
        if self._own_client and self.client:
            await self.client.aclose()
            self.client = None

    async def _run(self) -> None:
        while True:
            seq, event = await self._sub.queue.get()
            self.dispatch(seq, event)

    def dispatch(self, seq: int, event: dict) -> list[asyncio.Task]:
        tasks = []
        for hook in self.store.matching(event):
            task = asyncio.create_task(self.deliver(hook, seq, event))
            self.inflight.add(task)
            task.add_done_callback(self.inflight.discard)
            tasks.append(task)
        return tasks

    async def deliver(self, hook: dict, seq: int | None, event: dict) -> bool:
        delivery_id = "dlv_" + secrets.token_hex(8)
        body = json.dumps({"id": delivery_id, "webhook_id": hook["id"], "seq": seq, "type": event.get("type"),
                           "session": event.get("session"), "created_at": _iso(time.time()), "event": event},
                          ensure_ascii=False, separators=(",", ":")).encode()
        for attempt, delay in enumerate(self.backoff, start=1):
            if delay:
                await self.sleep(delay)
            last = attempt == len(self.backoff)
            started = time.perf_counter()
            status, error, retry = None, None, True
            try:
                if self.resolver is not None:     # the host may have been re-pointed since it was subscribed
                    await asyncio.to_thread(check_webhook_url, hook["url"], self.resolver)
                headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT,
                           signing.HEADER: signing.sign(hook["secret"], body), "X-Marx-Event": str(event.get("type")),
                           "X-Marx-Delivery": delivery_id, "X-Marx-Webhook": hook["id"]}
                async with self._sem:
                    r = await self.client.post(hook["url"], content=body, headers=headers, timeout=self.timeout)
                status = r.status_code
                if 200 <= status < 300:
                    self.store.record(delivery_id, hook["id"], seq, event.get("type"), attempt, status, True, None,
                                      int((time.perf_counter() - started) * 1000), True)
                    return True
                error = f"HTTP {status}"
                retry = status in (408, 429) or status >= 500
            except ValueError as e:              # the URL is no longer allowed: never retry
                error, retry = str(e), False
            except httpx.HTTPError as e:
                error = f"{type(e).__name__}"
            final = last or not retry
            self.store.record(delivery_id, hook["id"], seq, event.get("type"), attempt, status, False, error,
                              int((time.perf_counter() - started) * 1000), final)
            if final:
                log.info("webhook %s gave up on seq %s after %d attempt(s): %s", hook["id"], seq, attempt, error)
                return False
        return False
