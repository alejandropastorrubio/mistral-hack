"""Build the offline player, or serve it locally with turn-end Mistral inference."""
import argparse
import asyncio
import re
import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from dotenv import load_dotenv
from despatch.analysis import TurnAnalyzer

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "beta"
OUT = ROOT / "_local/beta"
# Complete speaker turns identified in the Voxtral segments for this excerpt.
SPEAKERS = [(472.7, 495.9, "Sir Edward Leigh"), (497, 547.4, "Theresa May"),
            (547.5, 557.5, "Mr Speaker"), (559.4, 650.3, "Theresa May"),
            (650.7, 677.2, "Nigel Dodds")]


def turns_from_audio():
    segments = json.loads((ROOT / "hansard-uk/viewer-brexit/asr.json").read_text())["segments"]
    turns = []
    for i, (start, end, speaker) in enumerate(SPEAKERS):
        rows = [s for s in segments if start <= s["t"] and s["end"] <= end]
        assert rows[0]["t"] == start and rows[-1]["end"] == end
        turns.append(dict(id=f"t_{i:04d}", speaker=speaker, session="2019-01-15-brexit",
                          text=" ".join(s["text"] for s in rows), t_start=start,
                          t_end=end, captions=[
                              [s["t"], s["end"], s["text"]] for s in rows]))
    return turns


async def analyse(index):
    analyzer = TurnAnalyzer(session=TURNS[index]["session"], lang="English",
                            briefing="House of Commons, 15 January 2019. Theresa May is Prime Minister.")
    for previous in TURNS[:index]:
        analyzer.observe(previous)
    return [c.model_dump() for c in await analyzer.analyse(TURNS[index])]


TURNS = turns_from_audio()


def build():
    claims = asyncio.run(generate_claims())
    data = json.dumps([dict(t, claims=c) for t, c in zip(TURNS, claims)]).replace("<", r"\u003c")
    page = (HERE / "player.html").read_text().replace("__TURNS__", data)
    (OUT / "index.html").write_text(page)


async def generate_claims():
    return await asyncio.gather(*(analyse(i) for i in range(len(TURNS))))


class Player(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/brexit_vote.mp4":
            return self.send_video()
        if self.path != "/":
            return self.send_error(404)
        self.reply((OUT / "index.html").read_bytes(), "text/html; charset=utf-8")

    def send_video(self):
        path = OUT / "brexit_vote.mp4"
        if not path.is_file():
            return self.send_error(404)
        size = path.stat().st_size
        start, end = 0, size - 1
        requested = self.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", requested)
            if not match:
                return self.send_error(416)
            start = int(match[1])
            end = min(int(match[2]), end) if match[2] else end
            if start > end:
                return self.send_error(416)
        self.send_response(206 if requested else 200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "video/mp4")
        if requested:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        remaining = end - start + 1
        self.send_header("Content-Length", str(remaining))
        self.end_headers()
        with path.open("rb") as video:
            video.seek(start)
            try:
                while remaining:
                    chunk = video.read(min(remaining, 256 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Seeking can cancel an earlier range request.

    def do_POST(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or self.headers.get("Origin") != f"http://{host}":
            return self.send_error(403)
        paths = [f"/analyse/{i}" for i in range(len(TURNS))]
        if self.path not in paths:
            return self.send_error(404)
        try:
            claims = asyncio.run_coroutine_threadsafe(analyse(paths.index(self.path)), self.server.model_loop).result()
        except Exception:
            return self.send_error(502, "Mistral analysis failed")
        self.reply(json.dumps(claims).encode(), "application/json")

    def reply(self, body, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["build", "serve"])
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    if args.command == "build":
        build()
    else:
        # Keep the HTTP loop responsive while Mistral processes other turns.
        from http.server import ThreadingHTTPServer
        print(f"http://127.0.0.1:{args.port}/", flush=True)
        from threading import Thread
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Player)
        server.model_loop = asyncio.new_event_loop()
        Thread(target=server.model_loop.run_forever, daemon=True).start()
        server.serve_forever()
