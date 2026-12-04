"""Live debate map: follow turns as they are written, build the graph, watch it in the browser.

    # Follow the file Block 1's transcription appends turns to (one JSON `turn` per line):
    uv run --no-sync python -m despatch.graph.live --follow _local/turns_live.jsonl

    # Follow Alonso's live transcription (beta/live.py) once it tees its messages to a file;
    # his `closed` turns go to the ticker and his Block 2 `analysis` claims go to the graph:
    uv run --no-sync python -m despatch.graph.live --follow _local/beta/live_events.jsonl --via source

    # Replay a recorded session at its real timing (x10):
    uv run --no-sync python -m despatch.graph.live --replay fixtures/turns_pmqs_2026-11-18.jsonl --speed 10

    # Default with no arguments: the synthetic demo turns.
    uv run --no-sync python -m despatch.graph.live

Then open http://127.0.0.1:8765.

Pipeline per turn, as it arrives:
- `--via block2` (default when MISTRAL_API_KEY is set): Block 2's `TurnAnalyzer.analyse(turn)`
  gives that turn's claims (with their context notes, and `claim.retract` on corrections);
  each goes into the graph, which files it under topic -> subtopic -> MP card.
- `--via graph`: the graph splits the turn into contributions itself (turns fallback).
- `--via source`: the source already carries Block 2's claims (e.g. Alonso's live service,
  whose `analysis` messages hold them); turns only update the ticker, nothing is analysed twice.
Accepted lines: README events (`turn`, `claim`, `claim.retract`) and Alonso's live-service
messages (`{"type":"closed","turn":{...}}`, `{"type":"analysis","id":...,"claims":[...]}`).
Turns are handled concurrently (bounded), so a slow model call never holds up the next turn.

The page receives every `graph.patch` over Server-Sent Events and animates the change
(new topic / subtopic / card slides in; an updated card pulses; a removed one fades out).
This is a Block 3 preview served from this folder with the standard library only; it is
not Block 4's dashboard and does not need the hub. With `--hub` the hub is used instead.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from .engine import LiveGraph
from .summarizers import FallbackSummarizer

HERE = Path(__file__).resolve().parent
VIEWER = HERE / "viewer" / "index.html"
# the dashboard's Marx/Arco lever, shared so one setting names both pages (missing outside a checkout: the viewer falls back to its own text)
BRAND_JS = HERE.parents[2] / "web" / "brand.js"
DEMO = HERE / "demo" / "e2e_synthetic_turns.jsonl"


class _Delayed:
    """Adds a random delay to every model call, to test the live path at realistic speed
    without a key (Block 2 measured 3-6 s per call for mistral-medium-latest)."""

    def __init__(self, inner, lo: float, hi: float):
        self.inner, self.lo, self.hi, self.name = inner, lo, hi, getattr(inner, "name", "fallback") + "+delay"

    async def _wait(self):
        import random
        await asyncio.sleep(random.uniform(self.lo, self.hi))

    async def extract(self, req):
        await self._wait()
        return await self.inner.extract(req)

    async def place(self, req):
        await self._wait()
        return await self.inner.place(req)

    async def summarize(self, req):
        await self._wait()
        return await self.inner.summarize(req)


class Live:
    def __init__(self, args):
        self.args = args
        self.clients: set[asyncio.Queue] = set()
        self.recent: list[dict] = []
        self.stats = {"turns": 0, "claims": 0, "retracts": 0, "errors": 0, "source": "", "mode": ""}
        self.started = time.time()
        self._sem = asyncio.Semaphore(args.concurrency)
        self._tasks: set[asyncio.Task] = set()
        self._analyzers: dict[str, object] = {}
        self.graph: LiveGraph | None = None
        self.received: dict[str, float] = {}      # turn id -> wall time received
        self.first_shown: dict[str, float] = {}   # turn id -> seconds until its first card patch
        self.settled: dict[str, float] = {}       # turn id -> seconds until its last card patch so far

    # ------------------------------------------------------------------ broadcast
    def publish(self, event: dict) -> None:
        if event["type"] != "status":
            self.recent.append(event)
            del self.recent[:-400]
        for q in list(self.clients):
            q.put_nowait(event)

    def status(self) -> dict:
        g = self.graph
        return {"type": "status", **self.stats, "pending": g.pending_jobs() if g else 0,
                "uptime": round(time.time() - self.started)}

    # ------------------------------------------------------------------ pipeline
    def build(self) -> None:
        a = self.args
        key = bool(os.getenv("MISTRAL_API_KEY"))
        provider = a.provider
        if provider == "auto":
            provider = "mistral" if key else ("scripted" if Path(a.replay or "") == DEMO or
                                              (not a.replay and not a.follow) else "fallback")
        if provider == "mistral":
            from .extraction import MistralExtractor
            from .summarizers import MistralSummarizer
            summarizer, extractor = MistralSummarizer(), MistralExtractor()
        elif provider == "scripted":
            from .e2e import ScriptedExtractor
            summarizer, extractor = FallbackSummarizer(), ScriptedExtractor()
        else:
            summarizer, extractor = FallbackSummarizer(), None
        if a.simulate_latency:
            from .extraction import FallbackExtractor
            lo, hi = (float(x) for x in a.simulate_latency.split("-"))
            extractor = _Delayed(extractor or FallbackExtractor(), lo, hi)
            summarizer = _Delayed(summarizer, lo, hi)
        via = a.via if a.via != "auto" else ("block2" if provider == "mistral" else "graph")
        if via == "block2" and provider != "mistral" and not os.getenv("MISTRAL_API_KEY"):
            raise SystemExit("--via block2 needs the model: set MISTRAL_API_KEY (or use --via graph)")
        self.via = via
        if via == "source":
            self.stats["mode"] = "Block 2 claims from the live source · " + (
                "subtopics by model" if provider == "mistral" else "no model key: one 'General discussion' subtopic per topic")
        else:
            self.stats["mode"] = {"mistral": "real model", "scripted": "scripted test extractor (no model)",
                                  "fallback": "no model (verbatim excerpts)"}[provider] + \
                                 {"block2": " · Block 2 claims", "graph": " · graph splits turns"}[via]
        self.graph = LiveGraph(summarizer, extractor=extractor, timeout=a.timeout,
                               concurrency=a.model_concurrency, summary_concurrency=a.summary_concurrency,
                               on_patch=self._on_patch,
                               log=lambda m: print(f"[live] {m}", file=sys.stderr, flush=True))

    def _on_patch(self, patch: dict) -> None:
        now = time.time()
        for n in patch["add_nodes"] + patch["update_nodes"]:
            for tid in n.get("turn_ids") or []:
                if tid in self.received:
                    lat = round(now - self.received[tid], 3)
                    self.first_shown.setdefault(tid, lat)
                    self.settled[tid] = lat
        self.publish({"type": "patch", "patch": patch})

    def metrics(self) -> dict:
        def summary(xs):
            xs = sorted(xs)
            if not xs:
                return {}
            pick = lambda q: xs[min(len(xs) - 1, int(q * len(xs)))]
            return {"n": len(xs), "min": xs[0], "p50": pick(.5), "p90": pick(.9), "max": xs[-1]}
        g = self.graph
        sid = (g.sessions() or [None])[-1]
        snap = g.snapshot(sid) if sid else {"nodes": [], "pipeline": {"ledger": [], "stats": {}, "salience": {}}}
        nodes = snap["nodes"]
        return {"turns_received": len(self.received), "turns_on_map": len(self.first_shown),
                "seconds_to_first_card": summary(list(self.first_shown.values())),
                "seconds_to_latest_update": summary(list(self.settled.values())),
                "never_shown": [t for t in self.received if t not in self.first_shown],
                "nodes": {k: sum(n["kind"] == k for n in nodes) for k in ("topic", "subtopic", "mp")},
                "ledger_states": {s: sum(e["state"] == s for e in snap["pipeline"]["ledger"])
                                  for s in {e["state"] for e in snap["pipeline"]["ledger"]}},
                "pipeline_stats": snap["pipeline"]["stats"], "pending": g.pending_jobs(),
                # Salience gate: visible / held / filtered / merged / pending source records.
                "salience": {k: v for k, v in snap["pipeline"].get("salience", {}).items()
                             if k in ("counts", "sources", "stage_b", "gate")},
                "status": self.stats}

    async def handle_turn(self, turn: dict) -> None:
        kind = turn.get("type")
        if kind == "closed" and isinstance(turn.get("turn"), dict):        # Alonso's live service
            turn = {"type": "turn", "session": self.args.session, **turn["turn"]}
        elif kind == "analysis":                                            # his Block 2 results
            for c in turn.get("claims") or []:
                if isinstance(c, dict) and c.get("type") in ("claim", "claim.retract"):
                    c.setdefault("session", self.args.session)
                    self.stats["retracts" if c["type"] == "claim.retract" else "claims"] += 1
                    await self.graph.ingest(c)
            return
        if turn.get("type") not in ("turn", "chunk"):
            if turn.get("type") in ("claim", "claim.retract"):
                await self.graph.ingest(turn)   # already-analysed claims (e.g. from Block 2 output)
            return
        turn = {k: v for k, v in turn.items() if k != "e2e_step"}
        self.stats["turns"] += 1
        if turn.get("id") and turn["id"] not in self.received:
            self.received[turn["id"]] = time.time()
        self.publish({"type": "turn", "id": turn.get("id"), "speaker": turn.get("speaker"),
                      "party": turn.get("party"), "t": turn.get("t_start"), "text": turn.get("text", "")[:400]})
        if self.via == "source" or (kind == "closed" and self.args.via == "auto"):
            return                      # the source's own Block 2 claims drive the graph
        if self.via == "graph":
            await self.graph.ingest(turn)
            return
        task = asyncio.create_task(self._block2(turn))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _block2(self, turn: dict) -> None:
        from despatch.analysis import TurnAnalyzer  # Block 2, used as a library (read-only)
        session = turn.get("session", "session")
        analyzer = self._analyzers.setdefault(session, TurnAnalyzer(session=session))
        async with self._sem:
            try:
                events = await analyzer.analyse(turn)
            except Exception as exc:
                self.stats["errors"] += 1
                print(f"[live] Block 2 failed on {turn.get('id')}: {type(exc).__name__}: {exc}", file=sys.stderr)
                return
        for ev in events:
            data = ev.model_dump()
            self.stats["retracts" if data.get("type") == "claim.retract" else "claims"] += 1
            await self.graph.ingest(data)

    # ------------------------------------------------------------------ sources
    async def replay(self, path: Path, speed: float) -> None:
        self.stats["source"] = f"replay {path.name} ×{speed:g}"
        events = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        when = lambda e: float(e.get("t_start", e.get("t_audio", 0.0)) or 0.0)
        t0, a0 = time.monotonic(), (when(events[0]) if events else 0.0)
        for e in events:
            delay = (when(e) - a0) / speed - (time.monotonic() - t0)
            if delay > 0:
                await asyncio.sleep(delay)
            await self.handle_turn(e)
        self.stats["source"] += " · finished"

    async def follow(self, path: Path, from_end: bool) -> None:
        """Tail a JSONL file that another process keeps appending turns to."""
        self.stats["source"] = f"following {path.name}"
        while not path.exists():
            await asyncio.sleep(0.5)
        pos = path.stat().st_size if from_end else 0
        buf = ""
        while True:
            size = path.stat().st_size if path.exists() else 0
            if size < pos:            # file truncated or replaced: start again
                pos, buf = 0, ""
            if size > pos:
                with path.open("r", encoding="utf-8") as f:
                    f.seek(pos)
                    buf += f.read()
                    pos = f.tell()
                *lines, buf = buf.split("\n")
                for line in lines:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        await self.handle_turn(json.loads(line))
                    except Exception as exc:
                        self.stats["errors"] += 1
                        print(f"[live] skipped a line: {type(exc).__name__}: {exc}", file=sys.stderr)
            await asyncio.sleep(0.4)

    def snapshot(self) -> dict:
        sessions = {}
        for sid in self.graph.sessions():
            state = self.graph.snapshot(sid)
            sessions[sid] = {key: state[key] for key in ("session", "nodes", "edges")}
        return {"sessions": sessions, "recent": [e for e in self.recent if e["type"] == "turn"][-1:],
                "status": self.status()}

    # ------------------------------------------------------------------ http
    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = (await reader.readline()).decode("latin-1").split()
            while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                pass
            path = request[1] if len(request) > 1 else "/"
            if path.startswith("/events"):
                await self._sse(writer)
                return
            if path.startswith("/metrics"):
                body, ctype = json.dumps(self.metrics()).encode(), "application/json"
            elif path.startswith("/detail"):
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(path).query)
                sid, nid = q.get("session", [""])[0], q.get("id", [""])[0]
                g = self.graph
                try:
                    node = next(n for n in g.snapshot(sid)["nodes"] if n["id"] == nid)
                    body = json.dumps({"node": node, "narration": g.narration(sid, nid),
                                       "evidence": g.memberships(sid).get(nid, [])}, ensure_ascii=False).encode()
                except (StopIteration, KeyError):
                    body = b"{}"
                ctype = "application/json"
            elif path.startswith("/state"):
                body = json.dumps(self.snapshot(), ensure_ascii=False).encode()
                ctype = "application/json"
            elif path.split("?", 1)[0] in ("/", "/index.html"):
                body, ctype = VIEWER.read_bytes(), "text/html; charset=utf-8"
            elif path.split("?", 1)[0] == "/brand.js" and BRAND_JS.is_file():
                body, ctype = BRAND_JS.read_bytes(), "text/javascript; charset=utf-8"
            else:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nCache-Control: no-store\r\n"
                         f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _sse(self, writer: asyncio.StreamWriter) -> None:
        q: asyncio.Queue = asyncio.Queue()
        self.clients.add(q)
        try:
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\n"
                         b"Connection: keep-alive\r\n\r\n")
            snapshot = {"type": "snapshot", **self.snapshot()}
            writer.write(f"data: {json.dumps(snapshot)}\n\n".encode())
            await writer.drain()
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), 1.0)
                except asyncio.TimeoutError:
                    event = self.status()
                writer.write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self.clients.discard(q)


async def main_async(args) -> None:
    live = Live(args)
    live.build()
    server = await asyncio.start_server(live.serve, args.host, args.port)
    print(f"Arco live map on http://{args.host}:{args.port}  ({live.stats['mode']})", flush=True)
    if args.follow:
        source = live.follow(Path(args.follow), args.from_end)
    else:
        source = live.replay(Path(args.replay) if args.replay else DEMO, args.speed)
    async with server:
        await source
        print("Source finished; the map stays up. Ctrl-C to stop.", flush=True)
        await server.serve_forever()


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="python -m despatch.graph.live")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--follow", help="JSONL file of turns to tail as it grows (Block 1 output)")
    src.add_argument("--replay", help="JSONL file of turns to replay at audio timing")
    ap.add_argument("--from-end", action="store_true", help="--follow: ignore lines already in the file")
    ap.add_argument("--speed", type=float, default=8.0, help="--replay: audio seconds per real second")
    ap.add_argument("--via", choices=["auto", "block2", "graph", "source"], default="auto")
    ap.add_argument("--session", default="live", help="session id for source turns/claims that carry none")
    ap.add_argument("--provider", choices=["auto", "mistral", "fallback", "scripted"], default="auto")
    ap.add_argument("--concurrency", type=int, default=3, help="turns analysed at once by Block 2")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--model-concurrency", type=int, default=3, help="parallel extraction/placement calls")
    ap.add_argument("--summary-concurrency", type=int, default=2, help="parallel card-summary calls")
    ap.add_argument("--simulate-latency", default="", metavar="LO-HI",
                    help="add LO-HI seconds to every model call (test live behaviour without a key)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    try:
        asyncio.run(main_async(ap.parse_args()))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
