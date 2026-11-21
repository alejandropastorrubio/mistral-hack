"""Watch the graph being built live, chunk by chunk, in the terminal.

    uv run --no-sync python -m despatch.graph.live_demo                  # synthetic turns, scripted extractor
    uv run --no-sync python -m despatch.graph.live_demo --provider mistral \\
        --in fixtures/turns_pmqs_2026-11-18.jsonl --inputs chunks       # real PMQs turns, real model
    uv run --no-sync python -m despatch.graph.live_demo --provider mistral \\
        --in /tmp/claims.jsonl --inputs claims                          # Block 2 claims

Events are fed one at a time, spaced by their audio time (`t_start` / `t_audio`)
divided by `--speed`, exactly as the hub would deliver them. Every emitted
`graph.patch` is printed as the change it makes: new topic, new subtopic, new MP
card, card updated (new bullets), card moved or removed.

Without `--provider mistral` the default run uses the synthetic e2e fixture with the
scripted test extractor, so topics and subtopics appear as a model would create them.
That shows the live mechanics only; it is not a language-understanding result.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from .engine import LiveGraph
from .summarizers import FallbackSummarizer

HERE = Path(__file__).resolve().parent


def _printer(t0: float):
    shown: dict[str, dict] = {}

    def on_patch(p: dict) -> None:
        clock = f"[{time.monotonic() - t0:6.1f}s | audio {p['t_audio']:7.1f}s]"
        for nid in p["remove_nodes"]:
            n = shown.pop(nid, {})
            if n.get("kind") == "mp":
                print(f"{clock} - card removed: {n['label']} from {n['subtopic_id']}")
            elif n:
                print(f"{clock} - {n['kind']} removed: {n['label']}")
        for n in p["add_nodes"]:
            shown[n["id"]] = n
            if n["kind"] == "topic":
                print(f"{clock} + NEW TOPIC     {n['label']}")
            elif n["kind"] == "subtopic":
                print(f"{clock} + NEW SUBTOPIC  {shown.get(n['parent'], {}).get('label', '?')} › {n['label']}")
            else:
                print(f"{clock} + NEW CARD      {n['label']} ({n['party'] or 'party unknown'}) "
                      f"on {shown.get(n['parent'], {}).get('label', '?')}")
                for b in n["bullets"]:
                    print(f"{' ' * len(clock)}     • {b['text']}")
        for n in p["update_nodes"]:
            before = shown.get(n["id"], {})
            shown[n["id"]] = n
            if n["kind"] == "mp" and before.get("bullets") != n["bullets"]:
                print(f"{clock} ~ CARD UPDATED  {n['label']} on {shown.get(n['parent'], {}).get('label', '?')} "
                      f"({n['statement_count']} statement(s), {n['summary_status']})")
                for b in n["bullets"]:
                    print(f"{' ' * len(clock)}     • {b['text']}")
        sys.stdout.flush()

    return on_patch


async def run(args) -> None:
    if args.provider == "mistral":
        from .extraction import MistralExtractor
        from .summarizers import MistralSummarizer
        summarizer, extractor = MistralSummarizer(), MistralExtractor()
        note = f"real model ({summarizer.model})"
    elif args.provider == "fallback":
        summarizer, extractor, note = FallbackSummarizer(), None, "no model (fallback)"
    else:
        from .e2e import ScriptedExtractor
        summarizer, extractor = FallbackSummarizer(), ScriptedExtractor()
        note = "scripted test extractor (live mechanics only, not language understanding)"
    path = Path(args.input or HERE / "demo" / "e2e_synthetic_turns.jsonl")
    events = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    kinds = ("turn", "chunk") if args.inputs == "chunks" else ("claim", "claim.retract")
    events = [e for e in events if e.get("type") in kinds]
    when = lambda e: e.get("t_start", e.get("t_audio", 0.0)) or 0.0
    print(f"Replaying {len(events)} {args.inputs} from {path.name} at {args.speed:g}x — {note}\n")
    t0 = time.monotonic()
    g = LiveGraph(summarizer, extractor=extractor, on_patch=_printer(t0), log=lambda m: None)
    start_audio = when(events[0]) if events else 0.0
    for e in events:
        e = {k: v for k, v in e.items() if k != "e2e_step"}
        delay = (when(e) - start_audio) / args.speed - (time.monotonic() - t0)
        if delay > 0:
            await asyncio.sleep(delay)   # background extraction keeps running meanwhile
        await g.ingest(e)
    await g.drain(timeout=args.drain_timeout)
    await g.close()
    sessions = g.sessions()
    for sid in sessions:
        snap = g.snapshot(sid)
        kinds_count = {k: sum(n["kind"] == k for n in snap["nodes"]) for k in ("topic", "subtopic", "mp")}
        print(f"\nFinal graph ({sid}): {kinds_count['topic']} topics, {kinds_count['subtopic']} subtopics, "
              f"{kinds_count['mp']} MP cards. Pipeline: {snap['pipeline']['stats']}")


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="python -m despatch.graph.live_demo")
    ap.add_argument("--in", dest="input", default=None)
    ap.add_argument("--inputs", choices=["chunks", "claims"], default="chunks")
    ap.add_argument("--provider", choices=["scripted", "fallback", "mistral"], default="scripted")
    ap.add_argument("--speed", type=float, default=20.0, help="audio seconds per real second")
    ap.add_argument("--drain-timeout", type=float, default=300.0)
    asyncio.run(run(ap.parse_args()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
