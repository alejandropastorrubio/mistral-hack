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


# ------------------------------------------------------------------------------------ speaker identity
def _feed(rows, call_list=()):
    """A floor log from (t, label) rows, already loaded (no network)."""
    from .feeds import FloorEntry, ParliamentLiveLog, parse_label
    log = ParliamentLiveLog("e", "2026-01-01T00:00:00Z")
    log.entries = [FloorEntry(t=t, utc="", label=label, **parse_label(label)) for t, label in rows]
    log.call_list = list(call_list)
    return log


def _build(feed, segments, voices=(), end=None, **kw):
    """Run a TurnBuilder over (t, voice, text) segments the way the server does; return turn events."""
    from .turns import TurnBuilder
    out, used = [], set()

    def next_id(t):
        ms = round(t * 1000)
        while f"t_{ms:08d}" in used:
            ms += 1
        used.add(f"t_{ms:08d}")
        return f"t_{ms:08d}"

    async def on_open(turn):
        pass

    async def on_close(event, turn):
        out.append(event)

    async def go():
        b = TurnBuilder("s", feed, set(voices), next_id, lambda who: "chair" if who.kind == "chair" else "unknown",
                        on_open, on_close, **kw)
        clock = segments[0][0]
        for t, voice, text in segments:
            while clock + 0.5 <= t:
                clock += 0.5
                await b.advance(clock)
            b.add(voice, text, t)
            await b.advance(t)
        await b.flush(end or segments[-1][0] + 3, "end of recording")
        return b
    b = asyncio.run(go())
    return out, b


def _speech(t0, t1, voice, words_per_seg=6, text="we will look at that matter very carefully"):
    words = text.split()
    segs, t, i = [], t0, 0
    while t < t1:
        segs.append((t, voice, " " + " ".join(words[(i + j) % len(words)] for j in range(words_per_seg)) + "."))
        t += 2.0
        i += 1
    return segs


MINISTER = "Rt Hon Jane Doe MP, Minister of State (Cabinet Office) (Somewhere North, Labour)"
ASKER = "Paul Davies MP (Colne Valley, Labour)"
OTHER = "Rt Hon David Davis MP (Goole and Pocklington, Conservative)"


def test_parse_labels_commons_and_lords():
    from .feeds import parse_label
    assert parse_label(ASKER) == {"kind": "member", "name": "Paul Davies", "role": None,
                                  "constituency": "Colne Valley", "party": "Labour"}
    peer = parse_label("Baroness Merron, The Parliamentary Under-Secretary for Health and Social Care (Labour)")
    assert peer["kind"] == "member" and peer["name"] == "Baroness Merron" and peer["party"] == "Labour"
    assert peer["role"].startswith("The Parliamentary Under-Secretary")
    assert parse_label("Viscount Goschen (Conservative)")["name"] == "Viscount Goschen"
    assert parse_label("Lord McFall of Alcluith, The Lord Speaker (Non-affiliated)")["kind"] == "chair"
    assert parse_label("Amdt: 66 Baroness Cass (Crossbench)")["name"] == "Baroness Cass"
    assert parse_label("Westminster Hall debate: Lease for London Zoo")["kind"] == "item"


def test_chair_calls_pick_the_right_person():
    from .identity import Evidence
    ev = Evidence(_feed([(0, ASKER), (30, OTHER)]))
    ev._refresh_people(100)
    assert ev.called("Paul Davis.").key == "pauldavies", "Davis ~ Davies, and 'Paul' beats David Davis"
    assert ev.called("David Davis.").key == "daviddavis"
    assert ev.called("Greg") is None, "nobody called Greg here"
    assert ev.called("Thank you, Mr Speaker. I welcome the plans of the Government today") is None


