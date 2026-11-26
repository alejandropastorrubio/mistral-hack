"""Who is calling: `Authorization: Bearer marx_…`, scopes and the per-key rate limit.

Shared by the REST API (a FastAPI dependency) and the MCP endpoint (an ASGI wrapper), so both
answer 401/403/429 the same way. With DESPATCH_API_OPEN=1, a request from this machine that
carries no key is let in as the `local` principal (development only).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

from fastapi import HTTPException, Request, Response

from .keys import KeyStore, Principal, RateLimiter

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
LOCAL = Principal("local", "local development (DESPATCH_API_OPEN=1)", frozenset({"read", "webhooks"}), 600)


@dataclass
class Denied(Exception):
    status: int
    message: str
    retry_after: float = 0.0

    def headers(self) -> dict[str, str]:
        if self.status == 401:
            return {"WWW-Authenticate": 'Bearer realm="marx"'}
        if self.status == 429:
            return {"Retry-After": str(max(1, int(self.retry_after + 0.999)))}
        return {}


def open_for_localhost() -> bool:
    return os.getenv("DESPATCH_API_OPEN", "0") == "1"


class Auth:
    def __init__(self, keys: KeyStore, limiter: RateLimiter | None = None):
        self.keys = keys
        self.limiter = limiter or RateLimiter()

    def check(self, authorization: str | None, client_host: str | None, scope: str) -> tuple[Principal, dict]:
        """The principal and the rate-limit headers, or raise Denied."""
        token = None
        if authorization:
            kind, _, value = authorization.partition(" ")
            if kind.lower() != "bearer" or not value.strip():
                raise Denied(401, "use 'Authorization: Bearer <api key>'")
            token = value.strip()
        if token is None:
            if open_for_localhost() and client_host in LOCAL_HOSTS:
                principal = LOCAL
            else:
                raise Denied(401, "an API key is required ('Authorization: Bearer <api key>')")
        else:
            principal = self.keys.verify(token)
            if principal is None:
                raise Denied(401, "the API key is not valid or was revoked")
        if not principal.can(scope):
            raise Denied(403, f"this API key does not have the '{scope}' scope")
        ok, remaining, wait = self.limiter.take(principal.kid, principal.rate_per_min)
        headers = {"X-RateLimit-Limit": str(principal.rate_per_min), "X-RateLimit-Remaining": str(remaining)}
        if not ok:
            raise Denied(429, "rate limit exceeded, slow down", wait)
        return principal, headers

    def require(self, scope: str):
        """FastAPI dependency: `principal = Depends(auth.require("read"))`."""
        def dependency(request: Request, response: Response) -> Principal:
            try:
                principal, headers = self.check(request.headers.get("authorization"),
                                                request.client.host if request.client else None, scope)
            except Denied as d:
                raise HTTPException(d.status, d.message, headers=d.headers()) from None
            response.headers.update(headers)
            request.state.rate_headers = headers      # for endpoints that return their own Response
            return principal
        return dependency


class ASGIAuth:
    """Puts an ASGI app (the MCP endpoint) behind the same keys, scope and rate limit."""

    def __init__(self, app, auth: Auth, scope: str = "read"):
        self.app, self.auth, self.scope = app, auth, scope

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        client = scope.get("client") or (None, None)
        try:
            principal, extra = self.auth.check(headers.get("authorization"), client[0], self.scope)
        except Denied as d:
            body = json.dumps({"detail": d.message}).encode()
            await send({"type": "http.response.start", "status": d.status,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
                        + [(k.lower().encode(), v.encode()) for k, v in d.headers().items()]})
            await send({"type": "http.response.body", "body": body})
            return
        scope = {**scope, "state": {**(scope.get("state") or {}), "marx_principal": principal}}

        async def send_with_limits(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": list(message.get("headers", []))
                           + [(k.lower().encode(), v.encode()) for k, v in extra.items()]}
            await send(message)

        await self.app(scope, receive, send_with_limits)
