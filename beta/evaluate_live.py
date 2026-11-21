"""Replay the full recording through the running demo and score the annotated exchange."""
import argparse
import asyncio
import json
import re
from difflib import SequenceMatcher
from pathlib import Path

from websockets.asyncio.client import connect

from live import RATE, VIDEO
from playback import SPEAKERS


async def replay(speed, output, start, end):
    url = "ws://127.0.0.1:8877/stream"
    async with connect(url, origin="http://127.0.0.1:8877", ping_timeout=None) as ws:
        await ws.send(json.dumps({"offset": start}))
        assert json.loads(await ws.recv())["type"] == "ready"
        proc = await asyncio.create_subprocess_exec("ffmpeg", "-loglevel", "error", "-ss", str(start), "-i", str(VIDEO), "-t", str(end-start),
            "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-", stdout=asyncio.subprocess.PIPE)

        async def send():
            while frame := await proc.stdout.read(3200):
                await ws.send(frame)
                await asyncio.sleep(len(frame)/(2*RATE*speed))
            if await proc.wait():
                raise RuntimeError("Audio decode failed")
            await ws.send("ended" if end == 3600 else "finish")

        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(send())
                with output.open("w") as log:
                    async for raw in ws:
                        event = json.loads(raw)
                        if event["type"] != "caption":
                            print(raw, file=log, flush=True)
                        if event["type"] == "error":
                            raise RuntimeError(event["message"])
                        if event["type"] == "done":
                            return
                    raise RuntimeError("Stream closed without completion")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()


async def replay_all(speed, output):
    # Window boundaries avoid the ten reference turns. Results are never joined across windows.
    boundaries = [0, 472, 1040, 1350, 1800, 2250, 2700, 3150, 3600]
    limit = asyncio.Semaphore(3)
    async def run_window(start, end):
        path = output.with_suffix(f".{start}-{end}.jsonl")
        async with limit:
            for attempt in range(3):
                try:
                    await replay(speed / (attempt+1), path, start, end)
                    print(f"Finished {start}–{end}s", flush=True)
                    return path
                except Exception:
                    if attempt == 2:
                        raise
                    print(f"Retrying {start}–{end}s at lower speed", flush=True)
    windows = await asyncio.gather(*(run_window(a,b) for a,b in zip(boundaries,boundaries[1:])))
    merge_windows(windows, output)


def merge_windows(windows, output):
    with output.open("w") as merged:
        for path in windows:
            window = path.suffixes[-2].lstrip(".")
            for line in path.read_text().splitlines():
                event = json.loads(line)
                print(json.dumps(dict(event, window=window), ensure_ascii=False), file=merged)


def words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def score(output):
    events = [json.loads(line) for line in output.read_text().splitlines()]
    turns = [dict(e["turn"], window=e.get("window", "")) for e in events if e["type"] == "closed"]
    print(f"{len(turns)} turns across recording; {sum(e['type']=='failed' for e in events)} analysis errors")
    # Reference turns selected from the saved ASR using the Hansard speaker order.
    # Exclude the recording's truncated opening and ending speeches.
    spans = [(212.7, 222.1, "Mr Speaker"), (223.5, 465.1, "Theresa May"),
             *SPEAKERS, (678.5, 1005.5, "Theresa May"),
             (1008.8, 1038.9, "Ian Blackford"), (1041.2, 1211.3, "Theresa May")]
    segments = json.loads((Path(__file__).resolve().parents[1] /
                          "hansard-uk/viewer-brexit/asr.json").read_text())["segments"]
    passed = 0
    text_passed = 0
    for start, end, speaker in spans:
        expected = words(" ".join(s["text"] for s in segments if start <= s["t"] <= end))
        def coverage(t):
            observed = words(t["text"])
            hits = sum(b.size for b in SequenceMatcher(None, expected, observed, autojunk=False).get_matching_blocks())
            return hits/len(expected), hits/max(1,len(observed))
        best = max(turns, key=lambda t: min(coverage(t)))
        recall, precision = coverage(best)
        complete = min(recall, precision) >= 0.8
        text_passed += complete
        passed += speaker == best["speaker"] and complete
        print(f"{speaker} → {best['speaker']}: {recall:.0%} reference coverage, "
              f"{precision:.0%} output coverage, {best['window']}s/{best['id']}")
    print(f"{text_passed}/{len(spans)} met the text coverage threshold.")
    print(f"{passed}/{len(spans)} have a matching speaker and at least 80% word coverage in both directions.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--speed", type=float, default=1)
    p.add_argument("--output", type=Path, default=VIDEO.parent/"live-evaluation.jsonl")
    p.add_argument("--score-only", action="store_true")
    args = p.parse_args()
    if not args.score_only:
        asyncio.run(replay_all(args.speed, args.output))
    score(args.output)