def test_log_clock_offset_is_found_and_fixes_swaps():
    """The log is 11 s ahead of the audio (a clip cut early, an operator logging early). Without
    alignment the asker and the minister swap; aligned, every turn is right and confirmed."""
    rows, segs, t, who = [], [], 10.0, [MINISTER, ASKER]
    voices = {MINISTER: "speaker_5", ASKER: "speaker_4"}
    for i in range(8):
        label = who[i % 2]
        rows.append((t, label))
        segs.append((t + 9.5, "speaker_1", " Minister." if i % 2 == 0 else " Paul Davis."))
        segs += _speech(t + 11, t + 39, voices[label])
        t += 30
    out, b = _build(_feed(rows), sorted(segs))
    assert 10 <= b.evidence.delta <= 12, b.evidence.delta
    named = [e for e in out if e["speaker_key"] in ("janedoe", "pauldavies")]
    assert len(named) >= 8
    for e in [e for e in named if e["t_start"] > 80]:     # the first exchange is decided before the offset is known
        truth = "janedoe" if int((e["t_start"] - 19) // 30) % 2 == 0 else "pauldavies"
        assert e["speaker_key"] == truth, (e["t_start"], e["speaker"])
        assert e["speaker_status"] == "confirmed", e


def test_aligned_log_needs_no_offset():
    rows, segs, t = [], [], 5.0
    for i in range(6):
        label = [MINISTER, ASKER][i % 2]
        rows.append((t, label))
        segs += _speech(t + 0.5, t + 25, ["speaker_2", "speaker_3"][i % 2])
        t += 25
    out, b = _build(_feed(rows), sorted(segs))
    assert b.evidence.delta == 0.0, b.evidence.delta
    assert [e["speaker_key"] for e in out] == ["janedoe", "pauldavies"] * 3, [e["speaker_key"] for e in out]


def test_turn_event_contract():
    """Every legacy field is still there, plus the four identity fields."""
    segs = _speech(1, 20, "speaker_2")
    out, _ = _build(_feed([(0, ASKER)]), segs)
    legacy = {"type", "id", "session", "speaker", "party", "member_id", "name_source", "t_start", "t_end", "text",
              "pass", "role", "constituency", "side", "speaker_key", "continues", "closed_by"}
    new = {"speaker_status", "speaker_confidence", "speaker_reason", "speaker_candidates"}
    for e in out:
        assert legacy | new <= set(e), set(e) ^ (legacy | new)
        assert e["speaker_status"] in ("confirmed", "probable", "unconfirmed")
        assert 0 <= e["speaker_confidence"] <= 1
        assert len(e["speaker_candidates"]) <= 3
        assert all({"name", "member_id", "p"} <= set(c) for c in e["speaker_candidates"])
    assert out[0]["speaker_key"] == "pauldavies" and out[0]["speaker_status"] == "confirmed"


def test_abstains_without_evidence_but_suggests():
    """A log with no speaker entries (Westminster Hall): an unknown voice is not named, but the call
    list gives candidates; a voice the chair has just called is a probable name."""
    feed = _feed([(0, "Westminster Hall debate: Something")], call_list=[ASKER, OTHER])
    segs = _speech(1, 20, "speaker_7")
    out, _ = _build(feed, segs)
    assert all(e["speaker_key"] == "unknown" and e["speaker"] == "Unidentified member" for e in out)
    assert all(e["speaker_status"] == "unconfirmed" for e in out)
    assert out[0]["speaker_candidates"] and out[0]["speaker_candidates"][0]["name"] == "Paul Davies"
    segs = [(1.0, "speaker_1", " I call David Davis.")] + _speech(3, 30, "speaker_8")
    out, _ = _build(feed, segs)
    main = max(out, key=lambda e: len(e["text"]))
    assert main["speaker_key"] == "daviddavis" and main["speaker_status"] == "probable", main


def test_library_voice_without_any_log():
    """No feed at all (UK voice-only, or a mic debate): library voices are probable; with no library
    an unknown voice stays unidentified and unconfirmed."""
    out, _ = _build(None, _speech(1, 15, "Theresa May"), voices=("Theresa May",))
    assert out[0]["speaker"] == "Theresa May" and out[0]["speaker_status"] == "probable"
    assert out[0]["speaker_reason"] == "voice only"
    out, _ = _build(None, _speech(1, 15, "speaker_3"))
    assert out[0]["speaker_key"] == "unknown" and out[0]["speaker_status"] == "unconfirmed"
    assert out[0]["speaker_candidates"] == []


def test_government_from_the_log():
    from .identity import government_from_log
    feed = _feed([(0, MINISTER), (10, "Rt Hon Ann Other MP, Secretary of State for Health (Town, Labour (Co-op))"),
                  (20, OTHER), (30, "Rt Hon Kemi Badenoch MP, Leader of the Opposition (North West Essex, Conservative)")])
    assert government_from_log(feed.entries) == {"Labour", "Labour (Co-op)"}
    shadow = _feed([(0, "Sam Smith MP, Shadow Minister (Town, Conservative)"), (5, ASKER)])
    assert government_from_log(shadow.entries) == set()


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
