"""Public API v1 (H6): /api/v1/… — documented at /docs and /openapi.json.

Everything is read-only except webhook subscriptions. Every item carries a `cite` block: the sitting,
the speaker, the UK time and the official parliamentlive.tv clip of the moment.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from . import export
from .auth import Auth
from .keys import Principal
from .service import MarxData, NotFound, as_rows
from .webhooks import WebhookStore

SESSION = Annotated[str, Path(description="Sitting id, e.g. `2026-11-18-pmqs` (see GET /api/v1/sittings)")]
LIMIT = Annotated[int, Query(ge=1, le=500, description="Page size")]
OFFSET = Annotated[int, Query(ge=0, description="Items to skip")]
SPEAKER = Annotated[str | None, Query(description="Speaker key (`andyburnham`) or part of a name (`Burnham`)")]
EXPORTS = ("claims", "answers", "commitments", "scoreboard")


def page(items: list, limit: int, offset: int) -> dict:
    return {"total": len(items), "limit": limit, "offset": offset, "items": items[offset:offset + limit]}


class WebhookIn(BaseModel):
    url: str = Field(description="https URL on a public host; it receives POSTs signed with X-Marx-Signature")
    types: list[str] = Field(default=["*"], description="Event types (`check`, `qa`, `commitment`, `turn`…) or `*`")
    session: str | None = Field(default=None, description="Only events of this sitting (default: every sitting)")
    description: str | None = Field(default=None, max_length=200)


def build_router(data: MarxData, auth: Auth, hooks: WebhookStore, resolver=None) -> APIRouter:
    from despatch.common.netsafe import system_resolver
    resolver = resolver or system_resolver
    read = Depends(auth.require("read"))
    r = APIRouter(prefix="/api/v1", tags=["Marx API v1"])

    def found(fn, *args, **kwargs) -> Any:
        try:
            return fn(*args, **kwargs)
        except NotFound as e:
            raise HTTPException(404, str(e)) from None

    @r.get("/sittings", summary="Sittings Marx knows about", dependencies=[read])
    def sittings(since: Annotated[str | None, Query(description="ISO date, inclusive")] = None,
                 until: Annotated[str | None, Query(description="ISO date, inclusive")] = None,
                 house: Annotated[str | None, Query(description="e.g. `Commons`")] = None,
                 limit: LIMIT = 50, offset: OFFSET = 0):
        """Newest first, with how much has been analysed in each (turns, claims, Q→A pairs, commitments)."""
        return page(data.sittings(since, until, house), limit, offset)

    @r.get("/sittings/{session}", summary="One sitting", dependencies=[read])
    def sitting(session: SESSION):
        """Title, house, date, the official event link, counts and live chapters."""
        return found(data.sitting_detail, session)

    @r.get("/sittings/{session}/turns", summary="Transcript, speech by speech", dependencies=[read])
    def turns(session: SESSION, speaker: SPEAKER = None,
              q: Annotated[str | None, Query(description="Only speeches containing this text")] = None,
              include_chair: bool = True, limit: LIMIT = 100, offset: OFFSET = 0):
        return page(found(data.turns, session, speaker=speaker, q=q, include_chair=include_chair), limit, offset)

    @r.get("/sittings/{session}/claims", summary="Claims with their fact-check verdicts", dependencies=[read])
    def claims(session: SESSION,
               verdict: Annotated[str | None, Query(description="Comma-separated: supported, contradicted, misleading, "
                                                    "context, unverified, checking, not_checkable")] = None,
               speaker: SPEAKER = None, checkable_only: bool = False, limit: LIMIT = 100, offset: OFFSET = 0):
        """Verdicts follow the dashboard exactly: `checking` until a final check arrives, `null` for opinions."""
        return page(found(data.claims, session, verdict=verdict, speaker=speaker, checkable_only=checkable_only),
                    limit, offset)

    @r.get("/sittings/{session}/answers", summary="Question → answer pairs with CLARITY ratings", dependencies=[read])
    def answers(session: SESSION,
                quality: Annotated[str | None, Query(description="Comma-separated: clear_reply, ambivalent, "
                                                     "clear_non_reply")] = None,
                speaker: SPEAKER = None,
                role: Annotated[str, Query(pattern="^(either|asker|answerer)$",
                                           description="Whether `speaker` asked, answered, or either")] = "either",
                limit: LIMIT = 100, offset: OFFSET = 0):
        """Each pair: question and answer quotes with their clips, quality (answered / partly / not) and the
        CLARITY evasion type (`General`, `Dodging`, `Deflection`…) with a plain-English label."""
        return page(found(data.answers, session, quality=quality, speaker=speaker, role=role), limit, offset)

    @r.get("/sittings/{session}/commitments", summary="Promises and commitments", dependencies=[read])
    def commitments(session: SESSION, speaker: SPEAKER = None, limit: LIMIT = 100, offset: OFFSET = 0):
        return page(found(data.commitments, session, speaker=speaker), limit, offset)

    @r.get("/sittings/{session}/positions", summary="Each speaker's latest stance", dependencies=[read])
    def positions(session: SESSION):
        return {"items": found(data.positions, session)}

    @r.get("/sittings/{session}/scoreboard", summary="Per-speaker scoreboard", dependencies=[read])
    def scoreboard(session: SESSION):
        """Talk time, speeches, words, claims by verdict, questions asked and answered, commitments and
        interruptions: the same numbers as the dashboard's Speakers tab."""
        return {"items": found(data.scoreboard, session)}

    @r.get("/sittings/{session}/speakers/{speaker}", summary="A speaker in a sitting", dependencies=[read])
    def speaker(session: SESSION, speaker: Annotated[str, Path(description="Speaker key or part of a name")]):
        return found(data.speaker_profile, session, speaker)

    @r.get("/sittings/{session}/briefing", summary="The end-of-sitting briefing", dependencies=[read])
    def briefing(session: SESSION, v: Annotated[str | None, Query(description="A stored version")] = None):
        return found(data.briefing, session, v)

    @r.get("/sittings/{session}/export/{name}", summary="Export as CSV or XLSX", dependencies=[read],
           responses={200: {"content": {export.CSV_TYPE: {}, export.XLSX_TYPE: {}}}})
    def export_table(request: Request, session: SESSION,
                     name: Annotated[str, Path(description="`claims|answers|commitments|scoreboard` + `.csv` or "
                                                           "`.xlsx`, or `all.xlsx` for one workbook")]):
        m = re.fullmatch(r"(claims|answers|commitments|scoreboard|all)\.(csv|xlsx)", name)
        if not m or (m[1] == "all" and m[2] == "csv"):
            raise HTTPException(404, "export one of claims, answers, commitments, scoreboard as .csv or .xlsx, "
                                     "or all.xlsx")
        kinds = EXPORTS if m[1] == "all" else (m[1],)
        tables = []
        for kind in kinds:
            items = found({"claims": data.claims, "answers": data.answers, "commitments": data.commitments,
                           "scoreboard": data.scoreboard}[kind], session)
            tables.append((kind, *as_rows(kind, items)))
        safe = re.sub(r"[^A-Za-z0-9_-]", "", session)
        if m[2] == "csv":
            body, media = export.to_csv(tables[0][1], tables[0][2]), export.CSV_TYPE
        else:
            body, media = export.to_xlsx(tables), export.XLSX_TYPE
        return Response(body, media_type=media,
                         headers={"Content-Disposition": f'attachment; filename="marx-{safe}-{m[1]}.{m[2]}"',
                                  **getattr(request.state, "rate_headers", {})})

    @r.get("/events", summary="Durable events since a cursor", dependencies=[read])
    def events(since: Annotated[int, Query(ge=0, description="Return events after this seq (0 = from the start)")] = 0,
               limit: Annotated[int, Query(ge=1, le=1000)] = 200,
               session: Annotated[str | None, Query(description="Only this sitting")] = None,
               types: Annotated[str | None, Query(description="Comma-separated event types")] = None):
        """The hub's ordered log. Keep `next_cursor` and pass it as `since` next time; `has_more` says
        whether to ask again straight away. Live streaming: GET /live/stream (SSE)."""
        return data.events(since, limit, session, (types or "").split(","))

    # -- webhooks --------------------------------------------------------------------------------
    hooks_scope = auth.require("webhooks")

    @r.post("/webhooks", summary="Subscribe to events", status_code=201, tags=["Webhooks"])
    def create_webhook(body: WebhookIn, who: Principal = Depends(hooks_scope)):
        """Returns the subscription with its signing `secret`, shown only this once. Verify each delivery:
        `X-Marx-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`."""
        if body.session:
            found(data.config, body.session)
        try:
            return hooks.create(who.kid, body.url, body.types, body.session, body.description, resolve=resolver)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @r.get("/webhooks", summary="Your subscriptions", tags=["Webhooks"])
    def list_webhooks(who: Principal = Depends(hooks_scope)):
        return {"items": hooks.list(who.kid)}

    @r.get("/webhooks/{hook_id}", summary="One subscription", tags=["Webhooks"])
    def get_webhook(hook_id: str, who: Principal = Depends(hooks_scope)):
        hook = hooks.get(who.kid, hook_id)
        if not hook:
            raise HTTPException(404, "no such webhook")
        return hook

    @r.delete("/webhooks/{hook_id}", summary="Unsubscribe", status_code=204, tags=["Webhooks"])
    def delete_webhook(hook_id: str, who: Principal = Depends(hooks_scope)):
        if not hooks.delete(who.kid, hook_id):
            raise HTTPException(404, "no such webhook")
        return Response(status_code=204)

    @r.get("/webhooks/{hook_id}/deliveries", summary="Delivery log", tags=["Webhooks"])
    def deliveries(hook_id: str, limit: Annotated[int, Query(ge=1, le=500)] = 50,
                   who: Principal = Depends(hooks_scope)):
        """Every attempt, newest first: status code, error, duration, and whether it was the last try."""
        log = hooks.deliveries(who.kid, hook_id, limit)
        if log is None:
            raise HTTPException(404, "no such webhook")
        return {"items": log}

    return r
