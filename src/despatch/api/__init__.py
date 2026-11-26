"""Marx public API v1 (H6) and the MCP endpoint (H5), mounted on the live server by `install`."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from .auth import ASGIAuth, Auth
from .keys import KeyStore, RateLimiter, open_db
from .router import build_router
from .service import MarxData
from .webhooks import Dispatcher, WebhookStore


def _mcp_security():
    from mcp.server.transport_security import TransportSecuritySettings
    extra = [h.strip() for h in os.getenv("DESPATCH_MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *extra],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*",
                         *[f"https://{h}" for h in extra]])


def install(app, hub, sessions=None, port: int | None = None, db_path: Path | str | None = None,
            webhooks: bool = True, mcp: bool = True) -> MarxData:
    """Add /api/v1 (and its OpenAPI docs), the event webhooks and the /mcp endpoint to a FastAPI app.

    Call it before any catch-all mount (the dashboard's StaticFiles at "/")."""
    from starlette.routing import Route

    from despatch.live.sessions import all_sessions
    db = open_db(db_path)
    auth = Auth(KeyStore(db), RateLimiter())
    hooks = WebhookStore(db)
    data = MarxData(hub, sessions or all_sessions)
    app.include_router(build_router(data, auth, hooks))
    app.state.marx_api = data
    dispatcher = Dispatcher(hub, hooks) if webhooks else None
    server = None
    if mcp:
        from despatch.mcp.backend import LocalBackend
        from despatch.mcp.server import build_server
        server = build_server(LocalBackend(data, live_base=f"http://127.0.0.1:{port or os.getenv('DESPATCH_PORT', '8080')}"))
        inner = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                           transport_security=_mcp_security())
        app.router.routes.append(Route("/mcp", endpoint=ASGIAuth(inner, auth, "read")))

    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with original(a) as state:
            if server is not None:
                async with server.session_manager.run():
                    if dispatcher:
                        dispatcher.start()
                    try:
                        yield state
                    finally:
                        if dispatcher:
                            await dispatcher.stop()
            else:
                if dispatcher:
                    dispatcher.start()
                try:
                    yield state
                finally:
                    if dispatcher:
                        await dispatcher.stop()

    app.router.lifespan_context = lifespan
    return data


__all__ = ["install", "MarxData", "KeyStore", "Auth", "WebhookStore", "Dispatcher"]
