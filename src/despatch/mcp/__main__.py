"""`python -m despatch.mcp`: the Marx MCP server over stdio.

By default it asks a running Marx server (MARX_API_URL, else http://127.0.0.1:$DESPATCH_PORT or 8080)
with MARX_API_KEY. `--events FILE.jsonl` serves a saved event log offline instead (no server, no key).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m despatch.mcp", description=__doc__.splitlines()[0])
    parser.add_argument("--events", type=Path, help="serve this hub event log (.jsonl) offline")
    parser.add_argument("--url", default=os.getenv("MARX_API_URL")
                        or f"http://127.0.0.1:{os.getenv('DESPATCH_PORT', '8080')}", help="Marx server base URL")
    args = parser.parse_args()

    from .server import build_server
    if args.events:
        from despatch.api.service import MarxData
        from despatch.hub.store import Hub

        from .backend import LocalBackend
        hub = Hub()                                   # in memory: the file is only read
        events = [json.loads(line) for line in args.events.read_text().splitlines() if line.strip()]
        hub.publish(events)
        backend = LocalBackend(MarxData(hub), live_base=args.url)
    else:
        from .backend import HttpBackend
        backend = HttpBackend(args.url, os.getenv("MARX_API_KEY"))
    print(f"marx mcp: stdio, data from {args.events or args.url}", file=sys.stderr)
    build_server(backend).run("stdio")


if __name__ == "__main__":
    main()
