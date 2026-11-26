"""Call the Marx MCP server with the official MCP client and print what goes back and forth.

    MARX_API_KEY=marx_… uv run --no-sync python scripts/mcp_demo.py --stdio   # launches python -m despatch.mcp
    MARX_API_KEY=marx_… uv run --no-sync python scripts/mcp_demo.py --http    # http://127.0.0.1:$DESPATCH_PORT/mcp
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

import httpx2
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

SITTING = "2026-11-18-pmqs"
CALLS = [("dodges", {"sitting": SITTING, "speaker": "Burnham"}),
         ("verdicts", {"sitting": SITTING, "verdict": "contradicted,misleading,context"}),
         ("scoreboard", {"sitting": SITTING})]


def short(item: dict) -> dict:
    """Enough of each item to read the transcript: the finding and its citation."""
    cite = item.get("cite") or item.get("answer", {}).get("cite") or {}
    keep = {k: item[k] for k in ("quality_label", "clarity_type", "clarity_label", "why", "point", "verdict",
                                 "verdict_label", "conclusion", "seconds", "speeches", "answers_given") if k in item}
    if "question" in item:
        keep["question"] = item["question"].get("quote") or item["question"].get("summary")
        keep["answer"] = item["answer"].get("quote") or item["answer"].get("summary")
    if "speaker" in item and "cite" in item and "seconds" in item:
        keep["speaker"] = item["speaker"]["name"]
    keep["cite"] = {"sitting": cite.get("sitting", {}).get("id"), "speaker": (cite.get("speaker") or {}).get("name"),
                    "time_uk": cite.get("time_uk"), "clip_url": cite.get("clip_url")}
    return keep


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--stdio", action="store_true")
    p.add_argument("--http", action="store_true")
    p.add_argument("--items", type=int, default=2)
    args = p.parse_args()
    port = os.getenv("DESPATCH_PORT", "8080")
    key = os.environ["MARX_API_KEY"]
    if args.http:
        url = f"http://127.0.0.1:{port}/mcp"
        target = streamable_http_client(url, http_client=httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}))
        print(f"# transport: streamable HTTP {url} (Authorization: Bearer marx_{key.split('_')[1]}_…)")
    else:
        target = StdioServerParameters(command=sys.executable, args=["-m", "despatch.mcp"],
                                       env={**os.environ, "MARX_API_URL": f"http://127.0.0.1:{port}"})
        print(f"# transport: stdio, `{sys.executable} -m despatch.mcp` -> http://127.0.0.1:{port}/api/v1")
    async with Client(target) as c:
        tools = (await c.list_tools()).tools
        print(f"# tools/list -> {len(tools)} tools: {', '.join(t.name for t in tools)}\n")
        for name, arguments in CALLS:
            r = await c.call_tool(name, arguments)
            print(f">>> tools/call {name} {json.dumps(arguments)}")
            if r.is_error:
                print("<<< error:", r.content[0].text, "\n")
                continue
            out = r.structured_content
            shown = {"sitting": out.get("sitting"), "total": out.get("total"),
                     "items (first %d)" % args.items: [short(i) for i in out["items"][:args.items]]}
            print("<<<", json.dumps(shown, indent=1, ensure_ascii=False), "\n")


if __name__ == "__main__":
    asyncio.run(main())
