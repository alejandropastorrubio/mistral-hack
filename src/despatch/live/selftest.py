"""Offline checks for server-side ingest and stable ids (no network, no API).

    uv run --no-sync python -m despatch.live.selftest
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .ingest import FRAME, FileSource, IngestManager, Source, audio_rendition, with_start
from .server import ffmpeg


def test_audio_rendition_and_start():
    master = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="audio-eng-aaclc64/index.m3u8"\n'
              '#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=320x180\nvideo/index.m3u8\n')
    url = audio_rendition("https://cdn.test/x/index.m3u8?start=2026-11-24T11:00:00Z", master)
    assert url == "https://cdn.test/x/audio-eng-aaclc64/index.m3u8?start=2026-11-24T11:00:00Z", url
    moved = with_start(url, datetime(2026, 11, 24, 12, 30, 5, tzinfo=timezone.utc))
    assert moved.endswith("start=2026-11-24T12%3A30%3A05Z"), moved
    vod = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=66000,CODECS="mp4a.40.2"\naudio=64000.m3u8\n'
    assert audio_rendition("https://cdn.test/v/.m3u8", vod) == "https://cdn.test/v/audio=64000.m3u8"


def test_file_source_frames_and_clean_stop():
    with tempfile.TemporaryDirectory() as d:
        wav = Path(d) / "tone.wav"
        subprocess.run([ffmpeg(), "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=3", str(wav)], check=True)

        async def go():
            src = FileSource(ffmpeg(), str(wav), 1.0, speed=None)
            got = [f async for f in src.frames()]
            assert src.end_reason == "end of recording"
            assert abs(sum(map(len, got)) / 32000 - 2.0) < 0.1, sum(map(len, got))
            early = FileSource(ffmpeg(), str(wav), 0.0, speed=None)
            async for _ in early.frames():
                break
            await asyncio.wait_for(early.close(), 10)      # stopping mid-stream never hangs
            assert all(len(f) == FRAME for f in got[:-1])
        asyncio.run(go())


def test_manager_restarts_from_last_position():
    class Flaky(Source):
        kind = "flaky"

    async def go():
        starts = []

        async def make(position):
            starts.append(position)
            return Flaky()

        async def run(source, position, job):
            job["position"] = position + 10
            if len(starts) < 3:
                raise RuntimeError("cut")
            source.end_reason = "end of recording"
            return position + 10

        m = IngestManager()
        m.start("s", make, run, 5.0)
        import despatch.live.ingest as ing
        real = ing.asyncio.sleep
        ing.asyncio.sleep = lambda s: real(0)
        try:
            await asyncio.wait_for(m.jobs["s"]["task"], 5)
        finally:
            ing.asyncio.sleep = real
        assert starts == [5.0, 15.0, 25.0], starts
        assert m.status("s")["state"] == "finished" and m.status("s")["restarts"] == 2
    asyncio.run(go())


def test_turn_ids_come_from_time():
    from .server import Runtime
    rt = Runtime.__new__(Runtime)
    rt.used_ids = set()
    assert rt.next_id(12.3456) == "t_00012346"
    assert rt.next_id(12.3456) == "t_00012347", "two turns at the same instant stay distinct"
    again = Runtime.__new__(Runtime)
    again.used_ids = set()
    assert again.next_id(12.3456) == "t_00012346", "a restart names the same speech the same way"


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> int:
    failed = 0
    for test in TESTS:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    return failed


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
