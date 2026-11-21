"""Replay fixture turns/claims through a temporary hub and measure checks."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import time

import httpx


def read_jsonl(path):
    with open(path, encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--claims", default="fixtures/claims_example.jsonl")
    parser.add_argument("--turns", default="fixtures/turns_pmqs_2026-11-18.jsonl")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--analysis-delay", type=float, default=0.0)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--retriever", choices=["official", "web"], default="official")
    parser.add_argument("--prechecked", default="")
    args = parser.parse_args()
    if args.speed <= 0 or args.analysis_delay < 0 or args.timeout <= 0:
        parser.error("speed and timeout must be positive and analysis delay nonnegative")
    claims = read_jsonl(args.claims)
    turns = {turn["id"]: turn for turn in read_jsonl(args.turns)}
    timeline = []
    for claim in claims:
        turn = turns.get(claim.get("turn_id"))
        if not turn:
            raise ValueError(f"Missing turn for {claim.get('id')}")
        timeline.append((float(turn["t_end"]), 0, turn))
        timeline.append((max(float(turn["t_end"]), float(claim.get("t_audio", 0))) + args.analysis_delay, 1, claim))
    timeline.sort(key=lambda item: (item[0], item[1]))
    base = timeline[0][0]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    hub = await asyncio.create_subprocess_exec(sys.executable, "-m", "uvicorn", "despatch.hub.app:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    worker = None
    arrivals = {}
    observed = {}
    expected = {claim["id"] for claim in claims if claim.get("checkable") is True}
    done = asyncio.Event()
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            for _ in range(100):
                try:
                    response = await client.get(url + "/state", params={"session": "benchmark-ready"})
                    response.raise_for_status()
                    break
                except httpx.HTTPError:
                    await asyncio.sleep(0.1)
            else:
                raise RuntimeError("Hub did not start")
            env = {**os.environ, "DESPATCH_HUB": url, "DESPATCH_RETRIEVER": args.retriever, "DESPATCH_PRECHECKED_FILE": args.prechecked}
            worker = await asyncio.create_subprocess_exec(sys.executable, "-m", "despatch.factcheck.worker", env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)

            async def diagnostics():
                async for line in worker.stderr:
                    message = line.decode(errors="replace").strip()
                    if " timings " in message or "WARNING" in message or "Listening for claims" in message:
                        print("WORKER " + message, flush=True)

            diagnostic_task = asyncio.create_task(diagnostics())

            async def receive():
                async with client.stream("GET", url + "/stream", params={"types": "check"}, timeout=None) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        event = json.loads(line[6:])
                        claim_id = event["claim_id"]
                        latency = time.monotonic() - arrivals[claim_id] if claim_id in arrivals else None
                        observed.setdefault(claim_id, []).append({"latency_seconds": round(latency, 3) if latency is not None else None, "status": event["status"], "summary": event["summary"], "sources": event.get("sources", [])})
                        print(f"CHECK {claim_id} {event['status']} {latency:.3f}s sources={len(event.get('sources', []))}", flush=True)
                        if expected and all(len(observed.get(identifier, [])) >= 2 and "Further web search in progress." not in observed[identifier][-1]["summary"] and "Potential sources retrieved;" not in observed[identifier][-1]["summary"] for identifier in expected):
                            done.set()

            listener = asyncio.create_task(receive())
            await asyncio.sleep(4)
            if worker.returncode is not None:
                raise RuntimeError(f"Worker exited with status {worker.returncode}; check MISTRAL_API_KEY")
            start = time.monotonic()
            for timestamp, _, event in timeline:
                await asyncio.sleep(max(0, start + (timestamp - base) / args.speed - time.monotonic()))
                if event["type"] == "claim":
                    arrivals[event["id"]] = time.monotonic()
                response = await client.post(url + "/events", json=event)
                response.raise_for_status()
                print(f"SEND {event['type']} {event['id']} audio={timestamp:.1f}", flush=True)
            try:
                await asyncio.wait_for(done.wait(), args.timeout)
            except asyncio.TimeoutError:
                print("TIMEOUT: unfinished claims are censored, not zero-latency", flush=True)
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
            print("RESULT " + json.dumps({"speed": args.speed, "analysis_delay": args.analysis_delay, "retriever": args.retriever, "audio_origin_seconds": base, "observed": observed, "missing": sorted(identifier for identifier in expected if len(observed.get(identifier, [])) < 2 or "Further web search in progress." in observed[identifier][-1]["summary"] or "Potential sources retrieved;" in observed[identifier][-1]["summary"])}, ensure_ascii=False), flush=True)
    finally:
        for process in (worker, hub):
            if process and process.returncode is None:
                process.terminate()
                await process.wait()


if __name__ == "__main__":
    asyncio.run(main())
