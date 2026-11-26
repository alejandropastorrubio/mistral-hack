"""Memory across sittings from the command line (for measuring on real logs).

    uv run --no-sync python -m despatch.memory --log _local/live/hub-8097.sqlite3 --log _local/live/hub-8080.sqlite3 stats
    ... search "men's health" --speaker andyburnham
    ... ask "Which questions were dodged?" [--session 2026-11-18-pmqs]
    ... profile andyburnham | evasion | said-before <session> | record <session> <claim id>

Logs are read from a private copy (never written). The index and caches go under _local/memory/.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from dotenv import load_dotenv

from despatch.live.sessions import ROOT

from . import chat, consistency, people
from .embed import Embedder
from .index import Filters, SqliteIndex
from .parliament import Parliament
from .service import Memory
from .sources import LogSource


def main() -> None:
    load_dotenv(ROOT / ".env")
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--log", action="append", default=[], help="hub log (.sqlite3 or .jsonl); repeat for several")
    p.add_argument("--index", default=str(ROOT / "_local/memory/index-cli.sqlite3"))
    p.add_argument("--no-embed", action="store_true", help="full text only: no mistral-embed calls")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats")
    s = sub.add_parser("search")
    s.add_argument("q", nargs="?", default="")
    for name in ("speaker", "topic", "verdict", "kind", "session", "from", "to", "evasion", "commitment"):
        s.add_argument(f"--{name}")
    s.add_argument("--limit", type=int, default=8)
    a = sub.add_parser("ask")
    a.add_argument("question")
    a.add_argument("--session")
    a.add_argument("--speaker")
    a.add_argument("--chapter")
    pr = sub.add_parser("profile")
    pr.add_argument("speaker")
    sub.add_parser("evasion")
    sb = sub.add_parser("said-before")
    sb.add_argument("session")
    rc = sub.add_parser("record")
    rc.add_argument("session")
    rc.add_argument("claim")
    args = p.parse_args()

    logs = [Path(x) if Path(x).is_absolute() else ROOT / x for x in args.log] or sorted((ROOT / "_local/live").glob("hub-*.sqlite3"))
    t0 = time.monotonic()
    memory = Memory([LogSource(logs)], SqliteIndex(Path(args.index)),
                    None if args.no_embed else Embedder(ROOT / "_local/memory/embeddings.sqlite3"),
                    embed_in_background=False)
    memory.refresh(force=True)
    built = time.monotonic() - t0
    parliament = Parliament(ROOT / "_local/memory/parliament")

    async def run():
        if memory.embedder and args.cmd != "stats":
            sent = await memory.embed_pending()
            if sent:
                print(f"# embedded {sent} documents ({memory.embedder.tokens} tokens, ${memory.embedder.cost_usd():.4f})")
        if args.cmd == "stats":
            out = {**memory.index.stats(), "index_seconds": round(built, 2), "logs": [str(x) for x in logs],
                   "sittings_list": memory.index.sittings()}
            if memory.embedder:
                sent = await memory.embed_pending()
                out["embedded_now"] = sent
                out["embedding_tokens"] = memory.embedder.tokens
                out["embedding_cost_usd"] = round(memory.embedder.cost_usd(), 5)
            return out
        if args.cmd == "search":
            f = Filters.from_params({k: v for k, v in vars(args).items() if k in (
                "speaker", "topic", "verdict", "kind", "session", "from", "to", "evasion", "commitment") and v})
            t = time.monotonic()
            res = await memory.search(args.q, f, limit=args.limit, semantic=memory.embedder is not None)
            res["seconds"] = round(time.monotonic() - t, 3)
            res["results"] = [{k: r[k] for k in ("date", "session", "kind", "speaker", "t", "verdict", "quality", "link")}
                              | {"snippet": "".join(("[" + x["text"] + "]") if x["hit"] else x["text"] for x in r["snippet"])}
                              for r in res["results"]]
            return res
        if args.cmd == "ask":
            kind = "chapter" if args.chapter else "speaker" if args.speaker else "session" if args.session else "all"
            return await chat.ask(memory, args.question, chat.Scope(kind, args.session, args.chapter, args.speaker))
        if args.cmd == "profile":
            out = await people.profile(memory, args.speaker, parliament)
            if out:
                for s in out["sittings"]:
                    s["speeches"] = len(s["speeches"])
            return out
        if args.cmd == "evasion":
            board = people.evasion_board(memory.index)
            for row in board["people"] + board["departments"]:
                row["series"] = len(row["series"])
            return board
        if args.cmd == "said-before":
            return consistency.said_before(memory, args.session)
        if args.cmd == "record":
            return await consistency.record(memory, args.session, args.claim, parliament,
                                            cache_dir=ROOT / "_local/memory/consistency")

    print(json.dumps(asyncio.run(run()), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
