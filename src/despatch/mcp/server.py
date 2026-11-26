"""Marx MCP server (H5): ask about Parliament from Claude, Mistral Vibe, ChatGPT or any MCP client.

Read only, sources cited: every item carries `cite` with the sitting, the speaker, the UK time and
`clip_url`, the official parliamentlive.tv player cut to that moment.

    uv run --no-sync python -m despatch.mcp                          # stdio, talks to a running server
    MARX_API_URL=https://marx.example MARX_API_KEY=marx_… python -m despatch.mcp
    uv run --no-sync python -m despatch.mcp --events fixtures/api/pmqs_2026-11-18.jsonl   # offline

Over HTTP it is served by the live server at /mcp (streamable HTTP, same API keys as /api/v1).
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from .backend import BackendError

INSTRUCTIONS = """Marx follows the UK Parliament live and analyses each sitting: who spoke, the claims they made
and fact-check verdicts, which questions were answered or dodged (CLARITY ratings), promises, stances and a
scoreboard. Start with `sittings` to find a sitting id (e.g. 2026-11-18-pmqs), then use the other tools.
Read only, sources cited: quote `cite.clip_url` (the official parliamentlive.tv clip) and the speaker's name when
you report something. Verdicts: supported = true, contradicted = false, misleading, context = needs context,
unverified = could not be settled, checking = not finished yet."""

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)
SITTING = Annotated[str, Field(description="Sitting id from `sittings`, e.g. '2026-11-18-pmqs'")]
SPEAKER = Annotated[str | None, Field(description="Optional: a speaker's name or part of it ('Burnham'), or key")]


def _cut(items: list, limit: int, offset: int = 0) -> dict:
    return {"total": len(items), "offset": offset, "returned": len(items[offset:offset + limit]),
            "items": items[offset:offset + limit]}


def build_server(backend, name: str = "marx") -> MCPServer:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    mcp = MCPServer(name=name, title="Marx: Parliament, live and fact-checked", instructions=INSTRUCTIONS,
                    version="1.0.0", log_level="WARNING")
    root.handlers[:], root.level = handlers, level      # the SDK calls logging.basicConfig: keep the host's logging

    async def call(fn: str, *args, **kwargs) -> Any:
        try:
            return await backend.call(fn, *args, **kwargs)
        except BackendError as e:
            raise ToolError(str(e)) from None

    async def resource_call(fn: str, *args) -> Any:
        try:
            return await backend.call(fn, *args)
        except BackendError as e:
            raise ResourceNotFoundError(str(e)) from None

    async def sitting_ref(sitting: str) -> dict:
        d = await call("sitting_detail", sitting)
        return {k: d.get(k) for k in ("id", "title", "house", "date", "url")}

    @mcp.tool(annotations=READ)
    async def sittings(since: Annotated[str | None, Field(description="ISO date, inclusive")] = None,
                       until: Annotated[str | None, Field(description="ISO date, inclusive")] = None,
                       house: Annotated[str | None, Field(description="e.g. 'Commons'")] = None) -> dict[str, Any]:
        """List the sittings Marx has (newest first) with their ids, official event links and how much was analysed."""
        items = await call("sittings", since, until, house)
        return {"total": len(items), "items": items}

    @mcp.tool(annotations=READ)
    async def transcript(sitting: SITTING, speaker: SPEAKER = None,
                         contains: Annotated[str | None, Field(description="Only speeches containing this text")] = None,
                         offset: Annotated[int, Field(ge=0)] = 0,
                         limit: Annotated[int, Field(ge=1, le=200)] = 40) -> dict[str, Any]:
        """The transcript speech by speech (chair included), each with speaker, UK time and its official clip."""
        items = await call("turns", sitting, speaker=speaker, q=contains)
        return {"sitting": await sitting_ref(sitting), **_cut(items, limit, offset)}

    @mcp.tool(annotations=READ)
    async def dodges(sitting: SITTING,
                     speaker: Annotated[str | None, Field(description="Optional: who failed to answer, e.g. 'Burnham'")]
                     = None) -> dict[str, Any]:
        """Questions that were not answered or only partly answered, with the CLARITY evasion type (General,
        Dodging, Deflection, Declining…), why, and the question and answer quotes with clips."""
        items = await call("dodges", sitting, speaker=speaker)
        return {"sitting": await sitting_ref(sitting), "total": len(items), "items": items}

    @mcp.tool(annotations=READ)
    async def verdicts(sitting: SITTING,
                       verdict: Annotated[str | None, Field(description="Comma-separated filter: supported, "
                                                            "contradicted, misleading, context, unverified, checking")] = None,
                       speaker: SPEAKER = None,
                       limit: Annotated[int, Field(ge=1, le=200)] = 50) -> dict[str, Any]:
        """Fact-checked claims by verdict, with the conclusion, confidence, sources and corrections."""
        items = await call("claims", sitting, verdict=verdict, speaker=speaker, checkable_only=True)
        return {"sitting": await sitting_ref(sitting), **_cut(items, limit)}

    @mcp.tool(annotations=READ)
    async def positions(sitting: SITTING) -> dict[str, Any]:
        """Each speaker's latest stance on the question before the House, with the reason and a quote."""
        items = await call("positions", sitting)
        return {"sitting": await sitting_ref(sitting), "total": len(items), "items": items}

    @mcp.tool(annotations=READ)
    async def commitments(sitting: SITTING, speaker: SPEAKER = None) -> dict[str, Any]:
        """Promises made in the sitting: what, by when, how firm, with the quote and clip."""
        items = await call("commitments", sitting, speaker=speaker)
        return {"sitting": await sitting_ref(sitting), "total": len(items), "items": items}

    @mcp.tool(annotations=READ)
    async def scoreboard(sitting: SITTING) -> dict[str, Any]:
        """Per speaker: talk time, speeches, claims by verdict, questions answered or dodged, promises, interruptions."""
        items = await call("scoreboard", sitting)
        return {"sitting": await sitting_ref(sitting), "total": len(items), "items": items}

    @mcp.tool(annotations=READ)
    async def briefing(sitting: SITTING) -> dict[str, Any]:
        """The end-of-sitting briefing: headline, summary, each side's case, unanswered questions, flagged claims,
        promises, key quotes and clips."""
        return await call("briefing", sitting)

    @mcp.tool(annotations=READ)
    async def speaker_profile(sitting: SITTING,
                              speaker: Annotated[str, Field(description="Name or part of it, e.g. 'Badenoch'")]
                              ) -> dict[str, Any]:
        """One speaker in a sitting: profile, speeches, claims and verdicts, dodges, promises, stance and scoreboard row."""
        return await call("speaker_profile", sitting, speaker)

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def search(query: Annotated[str, Field(description="Words or a question to look for across sittings")],
                     sitting: Annotated[str | None, Field(description="Only this sitting")] = None,
                     speaker: SPEAKER = None,
                     limit: Annotated[int, Field(ge=1, le=50)] = 20) -> dict[str, Any]:
        """Search everything said across sittings (proxy to the server's search, /live/search)."""
        try:
            return await backend.search({"q": query, "session": sitting, "speaker": speaker, "limit": limit})
        except BackendError as e:
            raise ToolError(str(e)) from None

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
    async def alerts_create(description: Annotated[str, Field(description="What to be alerted about, in plain words, "
                                                              "e.g. 'the PM dodges a question on welfare'")],
                            sitting: Annotated[str | None, Field(description="Only this sitting")] = None,
                            speaker: SPEAKER = None,
                            webhook_url: Annotated[str | None, Field(description="Optional https URL to notify")] = None
                            ) -> dict[str, Any]:
        """Create an alert from a plain sentence: the alerts service drafts the rule (/alerts/propose), then saves it."""
        body = {"description": description, "session": sitting, "speaker": speaker, "webhook_url": webhook_url}
        try:
            return await backend.alerts_create({k: v for k, v in body.items() if v is not None})
        except BackendError as e:
            raise ToolError(str(e)) from None

    # -- resources ------------------------------------------------------------------------------
    @mcp.resource("marx://sittings", name="sittings", mime_type="application/json",
                  description="Every sitting Marx has, newest first")
    async def sittings_resource() -> str:
        return json.dumps(await call("sittings"), ensure_ascii=False)

    @mcp.resource("marx://sittings/{sitting_id}", name="sitting", mime_type="application/json",
                  description="One sitting: title, date, official link, counts and chapters")
    async def sitting_resource(sitting_id: str) -> str:
        return json.dumps(await resource_call("sitting_detail", sitting_id), ensure_ascii=False)

    @mcp.resource("marx://sittings/{sitting_id}/transcript", name="transcript", mime_type="text/markdown",
                  description="The sitting's transcript as Markdown, one paragraph per speech, with clip links")
    async def transcript_resource(sitting_id: str) -> str:
        d = await resource_call("sitting_detail", sitting_id)
        lines = [f"# {d['title']}, {d['house']}, {d['date']}", ""]
        if d.get("url"):
            lines += [f"Official video: {d['url']}", ""]
        for t in await call("turns", sitting_id):
            c = t["cite"]
            who = c["speaker"]["name"] if c.get("speaker") else "Unknown"
            link = f" ([clip]({c['clip_url']}))" if c.get("clip_url") else ""
            lines += [f"**{c['time_uk']} {who}**{link}: {t['text']}", ""]
        return "\n".join(lines)

    return mcp
