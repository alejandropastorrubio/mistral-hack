"""Live graph worker.

Offline (JSONL of Block 2 `claim` events, the default input):
    uv run --no-sync python -m despatch.graph --in fixtures/claims_example.jsonl --snapshot snap.json
Offline fallback: split per-person turns here instead of using Block 2:
    uv run --no-sync python -m despatch.graph --inputs chunks --in fixtures/turns_pmqs_2026-11-18.jsonl
Hub (once Block 4's hub is running):
    uv run --no-sync python -m despatch.graph --hub http://localhost:8000

stdout carries only `graph.patch` JSON lines, in emission order; diagnostics go to stderr.
With --inputs claims (default) `claim` / `claim.retract` lines drive the graph; with
--inputs chunks, `turn` / `chunk` lines do. `check` lines are stored only; other types are ignored.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys

from dotenv import load_dotenv
from pydantic import ValidationError

from .engine import LiveGraph
from .extraction import FallbackExtractor, MistralExtractor
from .summarizers import FallbackSummarizer, MistralSummarizer

INPUT_TYPES = {"claims": ("claim", "claim.retract"), "chunks": ("turn", "chunk")}


def _log(msg: str) -> None:
    print(f"[graph] {msg}", file=sys.stderr, flush=True)


def _providers(choice: str):
    """(summarizer, extractor) for the chosen provider."""
    if choice == "fallback":
        _log("provider: fallback (no model)")
        return FallbackSummarizer(), FallbackExtractor()
    if choice == "auto" and not os.getenv("MISTRAL_API_KEY"):
        _log("MISTRAL_API_KEY not set: using the no-model fallback (chunks go to 'Unsorted "
             "speech' as verbatim excerpts; claims go to 'General discussion')")
        return FallbackSummarizer(), FallbackExtractor()
    try:
        s, e = MistralSummarizer(), MistralExtractor()
    except Exception as exc:
        if choice == "mistral":
            raise
        _log(f"Mistral provider unavailable ({type(exc).__name__}: {exc}); using fallback")
        return FallbackSummarizer(), FallbackExtractor()
    _log(f"provider: mistral ({s.model})")
    return s, e


async def _offline(args) -> int:
    out = sys.stdout if args.out is None else open(args.out, "w", encoding="utf-8")
    count = {"patches": 0}

    def write(patch: dict) -> None:
        out.write(json.dumps(patch, ensure_ascii=False) + "\n")
        out.flush()
        count["patches"] += 1

    summarizer, extractor = _providers(args.provider)
    engine = LiveGraph(summarizer, extractor=extractor, timeout=args.timeout, log=_log, on_patch=write)
    accepted = INPUT_TYPES[args.inputs] + ("check",)
    src = sys.stdin if args.input == "-" else open(args.input, encoding="utf-8")
    loop = asyncio.get_running_loop()
    n_events = 0
    skipped: dict[str, int] = {}
    try:
        lineno = 0
        while True:
            # Read in a thread so background refinement keeps running while we wait for input.
            line = await loop.run_in_executor(None, src.readline)
            if not line:
                break
            lineno += 1
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                _log(f"line {lineno}: not JSON ({exc}); skipped")
                continue
            if not isinstance(event, dict) or event.get("type") not in accepted:
                if isinstance(event, dict):
                    skipped[str(event.get("type"))] = skipped.get(str(event.get("type")), 0) + 1
                continue
            try:
                await engine.ingest(event)
            except ValidationError as exc:
                _log(f"line {lineno}: invalid {event.get('type')} {event.get('id')!r}: "
                     + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
                continue
            except ValueError as exc:
                _log(f"line {lineno}: {exc}; skipped")
                continue
            n_events += event.get("type") != "check"
        if engine.pending_jobs():
            _log(f"input finished; waiting for {engine.pending_jobs()} refinement job(s)")
        if not await engine.drain(timeout=args.drain_timeout):
            _log("drain timed out; cancelling the remaining jobs (cards keep their fallback)")
    finally:
        await engine.close()
        if src is not sys.stdin:
            src.close()
    if args.snapshot:
        snaps = [engine.snapshot(sid) for sid in engine.sessions()]
        with open(args.snapshot, "w", encoding="utf-8") as f:
            json.dump(snaps[0] if len(snaps) == 1 else snaps, f, ensure_ascii=False, indent=2)
        _log(f"snapshot written to {args.snapshot}")
    if out is not sys.stdout:
        out.close()
    _log(f"{n_events} {args.inputs} -> {count['patches']} patches")
    for sid in engine.sessions():
        rep = engine.salience_report(sid)
        _log(f"salience {sid}: {rep['counts']} (stage B: {rep['stage_b']})")
    other = next((k for k, v in INPUT_TYPES.items() if k != args.inputs and set(v) & set(skipped)), None)
    if n_events == 0 and other:
        _log(f"note: the input held {sum(skipped.values())} {'/'.join(sorted(skipped))} event(s); "
             f"did you mean --inputs {other}?")
    return 0


async def _hub(args) -> int:
    from .hub import run_hub

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    summarizer, extractor = _providers(args.provider)
    await run_hub(lambda sink: LiveGraph(summarizer, extractor=extractor, timeout=args.timeout,
                                         log=_log, on_patch=sink),
                  args.hub, stop, _log, INPUT_TYPES[args.inputs])
    return 0


def main() -> int:
    load_dotenv()
    p = argparse.ArgumentParser(prog="python -m despatch.graph", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--in", dest="input", default="-", help="events JSONL file, or - for stdin")
    p.add_argument("--out", default=None, help="write patches here instead of stdout")
    p.add_argument("--snapshot", default=None, help="write the final snapshot JSON here")
    p.add_argument("--inputs", choices=sorted(INPUT_TYPES), default="claims",
                   help="which events drive the graph: Block 2 claims (default) or raw turns")
    p.add_argument("--provider", choices=["auto", "mistral", "fallback"], default="auto")
    p.add_argument("--timeout", type=float, default=30.0, help="seconds per model call")
    p.add_argument("--drain-timeout", type=float, default=300.0,
                   help="offline: max seconds to wait for refinement after the input ends")
    p.add_argument("--hub", nargs="?", const=os.getenv("DESPATCH_HUB_URL", "http://localhost:8000"),
                   default=None, help="run against the hub (default URL: $DESPATCH_HUB_URL)")
    args = p.parse_args()
    return asyncio.run(_hub(args) if args.hub else _offline(args))


if __name__ == "__main__":
    sys.exit(main())
