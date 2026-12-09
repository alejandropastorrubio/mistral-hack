"""Offline test support for the statute connectors: pinned fixtures, a recording MockTransport and state reset.

Fixtures live in `fixtures/statute/` (each ≤ 30 KB, listed in `MANIFEST.json` with source URL and whether they are
real probe captures or derived from one). Nothing here touches the network.
"""

from __future__ import annotations

import atexit
import json
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import httpx

from despatch.factcheck import statute
from despatch.factcheck.statute import boe, http, index, preload, uk_legislation

FIXTURES = Path(__file__).with_name("fixtures") / "statute"
XML = "application/xml; charset=utf-8"
HTML = "text/html; charset=utf-8"
JSON = "application/json"
ATOM = "application/atom+xml; charset=utf-8"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def manifest() -> list[dict]:
    return json.loads((FIXTURES / "MANIFEST.json").read_text(encoding="utf-8"))["files"]


_SCRATCH: list[Path] = []


def _scratch() -> Path:
    if not _SCRATCH:
        _SCRATCH.append(Path(tempfile.mkdtemp(prefix="despatch-statute-test-")))
        atexit.register(shutil.rmtree, _SCRATCH[0], True)
    return _SCRATCH[0]


def fresh_index() -> Path:
    """Point the statute index at a new, empty file (never the operator's `_local` index)."""
    folder = Path(tempfile.mkdtemp(dir=_scratch()))
    index.INDEX_PATH = folder / "index.sqlite3"
    index.reset_schema_cache()
    index.lru.clear()
    return index.INDEX_PATH


def reset_state() -> None:
    """Breakers, caches, warm-up registries and the SQLite index are process-wide: every test starts clean."""
    http.BREAKERS.clear()
    statute.hot.clear()
    boe.lookups.clear()
    uk_legislation.VERIFIED_PUBLICATION.clear()
    preload._ensured.clear()
    preload._operator_cache.clear()
    fresh_index()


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


# ---------------------------------------------------------------------------------------------------------------
# Bills API (PR 3): bill 4125, the Civil Aviation (Consumer Protection and Regulatory Reform) Bill [HL]

BILLS_API = "/api/v1"
BILL_ID = 4125
BILL_TITLE = "Civil Aviation (Consumer Protection and Regulatory Reform) Bill [HL]"
HL40_URL = "https://bills-api.parliament.uk/api/v1/Publications/67252/Documents/8626/Download"
HL1_URL = "https://bills-api.parliament.uk/api/v1/Publications/66343/Documents/8253/Download"


def fixture_json(name: str):
    return json.loads(fixture(name))


def paged(items: list[dict]) -> Callable[[httpx.Request], httpx.Response]:
    """A Skip/Take endpoint over `items` (totalResults = len(items))."""
    def reply(request: httpx.Request) -> httpx.Response:
        skip = int(request.url.params.get("Skip") or 0)
        take = int(request.url.params.get("Take") or 20)
        return httpx.Response(200, json={"items": items[skip:skip + take], "totalResults": len(items),
                                         "itemsPerPage": take})
    return reply


def akn_print(published: str = "2026-07-14T14:48:50Z", stage_version: str | None = None) -> bytes:
    """The trimmed HL Bill 40 AKN, optionally re-dated (as a stand-in for another print of the same Bill)."""
    raw = fixture("akn_bill_4125_hl40_trimmed.xml").decode("utf-8")
    raw = raw.replace('date="2026-07-14T14:48:50Z" name="published"', f'date="{published}" name="published"')
    if stage_version:
        raw = raw.replace("As amended on Report", stage_version)
    return raw.encode("utf-8")


def amendment_detail(amendment_id: int, stage_id: int, *, clause: int = 1, number: str = "18",
                     decision: str | None = "Agreed", text: str | None = None) -> dict:
    """The probed amendment detail (10036750), re-keyed for derived test amendments."""
    detail = fixture_json("bills_amendment_10036750.json")
    detail.update({"amendmentId": amendment_id, "billStageId": stage_id, "clause": clause,
                   "marshalledListText": number, "decision": decision})
    if text is not None:
        detail["amendmentLines"] = [{"text": f"<p>{text}</p>", "isImage": False}]
    return detail


def bill_routes(*, amendments: dict[int, list[dict]] | None = None, details: dict[int, dict] | None = None,
                publications: list[dict] | None = None, stages: list[dict] | None = None) -> dict:
    """Router routes for the Bills API host. `amendments`: stage id -> list items; `details`: amendmentId -> detail."""
    base = f"{BILLS_API}/Bills/{BILL_ID}"
    pubs = fixture_json("bills_publications_4125.json")
    if publications is not None:
        pubs["publications"] = publications
    routes: dict = {
        f"{BILLS_API}/Bills": (200, JSON, fixture("bills_search_civil_aviation.json")),
        base: (200, JSON, fixture("bills_bill_4125.json")),
        f"{base}/Stages": paged(stages if stages is not None else fixture_json("bills_stages_4125.json")["items"]),
        f"{base}/Publications": (200, JSON, json.dumps(pubs).encode()),
        "/api/v1/Publications/67252/Documents/8626/Download": (200, XML, akn_print()),
        "/api/v1/Publications/66343/Documents/8253/Download": (
            200, XML, akn_print("2026-05-14T09:00:00Z", "As introduced")),
    }
    listed = {20891: fixture_json("bills_amendments_4125_20891.json")["items"],
              20758: fixture_json("bills_amendments_4125_20758.json")["items"]}
    listed.update(amendments or {})
    for stage in fixture_json("bills_stages_4125.json")["items"]:
        routes[f"{base}/Stages/{stage['id']}/Amendments"] = paged(listed.get(stage["id"], []))
    found = {}
    for stage_id, items in listed.items():  # every listed amendment has a detail (derived from the probed one)
        for item in items:
            if item.get("amendmentId"):
                found[item["amendmentId"]] = amendment_detail(
                    item["amendmentId"], stage_id, clause=item.get("clause") or 1,
                    number=str(item.get("marshalledListText") or item["amendmentId"]), decision=item.get("decision"))
    found[10036750] = fixture_json("bills_amendment_10036750.json")
    found.update(details or {})
    for amendment_id, detail in found.items():
        routes[f"{base}/Stages/{detail['billStageId']}/Amendments/{amendment_id}"] = (
            200, JSON, json.dumps(detail).encode())
    return routes
