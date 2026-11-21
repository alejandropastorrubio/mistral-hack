"""Arranca el hub de eventos.

    uv run python -m despatch.hub                      # http://127.0.0.1:8000
    uv run python -m despatch.hub --log _local/hub/events.jsonl   # sobrevive a reinicios
    uv run python -m despatch.hub --host 0.0.0.0       # para que entren otros portátiles
"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import create_app
from .store import Hub


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m despatch.hub")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--log", type=Path, default=None,
                   help="JSONL donde se guardan los eventos; si existe, se recargan al arrancar")
    args = p.parse_args()
    hub = Hub(args.log)
    print(f"hub en http://{args.host}:{args.port} · {hub.seq} eventos cargados", flush=True)
    # Los streams SSE no terminan solos: sin límite, Ctrl+C esperaría a que se desconecten.
    uvicorn.run(create_app(hub), host=args.host, port=args.port, log_level="warning",
                timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
