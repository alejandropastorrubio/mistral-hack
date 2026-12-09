"""Offline test support for the statute connectors: pinned fixtures, a recording MockTransport and state reset.

Fixtures live in `fixtures/statute/` (each ≤ 30 KB, listed in `MANIFEST.json` with source URL and whether they are
real probe captures or derived from one). Nothing here touches the network.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx

from despatch.factcheck import statute
from despatch.factcheck.statute import boe, http, uk_legislation

FIXTURES = Path(__file__).with_name("fixtures") / "statute"
XML = "application/xml; charset=utf-8"
HTML = "text/html; charset=utf-8"
JSON = "application/json"
ATOM = "application/atom+xml; charset=utf-8"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def manifest() -> list[dict]:
    return json.loads((FIXTURES / "MANIFEST.json").read_text(encoding="utf-8"))["files"]


def reset_state() -> None:
    """Breakers, caches and warm-up registries are process-wide: every test starts clean."""
    http.BREAKERS.clear()
    statute.hot.clear()
    boe.lookups.clear()
    uk_legislation.VERIFIED_PUBLICATION.clear()


Reply = tuple[int, str, bytes] | Callable[[httpx.Request], httpx.Response]


class Router:
    """Serve `(status, content_type, body)` by exact path (or path + query), record every request; 599 otherwise."""

    def __init__(self, routes: dict[str, Reply] | None = None):
        self.routes: dict[str, Reply] = dict(routes or {})
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        full = f"{path}?{request.url.query.decode()}" if request.url.query else path
        reply = self.routes.get(full, self.routes.get(path))
        if reply is None:
            return httpx.Response(599, text="unexpected request: " + full)
        if callable(reply):
            return reply(request)
        status, content_type, body = reply
        return httpx.Response(status, headers={"content-type": content_type}, content=body)

    def client(self, **kwargs) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self), **kwargs)

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


LEG = "/{type}/{year}/{number}/{segment}/{version}/data.xml"


def leg_path(doc_type: str, year: int, number: int, segment: str, version: str) -> str:
    return LEG.format(type=doc_type, year=year, number=number, segment=segment, version=version)


BOE_API = "/datosabiertos/api/legislacion-consolidada"


def boe_routes(norm_id: str, *, meta: str | None = None, indice: str | None = None, analisis: str | None = None,
               blocks: dict[str, str] | None = None, search: str | None = None) -> dict[str, Reply]:
    routes: dict[str, Reply] = {}
    if search:
        routes[BOE_API] = (200, JSON, fixture(search))
    if meta:
        routes[f"{BOE_API}/id/{norm_id}/metadatos"] = (200, JSON, fixture(meta))
    if indice:
        routes[f"{BOE_API}/id/{norm_id}/texto/indice"] = (200, JSON, fixture(indice))
    if analisis:
        routes[f"{BOE_API}/id/{norm_id}/analisis"] = (200, JSON, fixture(analisis))
    for block_id, name in (blocks or {}).items():
        routes[f"{BOE_API}/id/{norm_id}/texto/bloque/{block_id}"] = (200, XML, fixture(name))
    return routes
