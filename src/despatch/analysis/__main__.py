"""Corre el bloque 2 sobre un JSONL de turnos, o en directo conectado al hub.

    uv run python -m despatch.analysis fixtures/turns_pmqs_2026-11-18.jsonl --from 380 --to 560
    uv run python -m despatch.analysis --hub [URL]

Con fichero, la salida es .jsonl (un evento por línea, como los fixtures) o .json (un
array). Son claims y, si el fichero trae dos pasadas de un turno y la segunda tiene menos
ideas, claim.retract. Con --hub escucha `turn` y publica `claim` / `claim.retract`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import time
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from .analyzer import analyse_turns, should_analyse
from .llm import DEFAULT_MODEL, DEFAULT_REASONING
from .models import Claim, ClaimRetract
from .worker import run as run_worker


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m despatch.analysis")
    p.add_argument("turns", type=Path, nargs="?", help="JSONL con eventos turn (sin --hub)")
    p.add_argument("--hub", nargs="?", const=os.getenv("DESPATCH_HUB_URL", "http://127.0.0.1:8000"),
                   default=None, help="escuchar turn del hub y publicar claims (URL opcional)")
    p.add_argument("--no-backfill", action="store_true",
                   help="con --hub, no analizar los turnos que ya estaban en el hub sin claims")
    p.add_argument("--from", dest="t_from", type=float, default=None, help="segundo inicial (t_start)")
    p.add_argument("--to", dest="t_to", type=float, default=None, help="segundo final (t_start)")
    p.add_argument("-o", "--out", type=Path, default=None, help=".jsonl o .json (por defecto _local/analysis/)")
    p.add_argument("--model", default=None, help="modelo Mistral (por defecto según idioma)")
    p.add_argument("--backend", choices=["chat", "agents"], default="chat")
    p.add_argument("--reasoning", default=DEFAULT_REASONING,
                   help="razonamiento de mistral-large-4: none|minimal|low|medium|high")
    p.add_argument("--lang", default=None, help="idioma de argument y explanation (por defecto el de la sesión)")
    p.add_argument("--concurrency", type=int, default=3)
    p.add_argument("--briefing", type=Path, default=None, help="fichero de texto con el briefing de sesión")
    args = p.parse_args()

    load_dotenv(find_dotenv(usecwd=True))
    if args.hub:
        kwargs = dict(model=args.model, backend=args.backend, lang=args.lang, reasoning=args.reasoning)
        if args.briefing:
            kwargs["briefing"] = args.briefing.read_text()
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(run_worker(args.hub, concurrency=args.concurrency,
                                   backfill=not args.no_backfill, **kwargs))
        return
    if args.turns is None:
        p.error("falta el fichero de turnos (o usa --hub)")
    turns = [json.loads(line) for line in args.turns.read_text().splitlines() if line.strip()]
    turns.sort(key=lambda t: t["t_start"])
    if not turns:
        raise SystemExit("El fichero no tiene turnos")
    session = turns[0].get("session", "session")

    in_range = [t for t in turns
                if (args.t_from is None or t["t_start"] >= args.t_from)
                and (args.t_to is None or t["t_start"] <= args.t_to)]
    history = [t for t in turns if in_range and t["t_start"] < in_range[0]["t_start"]]

    todo = sum(should_analyse(t) for t in in_range)
    print(f"{len(in_range)} turnos en rango, {todo} con contenido · {args.model or 'auto'} · backend {args.backend}")

    def on_claims(turn, events, secs):
        n_retract = sum(isinstance(e, ClaimRetract) for e in events)
        if should_analyse(turn) or n_retract:
            extra = f" · {n_retract} retract" if n_retract else ""
            print(f"  {turn['id']} {turn['speaker'][:20]:20} {secs:5.1f}s → "
                  f"{len(events) - n_retract} claims{extra}", flush=True)

    kwargs = dict(model=args.model, backend=args.backend, lang=args.lang, reasoning=args.reasoning)
    if args.briefing:
        kwargs["briefing"] = args.briefing.read_text()

    t0 = time.perf_counter()
    events = asyncio.run(analyse_turns(in_range, session=session, concurrency=args.concurrency,
                                       on_claims=on_claims, history=history, **kwargs))
    elapsed = time.perf_counter() - t0

    out = args.out or Path("_local/analysis") / f"claims_{session}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = [e.model_dump() for e in events]  # claims y, si un turno se repite, claim.retract
    if out.suffix == ".json":
        out.write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    claims = [e for e in events if isinstance(e, Claim)]
    n_ctx = sum(len(c.context) for c in claims)
    n_retract = len(events) - len(claims)
    extra = f" · {n_retract} retract" if n_retract else ""
    print(f"{len(claims)} claims{extra} · {n_ctx} notas de contexto · {elapsed:.1f}s → {out}")


if __name__ == "__main__":
    main()
