"""Serve the Commons recording with live Voxtral diarization and turn analysis."""
import argparse
import asyncio
import base64
import json
import math
import os
import subprocess
from array import array
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import uvicorn
from dotenv import load_dotenv
from mistralai.client import Mistral
from mistralai.client.models import AudioFormat
from starlette.applications import Starlette
from starlette.responses import FileResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from despatch.analysis import TurnAnalyzer

HERE = Path(__file__).resolve().parent
VIDEO = HERE.parent / "_local/beta/brexit_vote.mp4"
EVENTS = VIDEO.parent / "live_events.jsonl"
RATE = 16000
DELAY = 0.48
load_dotenv(HERE.parent / ".env")


def voice_references():
    # Enrollment samples identify voices. Their times are never used to split a turn.
    samples = {"Theresa May": (430.6, 11.8), "Sir Edward Leigh": (472.7, 11.2),
               "Mr Speaker": (549.8, 7.7), "Nigel Dodds": (650.7, 9.3)}
    refs = {}
    for name, (start, length) in samples.items():
        wav = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-ss", str(start),
            "-i", str(VIDEO), "-t", str(length), "-vn", "-ac", "1", "-ar", str(RATE),
            "-f", "wav", "pipe:1"])
        refs[name] = base64.b64encode(wav).decode()
    return refs


def new_turn(session, raw_speaker, start):
    label = raw_speaker if isinstance(raw_speaker, str) else ""
    speaker = f"Unknown ({label})" if label.lower().startswith("speaker_") else label or "Unknown speaker"
    return dict(id=f"t_{uuid4().hex}", session=session, speaker=speaker,
                raw_speaker=label, t_start=start, text="")


async def stream(ws):
    if ws.headers.get("origin") != f"http://127.0.0.1:{PORT}":
        return await ws.close(code=1008)
    await ws.accept()
    jobs = set()
    try:
        offset = float((await ws.receive_json())["offset"])
        if not math.isfinite(offset) or not 0 <= offset <= 3600:
            return await ws.close(code=1008)
        client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        analyzer = TurnAnalyzer(session="2019-01-15-brexit", lang="English",
                                briefing="Commons withdrawal agreement debate, 15 January 2019.")
        active = None
        provisional = False
        stream_end = "Partial turn · playback stopped"
        position = last_sound = last_caption = offset
        write_lock = asyncio.Lock()

        async def emit(kind, **fields):
            async with write_lock:
                event = dict(type=kind, **fields)
                if kind in ("closed", "analysis"):
                    with EVENTS.open("a", encoding="utf-8") as journal:
                        journal.write(json.dumps(event, ensure_ascii=False) + "\n")
                await ws.send_json(event)

        async def analyse(turn):
            try:
                claims = await analyzer.analyse(turn)
            except Exception:
                await emit("failed", id=turn["id"])
                return
            await emit("analysis", id=turn["id"], claims=[c.model_dump() for c in claims])

        async def finish(reason):
            nonlocal active, provisional
            if not active:
                return
            turn, active = active, None
            provisional = False
            turn["partial"] = reason.startswith("Partial")
            analyzer.observe(turn)
            await emit("closed", turn=turn, reason=reason)
            job = asyncio.create_task(analyse(turn))
            jobs.add(job)
            job.add_done_callback(jobs.discard)

        async with await client.audio.realtime.connect(
            model="voxtral-mini-transcribe-realtime-3", diarize=True, language="en",
            speaker_references=REFS, audio_format=AudioFormat(encoding="pcm_s16le", sample_rate=RATE),
            target_streaming_delay_ms=480) as upstream:
            async def send_audio():
                nonlocal position, last_sound, provisional, stream_end
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        raise WebSocketDisconnect()
                    data = msg.get("bytes")
                    if data is None:
                        if msg.get("text") not in ("finish", "ended"):
                            raise ValueError("Invalid control")
                        if msg.get("text") == "ended":
                            stream_end = "End of recording"
                        await upstream.flush_audio()
                        await upstream.end_audio()
                        return
                    if len(data) > RATE * 2 or len(data) % 2:
                        raise ValueError("Invalid PCM frame")
                    samples = array("h", data)
                    position += len(samples)/RATE
                    if samples and sum(v*v for v in samples) > len(samples)*180**2:
                        last_sound = position
                    await upstream.send_audio(data)
                    if active and not provisional and position-last_sound >= 2.5 and position-last_caption >= 1.5:
                        provisional = True
                        await emit("provisional", speaker=active["speaker"])

            async def captions():
                nonlocal active, last_caption, provisional
                async for ev in upstream:
                    kind = getattr(ev, "type", "")
                    if kind == "transcription.done":
                        break
                    if "error" in kind:
                        raise RuntimeError("Voxtral stream error")
                    if kind != "transcription.segment" or not ev.text:
                        continue
                    raw_speaker = ev.speaker_id if isinstance(ev.speaker_id, str) else ""
                    last_caption = position
                    time = max(offset, position-DELAY)
                    if active and active["raw_speaker"] != raw_speaker:
                        await finish("Speaker change")
                    if active is None:
                        active = new_turn(analyzer.session, raw_speaker, time)
                    provisional = False
                    active["text"] += ev.text
                    active["t_end"] = time
                    await emit("caption", speaker=active["speaker"], text=active["text"])
                await finish(stream_end)

            await emit("ready")
            async with asyncio.TaskGroup() as group:
                group.create_task(send_audio())
                group.create_task(captions())
            if jobs:
                await asyncio.gather(*list(jobs))
            await emit("done")
    except Exception:
        with suppress(Exception):
            await ws.send_json({"type":"error","message":"Live connection ended. Press Start to reconnect."})
    finally:
        for task in jobs:
            task.cancel()
        with suppress(Exception):
            await ws.close()


async def page(request):
    return FileResponse(HERE / "live.html")


async def video(request):
    return FileResponse(VIDEO, media_type="video/mp4")


async def processor(request):
    return FileResponse(HERE / "pcm.js", media_type="application/javascript")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8877)
    PORT = parser.parse_args().port
    REFS = voice_references()
    app = Starlette(routes=[Route("/", page), Route("/recording.mp4", video),
                            Route("/pcm.js", processor), WebSocketRoute("/stream", stream)])
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
