"""Send turns one by one into a file, the way a live transcription would.

    uv run --no-sync python -m despatch.graph.feed --to _local/turns_live.jsonl \\
        --from fixtures/turns_pmqs_2026-11-18.jsonl --interval 2

Each turn is appended as one JSON line and flushed, then the sender waits `--interval`
seconds (or the turns' own audio gaps divided by `--speed`). Options exercise the live
edge cases: `--split-lines` writes each line in two halves (a reader must not parse half a
line), `--duplicate N` re-sends every Nth turn unchanged, `--correct N` re-sends every Nth
turn as `pass: 2` with changed text, `--garbage N` writes a malformed line every N turns.
`--format alonso` wraps turns like Alonso's live service (`{"type":"closed","turn":...}`).
Use with `python -m despatch.graph.live --follow <same file>`.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m despatch.graph.feed")
    ap.add_argument("--from", dest="src", default="fixtures/turns_pmqs_2026-11-18.jsonl")
    ap.add_argument("--to", dest="dst", required=True)
    ap.add_argument("--interval", type=float, default=None, help="fixed seconds between turns")
    ap.add_argument("--speed", type=float, default=10.0, help="else: audio gap / speed")
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--split-lines", action="store_true")
    ap.add_argument("--duplicate", type=int, default=0)
    ap.add_argument("--correct", type=int, default=0)
    ap.add_argument("--garbage", type=int, default=0)
    ap.add_argument("--format", choices=["turn", "alonso"], default="turn")
    a = ap.parse_args()
    turns = [json.loads(l) for l in Path(a.src).read_text().splitlines() if l.strip()]
    turns.sort(key=lambda t: t.get("t_start", 0.0))
    turns = turns[a.start:] if not a.limit else turns[a.start:a.start + a.limit]
    out = Path(a.dst)
    out.parent.mkdir(parents=True, exist_ok=True)

    def write(obj: dict | str) -> None:
        line = obj if isinstance(obj, str) else json.dumps(
            {"type": "closed", "turn": obj, "reason": "Speaker handover"} if a.format == "alonso" else obj,
            ensure_ascii=False)
        with out.open("a", encoding="utf-8") as f:
            if a.split_lines and len(line) > 20:
                f.write(line[: len(line) // 2]); f.flush(); time.sleep(0.25)
                f.write(line[len(line) // 2:])
            else:
                f.write(line)
            f.write("\n"); f.flush()

    prev = None
    for i, t in enumerate(turns, 1):
        if prev is not None:
            gap = a.interval if a.interval is not None else max(0.0, (t["t_start"] - prev["t_start"]) / a.speed)
            time.sleep(gap)
        write(t)
        print(f"{time.strftime('%H:%M:%S')} sent {t['id']} {t.get('speaker', '?')[:24]:24} "
              f"{len(t.get('text', '').split()):4} words", flush=True)
        if a.duplicate and i % a.duplicate == 0:
            write(t); print(f"         duplicate {t['id']}", flush=True)
        if a.correct and i % a.correct == 0:
            fixed = dict(t, text=t["text"] + " (corrected transcript)", **{"pass": 2})
            time.sleep(0.5); write(fixed); print(f"         pass 2 correction {t['id']}", flush=True)
        if a.garbage and i % a.garbage == 0:
            write('{"type": "turn", "id": broken'); print("         malformed line", flush=True)
        prev = t
    print(f"done: {len(turns)} turns sent to {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
