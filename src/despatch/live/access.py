"""Single-process pilot access. Shared-key deployments and named accounts are mutually exclusive."""
from __future__ import annotations

import asyncio
import hmac
import html
import secrets
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from .accounts import Account, Accounts, digest

COOKIE = "arco_session"
SESSION_SECONDS = 12 * 3600
RECHECK_SECONDS = 2
LOOPBACK = {"127.0.0.1", "::1"}
WORKER_PATHS = {"/hub/state", "/hub/stream", "/hub/events"}
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
FORM = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sign in · Arco</title>
<style>body{font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;margin:0 16px}
form{display:grid;gap:10px;width:min(22rem,100%)}input,button{font:inherit;padding:10px;border-radius:5px}
input{border:1px solid #85918e}button{background:#075e51;color:white;border:0;margin-top:8px}</style></head>
<body><form method="post" action="/auth/login{query}"><h1>Arco</h1>{message}{user}
<label for="key">Access key</label><input id="key" name="key" type="password" autocomplete="current-password" required>
<button>Sign in</button></form></body></html>"""
USER = '<label for="user">Account</label><input id="user" name="user" autocomplete="username" required>'


@dataclass(frozen=True)
class Session:
    account: Account
    expires: float


def read_only(request) -> bool:
    return bool(request and request.scope.get("arco_user", {}).get("role") == "viewer")


class AccessGate:
    def __init__(self, app, key: str = "", *, accounts: Accounts | None = None):
        if not key and accounts is None:
            raise ValueError("No access configuration")
        self.app = app
        self.accounts = accounts
        self.shared = None if accounts else Account("shared", "editor", digest(key))
        self.sessions: dict[str, Session] = {}

    def _session(self, token: str) -> Session | None:
        session = self.sessions.get(token)
        if session and (time.monotonic() >= session.expires or
                        (self.accounts and self.accounts.get(session.account.name) != session.account)):
            self.sessions.pop(token, None)
            return None
        return session

    @staticmethod
    def _navigation(conn) -> str:
        # Only preserve dashboard navigation. Credentials, redirects and reset flags never propagate.
        query = urlencode([(k, v) for k, v in conn.query_params.items()
                           if k in {"session", "lang", "brand", "watch", "tour", "t"}])
        return "?" + query if query else ""

    async def _login(self, conn, receive, secure: bool):
        query = self._navigation(conn)
        login = conn.scope["path"] == "/auth/login" and conn.scope["method"] == "POST"
        if login:
            if conn.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
                return JSONResponse({"error": "Expected a sign-in form"}, 415, headers=NO_STORE)
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] != "http.request" or len(body) + len(message.get("body", b"")) > 4096:
                    return JSONResponse({"error": "Invalid sign-in form"}, 400, headers=NO_STORE)
                body.extend(message.get("body", b""))
                if not message.get("more_body"):
                    break
            fields = parse_qs(body.decode("utf-8", "replace"))
            name = fields.get("user", [""])[0]
            account = self.accounts.get(name) if self.accounts else self.shared
            supplied = digest(fields.get("key", [""])[0])
            if account and hmac.compare_digest(supplied, account.digest):
                if self.accounts:
                    self.accounts.record("login", account.name, role=account.role)
                self.sessions.pop(conn.cookies.get(COOKIE), None)
                now = time.monotonic()
                self.sessions = {k: v for k, v in self.sessions.items() if v.expires > now}
                token = secrets.token_urlsafe(32)
                self.sessions[token] = Session(account, now + SESSION_SECONDS)
                response = RedirectResponse("/" + query, 303, headers=NO_STORE)
                response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, secure=secure)
                return response
        form = FORM.replace("{user}", USER if self.accounts else "")
        form = form.replace("{message}", '<p role="alert">Sign-in failed.</p>' if login else "")
        return HTMLResponse(form.replace("{query}", html.escape(query)), 401, headers=NO_STORE)

    async def _stream(self, token, scope, receive, send):
        # Revoke an already open audio or event stream even when the connection is idle.
        task = asyncio.create_task(self.app(scope, receive, send))
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=RECHECK_SECONDS)
                if not done and not self._session(token):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    if scope["type"] == "http":
                        await send({"type": "http.response.body", "body": b""})
                    return
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        conn = HTTPConnection(scope)
        headers = conn.headers
        ws = scope["type"] == "websocket"
        path = scope["path"]
        method = scope.get("method", "WS")
        if (not ws and path in WORKER_PATHS and conn.client and conn.client.host in LOOPBACK
                and not any(h in headers for h in ("x-forwarded-for", "forwarded", "origin", "cookie",
                                                   "sec-fetch-site"))):
            return await self.app(scope, receive, send)

        secure = scope.get("scheme") in ("https", "wss") or headers.get("x-forwarded-proto") == "https"
        write = ws or method not in {"GET", "HEAD", "OPTIONS"}
        origin = ("https://" if secure else "http://") + headers.get("host", "")
        foreign = write and (headers.get("origin", origin) != origin or
                             headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"})
        token = conn.cookies.get(COOKIE, "")
        session = self._session(token)
        if not ws and not foreign:
            if method == "POST" and path == "/auth/logout":
                self.sessions.pop(token, None)
                if session and self.accounts:
                    self.accounts.record("logout", session.account.name)
                response = RedirectResponse("/", 303, headers=NO_STORE)
                response.delete_cookie(COOKIE, httponly=True, secure=secure)
                return await response(scope, receive, send)
            if method == "GET" and scope.get("query_string") and "key" in conn.query_params:
                response = RedirectResponse("/" + self._navigation(conn), 303, headers=NO_STORE)
                return await response(scope, receive, send)
            if not session or path == "/auth/login":
                response = await self._login(conn, receive, secure)
                return await response(scope, receive, send)

        worker_only = self.accounts and path.rstrip("/") == "/hub/events"
        if foreign or not session or (write and (session.account.role != "editor" or worker_only)):
            if session and self.accounts:
                self.accounts.record("denied", session.account.name, method=method, status=403)
            if ws:
                await receive()
                return await send({"type": "websocket.close", "code": 1008})
            return await JSONResponse({"error": "Access denied"}, 403, headers=NO_STORE)(scope, receive, send)

        user = session.account
        scope["arco_user"] = {"name": user.name, "role": user.role}
        sensitive = write or path.rstrip("/").endswith("/export")

        async def respond(message):
            if message["type"] == "http.response.start":
                if self.accounts and sensitive:
                    # No raw URLs, cookies, request bodies, titles or export recipients.
                    route = getattr(scope.get("route"), "path", None)
                    ids = {k: v for k, v in scope.get("path_params", {}).items() if k.endswith("_id")}
                    if "session_id" not in ids and "session" in conn.query_params:
                        ids["session_id"] = conn.query_params["session"][:160]
                    self.accounts.record(route or "request", user.name, method=method, role=user.role,
                                         status=message["status"], **ids)
                if path.startswith(("/live/", "/hub/", "/media/", "/faces/", "/thumbs/")):
                    message["headers"] = [(k, v) for k, v in message.get("headers", []) if k != b"cache-control"]
                    message["headers"].append((b"cache-control", b"private, no-store"))
            return await send(message)

        if ws or path.rstrip("/").endswith("/stream"):
            if ws and self.accounts:
                self.accounts.record("audio", user.name, role=user.role)
            return await self._stream(token, scope, receive, respond)
        return await self.app(scope, receive, respond)
