"""Stream a recording into the live server without a browser (tests, or a headless audio source).

    uv run python -m despatch.live.push_audio --from 455 --to 720
    uv run python -m despatch.live.push_audio --from 455 --to 720 --record _local/live/run.jsonl

Sends the audio at real speed, exactly as the dashboard does, so every latency is real.
With --record it also saves every hub event it sees (for checking a run afterwards).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import time
from pathlib import Path

import httpx
import websockets

from .server import RATE, ffmpeg
from .sessions import DEFAULT, all_sessions

FRAME = RATE // 10 * 2   # 100 ms of 16-bit mono


async def record(url: str, session: str, out: Path, stop: asyncio.Event):
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream("GET", f"{url}/live/stream", params={"session": session}) as res:
            with out.open("w") as fh:
                async for line in res.aiter_lines():
                    if stop.is_set():
                        return
                    if line.startswith("data: "):
                        event = json.loads(line[6:])
                        event["_wall"] = round(time.time() - t0, 2)
                        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
                        fh.flush()


async def push(url: str, session: str, start: float, end: float, speed: float):
    cfg = all_sessions()[session]
    pcm = subprocess.check_output([ffmpeg(), "-loglevel", "error", "-ss", str(start), "-i", str(cfg.video_path),
                                   "-t", str(end - start), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"])
    ws_url = url.replace("http", "ws", 1) + "/live/audio"
    async with websockets.connect(ws_url, origin=url, max_size=None) as ws:
        await ws.send(json.dumps({"session": session, "offset": start}))
        msg = json.loads(await ws.recv())
        if msg.get("type") != "ready":
            raise SystemExit(f"server said: {msg}")
        t0 = time.perf_counter()
        for i in range(0, len(pcm), FRAME):
            await ws.send(pcm[i:i + FRAME])
            wait = t0 + (i // FRAME + 1) * 0.1 / speed - time.perf_counter()
            if wait > 0:
                await asyncio.sleep(wait)
        await ws.send("ended")
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), 120))
            if msg.get("type") == "error":
                raise RuntimeError("The live backend could not complete the audio stream")
            if msg.get("type") == "done":
                break


async def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--session", default=DEFAULT)
    p.add_argument("--from", dest="start", type=float, default=0)
    p.add_argument("--to", dest="end", type=float, default=300)
    p.add_argument("--speed", type=float, default=1.0)
    p.add_argument("--record", type=Path)
    p.add_argument("--linger", type=float, default=45, help="seconds to keep recording after the audio ends")
    args = p.parse_args()
    stop = asyncio.Event()
    rec = asyncio.create_task(record(args.url, args.session, args.record, stop)) if args.record else None
    await asyncio.sleep(0.5)
    await push(args.url, args.session, args.start, args.end, args.speed)
    if rec:
        await asyncio.sleep(args.linger)
        stop.set()
        rec.cancel()


if __name__ == "__main__":
    asyncio.run(main())
