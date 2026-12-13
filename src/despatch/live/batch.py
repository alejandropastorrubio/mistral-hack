"""Batch analysis: a whole local recording at once, without playing it back in real time.

The live chain (server.Runtime.stream) follows a sitting at 1x speed through Voxtral Realtime. A recording that
is already on disk does not need to wait for that: this module runs the same pipeline as fast as the APIs allow.

  recording ──ffmpeg──► 16 kHz mono MP3 chunks (20 min each, safely under the upload limit)
            ──Voxtral batch (diarize, segment timestamps)──► segments on the recording's clock
            ──TurnBuilder (same identity rules as live)──► turn events
            ──Runtime.analyse (4 at a time) + Runtime.read (in order)──► claims, insights, points, topic cards
            ──frames of each speaker + Mistral vision (camera.locate_video)──► portraits / chyron names
            ──wait for the fact-check worker──► checks
            ──reader.write_briefing──► the end-of-sitting briefing

Everything is published through the Runtime, exactly like a live sitting, so dashboards, the transcript and
exports see no difference. Progress goes to `on_progress(stage, progress, message)` with progress in 0-1.

This module never imports server.py at import time (server.py imports it). The few server helpers that need the
hub (`fold`, `_other_speaker_faces`) are looked up lazily, only when the server is already loaded.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from datetime import timedelta, timezone as dt_timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from despatch.hub.store import ClaimState
from despatch.progress import check_progress as check_totals, check_stage, merge_spans, turn_spans
from despatch.text import is_cjk, name_key, to_simplified, token_count

from .briefing_freshness import input_hash, snapshot
from .feeds import utc
from .quotations import SPEECH_LIMIT, anchored_briefing, attributed_turns
from .sessions import ROOT
from .turns import CJK_SILENCE_GAP, Turn, TurnBuilder, is_unknown_speaker_key

log = logging.getLogger("despatch.live.batch")

RATE = 16000
CHUNK_S = 1200.0                 # 20 minutes of 64 kbps mono MP3 is ~9.6 MB: well within the upload limit
DEFAULT_ASR_MODEL = "voxtral-small-transcribe-3"
ASR_TIMEOUT_MS = 900_000
ANALYSE_CONCURRENCY = 4
MAX_PORTRAITS = 6
FACES_DIR = ROOT / "_local/faces"     # same folder server.py serves at /faces
MAX_FACE_BYTES = 512 * 1024
_ANON_LABEL = re.compile(r"^speaker[_-]?\d+$", re.IGNORECASE)

# Stage boundaries on the 0-1 progress bar.
P_EXTRACT = (0.05, 0.15)
P_TRANSCRIBE = (0.15, 0.45)
P_ANALYSE = (0.45, 0.75)
P_PORTRAITS = (0.75, 0.83)
P_CHECKS = (0.83, 0.92)
P_BRIEFING = (0.92, 1.0)


# ---------------------------------------------------------------------------------------------- plumbing
async def _report(on_progress, stage: str, progress: float, message: str) -> None:
    """Tell the caller where the batch is. The callback may be sync or async; it can never break the batch."""
    if on_progress is None:
        return
    try:
        result = on_progress(stage, round(min(1.0, max(0.0, progress)), 3), message)
        if inspect.isawaitable(result):
            await result
    except Exception as error:      # a broken progress listener must not stop the analysis
        log.warning("progress callback failed at %s: %s", stage, error)


def _lerp(span: tuple[float, float], fraction: float) -> float:
    a, b = span
    return a + (b - a) * min(1.0, max(0.0, fraction))


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import static_ffmpeg
    static_ffmpeg.add_paths()
    return shutil.which("ffmpeg") or "ffmpeg"


def _ffprobe() -> str:
    found = shutil.which("ffprobe")
    if found:
        return found
    _ffmpeg()                       # static_ffmpeg puts ffprobe on PATH next to ffmpeg
    return shutil.which("ffprobe") or "ffprobe"


async def _run(*args: str) -> tuple[int, str, str]:
    """Run a command without blocking the event loop: (return code, stdout, stderr)."""
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        raise
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


async def _duration(path: Path) -> float | None:
    code, out, _ = await _run(_ffprobe(), "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=noprint_wrappers=1:nokey=1", str(path))
    try:
        return float(out.strip()) if code == 0 else None
    except ValueError:
        return None


def _session_tz(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return dt_timezone.utc


def _server():
    """server.py if it is already loaded (it is whenever a batch runs inside the app), else None."""
    return sys.modules.get("despatch.live.server")


def _fold(events: list[dict]) -> dict:
    """The dashboard state of a sitting (server.fold), imported lazily to keep this module free of cycles."""
    from .server import fold
    return fold(events)


def _session_events(rt, hub_events_fn) -> list[dict] | None:
    if hub_events_fn is not None:
        events = hub_events_fn()
    elif getattr(rt, "draft", None) is not None:
        events = rt.draft.hub.events
    else:
        server = _server()
        if server is None or not hasattr(server, "hub"):
            return None
        events = server.hub.events
    return [e for e in events if e.get("session", rt.cfg.id) == rt.cfg.id]


# ---------------------------------------------------------------------------------------- 1. audio chunks
async def extract_audio_chunks(source: Path, workdir: Path, chunk_s: float = CHUNK_S) -> list[tuple[Path, float, float | None]]:
    """16 kHz mono 64 kbps MP3 chunks of `source` as (path, offset, measured duration in seconds).
    Offsets come from the measured length of the chunks before each one (MP3 frames do not cut exactly at
    `chunk_s`), falling back to idx * chunk_s when a chunk cannot be measured."""
    pattern = workdir / "chunk_%03d.mp3"
    code, _, err = await _run(_ffmpeg(), "-loglevel", "error", "-y", "-i", str(source), "-vn", "-ac", "1",
                              "-ar", str(RATE), "-b:a", "64k", "-f", "segment", "-segment_time", str(int(chunk_s)),
                              "-reset_timestamps", "1", str(pattern))
    chunks = sorted(workdir.glob("chunk_*.mp3"))
    if code != 0 or not chunks:
        raise RuntimeError(f"Could not extract the audio from the recording: {err.strip()[-300:] or 'no audio'}")
    out: list[tuple[Path, float, float | None]] = []
    offset, measured = 0.0, True
    for idx, path in enumerate(chunks):
        length = await _duration(path)
        out.append((path, offset if measured else idx * chunk_s, length))
        if length is None:
            measured = False
        else:
            offset += length
    return out


# ------------------------------------------------------------------------------------------ 2. transcript
def _field(seg, name: str, default=None):
    if isinstance(seg, dict):
        return seg.get(name, default)
    return getattr(seg, name, default)


def _clean_text(text: str, chinese: bool) -> str:
    text = to_simplified(text) if chinese else text
    text = " ".join(text.split())
    if not text:
        return ""
    # TurnBuilder concatenates segment texts as they come, as Voxtral Realtime spaces them: keep words apart.
    # CJK has no word spaces: a CJK segment (or one opening with CJK punctuation) is joined as it is.
    first = text[0]
    cjk_punct = unicodedata.category(first).startswith("P") and unicodedata.east_asian_width(first) in ("W", "F")
    return text if is_cjk(first) or cjk_punct else " " + text


def parse_transcription(response, *, idx: int, offset_s: float, chunk_duration: float, multi_chunk: bool,
                        chinese: bool) -> list[dict]:
    """Voxtral's batch response -> segments {"start", "end", "speaker", "text"} on the recording's clock.
    Anonymous labels ("speaker_1") are made unique per chunk when there are several chunks, since Voxtral
    numbers the voices of each request on its own."""
    raw = _field(response, "segments") or []
    if not raw and (_field(response, "text") or "").strip():
        raw = [{"start": 0.0, "end": chunk_duration, "speaker_id": None, "text": _field(response, "text")}]
    out = []
    for seg in raw:
        text = _clean_text(_field(seg, "text") or "", chinese)
        if not text.strip():
            continue
        start = float(_field(seg, "start") or 0.0)
        end = float(_field(seg, "end") or start)
        speaker = _field(seg, "speaker_id")
        speaker = speaker if isinstance(speaker, str) and speaker.strip() else None
        if speaker and multi_chunk and _ANON_LABEL.fullmatch(speaker):
            speaker = f"c{idx}_{speaker}"
        out.append({"start": round(start + offset_s, 2), "end": round(max(end, start) + offset_s, 2),
                    "speaker": speaker, "text": text})
    return out


async def transcribe_chunks(rt, chunks: list[tuple[Path, float, float | None]], client, on_progress=None) -> list[dict]:
    model = os.getenv("DESPATCH_BATCH_ASR_MODEL", DEFAULT_ASR_MODEL)
    chinese = rt.cfg.source_language.startswith("zh")
    bias = list(rt.cfg.context_bias) or None
    segments: list[dict] = []
    for idx, (chunk_path, offset_s, length) in enumerate(chunks):
        await _report(on_progress, "transcribing", _lerp(P_TRANSCRIBE, idx / len(chunks)),
                      f"Transcribing part {idx + 1} of {len(chunks)}" if len(chunks) > 1 else "Transcribing")
        content = await asyncio.to_thread(chunk_path.read_bytes)
        response = await asyncio.to_thread(lambda: client.audio.transcriptions.complete(
            model=model, file={"file_name": chunk_path.name, "content": content}, diarize=True,
            timestamp_granularities=["segment"], language=rt.cfg.source_language, context_bias=bias,
            timeout_ms=ASR_TIMEOUT_MS))
        found = parse_transcription(response, idx=idx, offset_s=offset_s, chunk_duration=length or 0,
                                    multi_chunk=len(chunks) > 1, chinese=chinese)
        segments += found
        log.info("%s: batch chunk %d/%d -> %d segments", rt.cfg.id, idx + 1, len(chunks), len(found))
        await _report(on_progress, "transcribing", _lerp(P_TRANSCRIBE, (idx + 1) / len(chunks)),
                      f"Transcribed {idx + 1} of {len(chunks)}")
    segments.sort(key=lambda s: (s["start"], s["end"]))
    return segments


# -------------------------------------------------------------------------------------------- 3. turns
def make_builder(rt, on_open, on_close) -> TurnBuilder:
    """A TurnBuilder with the same settings as Runtime.resume_builder, but the batch's own callbacks."""
    cfg = rt.cfg
    builder = TurnBuilder(cfg.id, rt.feed, set(rt.voices), rt.next_id, rt.side_of, on_open, on_close,
                          participant_parties=cfg.participant_parties,
                          moderator=None if cfg.uk_commons else cfg.chair, speaker_cues=cfg.speaker_cues,
                          cjk_silence_gap=0, voice_policy=cfg.effective_voice_policy,
                          participant_roles={p["name"]: p["role"] for p in cfg.participants if p.get("role")},
                          unknown_label="Unidentified member" if cfg.uk_commons else "Unidentified speaker",
                          voice_numbers=getattr(rt, "voice_numbers", None))
    builder.script = list(cfg.script)
    return builder


async def build_turns(rt, segments: list[dict], last_t: float) -> list[tuple[dict, Turn]]:
    closed: list[tuple[dict, Turn]] = []
    # TurnBuilder times a turn by when its words start. Live words are short; a batch segment can last half a
    # minute, so a turn really ends where its last segment ends.
    ends: dict[float, float] = {}
    for seg in segments:
        ends[seg["start"]] = max(ends.get(seg["start"], seg["end"]), seg["end"])

    async def on_open(turn: Turn):
        await rt.ensure_profile(turn.who)

    async def on_close(event: dict, turn: Turn):
        if turn.segments:
            turn.t_end = max(turn.t_end, *(ends.get(s.t, s.t) for s in turn.segments))
            event["t_end"] = round(turn.t_end, 1)
        closed.append((event, turn))

    builder = make_builder(rt, on_open, on_close)
    prev_end: float | None = None
    for seg in segments:
        if (prev_end is not None and CJK_SILENCE_GAP > 0
                and seg["start"] - prev_end >= CJK_SILENCE_GAP):
            await builder.advance(seg["start"])
            if builder.active is not None and is_cjk(builder.active.text):
                await builder.close("silence", prev_end)
        builder.add(seg["speaker"], seg["text"], seg["start"])
        await builder.advance(seg["end"])
        prev_end = max(prev_end, seg["end"]) if prev_end is not None else seg["end"]
    await builder.flush(last_t, "end of recording")
    return closed


async def analyse_turns(rt, closed: list[tuple[dict, Turn]], on_progress=None) -> None:
    """Publish the turns, then run block 2 (claims) four at a time and the reader strictly in order."""
    rt.coverage = merge_spans([*rt.coverage, *turn_spans(ev for ev, _ in closed)])
    rt.status()
    for ev, turn in closed:
        rt.turns.append(ev)
        rt.stats["turns"] = len(rt.turns)
        rt.publish(ev)
        rt.analyzer.observe(ev)
        await rt.ensure_profile(turn.who)

    n = len(closed)
    if getattr(rt, "draft", None) is not None:
        rt.draft.validate_turns(n)  # avoid paid analysis if a reviewed passage no longer matches
    done = {"analysed": 0, "read": 0}

    async def tick(kind: str):
        done[kind] += 1
        await _report(on_progress, "analysing", _lerp(P_ANALYSE, (done["analysed"] + done["read"]) / (2 * n)),
                      f"Analysing turns: {done['analysed']}/{n} checked for claims, {done['read']}/{n} read")

    sem = asyncio.Semaphore(ANALYSE_CONCURRENCY)

    async def analyse_one(ev: dict):
        async with sem:
            try:
                await rt.analyse(ev)
            except Exception as error:      # Runtime.analyse already reports its own failures; be safe anyway
                rt.fail_phase("claims", error, ev["id"])
                log.warning("batch analysis failed for %s: %s", ev.get("id"), error)
        await tick("analysed")

    async def read_all():
        for ev, _ in closed:          # in order: Reader keeps a rolling summary of the sitting
            try:
                await rt.read(ev)
            except Exception as error:
                rt.fail_phase("reading", error, ev["id"])
                log.warning("batch reading failed for %s: %s", ev.get("id"), error)
            await tick("read")

    await asyncio.gather(read_all(), *(analyse_one(ev) for ev, _ in closed))


# ------------------------------------------------------------------------------------------ 4a. portraits
def face_filename(speaker_id: str) -> str:
    """Same rule as server._face_filename: one safe path segment ("cluster:speaker_1" -> "cluster_speaker_1")."""
    return re.sub(r"[^\w.-]+", "_", speaker_id).strip("._") or "speaker"


async def _has_video_stream(path: Path) -> bool:
    code, out, _ = await _run(_ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=codec_type", "-of", "csv=p=0", str(path))
    return code == 0 and "video" in out


async def _frame(source: Path, t: float, target: Path) -> bytes | None:
    code, _, _ = await _run(_ffmpeg(), "-loglevel", "error", "-y", "-ss", f"{max(0.0, t):.2f}", "-i", str(source),
                            "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "3", str(target))
    if code != 0 or not target.is_file():
        return None
    data = target.read_bytes()
    return data or None


async def _frame_size(path: Path) -> tuple[int, int] | None:
    code, out, _ = await _run(_ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=width,height", "-of", "csv=p=0:s=x", str(path))
    try:
        w, h = (int(v) for v in out.strip().split("x")[:2])
    except ValueError:
        return None
    return (w, h) if code == 0 and w > 0 and h > 0 else None


async def crop_face(frame: Path, seat: dict, target: Path) -> bytes | None:
    """A 320x320 JPEG around the face, cropped like the browser does (web/app.js videoPhoto)."""
    size = await _frame_size(frame)
    if not size:
        return None
    w, h = size
    side = int(min(w, h, seat["h"] * h * 2.1))
    if side < 16:
        return None
    sx = int(min(w - side, max(0, seat["x"] * w - side / 2)))
    sy = int(min(h - side, max(0, seat["y"] * h - side * 0.55)))
    code, _, _ = await _run(_ffmpeg(), "-loglevel", "error", "-y", "-i", str(frame),
                            "-vf", f"crop={side}:{side}:{sx}:{sy},scale=320:320", "-q:v", "3", str(target))
    if code != 0 or not target.is_file():
        return None
    data = target.read_bytes()
    return data if 0 < len(data) <= MAX_FACE_BYTES else None


def _portrait_candidates(rt, closed: list[tuple[dict, Turn]]) -> list[tuple[str, str | None, dict]]:
    """Up to MAX_PORTRAITS speakers without a photo: (speaker id, name to tell the model, their longest turn)."""
    longest: dict[str, dict] = {}
    names: dict[str, str | None] = {}
    for ev, turn in closed:
        who = turn.who
        key = who.key
        if who.kind == "chair" or ev.get("side") == "chair" or not key or key == "unknown":
            continue
        profile = rt.speaker_profiles.get(key) or {}
        if profile.get("photo") or who.name in rt.cfg.portraits:
            continue
        if key not in longest:
            names[key] = None if is_unknown_speaker_key(key) else who.name
        best = longest.get(key)
        if best is None or ev["t_end"] - ev["t_start"] > best["t_end"] - best["t_start"]:
            longest[key] = ev
    return [(key, names[key], longest[key]) for key in list(longest)[:MAX_PORTRAITS]]


async def _portrait(rt, camera, source: Path, workdir: Path, speaker_id: str, who: str | None, ev: dict) -> bool:
    mid = (ev["t_start"] + ev["t_end"]) / 2
    paths, frames = [], []
    radius = min(0.45, (ev["t_end"] - ev["t_start"]) / 4)
    for i, t in enumerate((mid - radius, mid, mid + radius)):
        path = workdir / f"frame_{face_filename(speaker_id)}_{i}.jpg"
        data = await _frame(source, max(0.0, t), path)
        if data:
            paths.append(path)
            frames.append(data)
    if not frames:
        return False
    server = _server()
    exclude = []
    if not rt.cfg.review_recorded_speakers and server is not None and hasattr(server, "_other_speaker_faces"):
        try:
            exclude = server._other_speaker_faces(rt, speaker_id)
        except Exception as error:
            log.debug("no excluded faces for %s: %s", speaker_id, error)
    found = await camera.locate_video(frames, who=who, **({"exclude": exclude} if exclude else {}))
    if not rt.cfg.review_recorded_speakers and is_unknown_speaker_key(speaker_id) and found.get("chyron"):
        # a chyron naming someone already known proves the camera shows them, not this anonymous voice
        cleaned = camera.clean_chyron(found["chyron"])
        if (cleaned and cleaned["confidence"] >= camera.CHYRON_MIN_CONFIDENCE
                and name_key(cleaned["name"]) in rt._known_name_keys()):
            found = {**found, "speaking_visible": False, "seat": None, "best_frame": None}
    if len(frames) >= 2 and found.get("speaking_visible") and found.get("chyron"):
        rt._maybe_publish_chyron(speaker_id, found["chyron"], turn=ev, at=mid)
    seat = found.get("seat")
    if not (found.get("speaking_visible") and seat):
        return False
    best = found.get("best_frame")
    frame = paths[best if isinstance(best, int) and 0 <= best < len(paths) else len(paths) - 1]
    sid = "".join(c for c in rt.cfg.id if c.isalnum() or c == "-")
    filename = face_filename(speaker_id)
    crop = await crop_face(frame, seat, workdir / f"face_{filename}.jpg")
    if not crop:
        return False
    if getattr(rt, "draft", None) is not None:
        rt.draft.faces[f"{filename}.jpg"] = crop
        photo = f"/faces/{sid}/{rt.draft.face_version}/{quote(filename, safe='')}.jpg"
    else:
        folder = FACES_DIR / sid
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{filename}.jpg").write_bytes(crop)
        photo = f"/faces/{sid}/{quote(filename, safe='')}.jpg?v={int(time.time() * 1000)}"
    rt.publish({"type": "speaker", "id": speaker_id, "photo": photo, "photo_source": "video"})
    rt._remember_profile(speaker_id, {"photo": photo, "photo_source": "video"})
    return True


async def find_portraits(rt, closed: list[tuple[dict, Turn]], workdir: Path, on_progress=None) -> int:
    """Best effort: a photo from the recording for each speaker who has none. Never fails the batch."""
    try:
        from . import camera
        if rt.cfg.mic or rt.cfg.tab_audio or os.getenv("DESPATCH_VIDEO_VISION", "1") == "0":
            return 0
        if camera._client is None and not os.getenv("MISTRAL_API_KEY"):
            return 0
        source = rt.cfg.video_path
        if not await _has_video_stream(source):
            return 0
        candidates = _portrait_candidates(rt, closed)
        saved = 0
        for i, (speaker_id, who, ev) in enumerate(candidates):
            await _report(on_progress, "portraits", _lerp(P_PORTRAITS, i / len(candidates)),
                          f"Finding faces {i + 1}/{len(candidates)}")
            try:                       # one at a time: each saved face is shown as "not this one" to the next
                saved += await _portrait(rt, camera, source, workdir, speaker_id, who, ev)
            except Exception as error:
                log.warning("batch portrait failed for %s: %s", speaker_id, error)
        return saved
    except Exception as error:
        log.warning("batch portraits skipped: %s", error)
        return 0


# ----------------------------------------------------------------------------------------- 4b. fact-checks
def _check_totals(events: list[dict]) -> dict:
    state = ClaimState()
    for ev in events:
        if ev.get("type") in ("session.reset", "evidence.cutoff", "claim", "claim.retract", "check"):
            state.apply_evidence(ev)
    return check_totals(state.claims, state.checks)


def check_progress(events: list[dict]) -> tuple[int, int]:
    """(checkable claims with a final verdict, checkable claims) in these hub events."""
    counts = _check_totals(events)
    return counts["checks_done"], counts["checks_total"]


async def wait_for_checks(rt, hub_events_fn, on_progress=None) -> None:
    if os.getenv("DESPATCH_FACTCHECK", "1") == "0":
        return
    if getattr(rt, "draft", None) is not None:
        await _report(on_progress, "factchecking", P_CHECKS[0], "Verifying the new analysis")
        await rt.draft.verify(rt)
        return
    events = _session_events(rt, hub_events_fn)
    if events is None:
        return
    counts = _check_totals(events)
    deadline = time.monotonic() + float(os.getenv("DESPATCH_BATCH_CHECK_WAIT_S", "25"))
    while counts["checks_pending"] > counts["checks_deferred"] + counts["checks_failed"]:
        done, total = counts["checks_done"], counts["checks_total"]
        await _report(on_progress, "factchecking", _lerp(P_CHECKS, done / total), f"Fact-checking {done}/{total}")
        if time.monotonic() >= deadline:
            return
        await asyncio.sleep(0.5)
        counts = _check_totals(_session_events(rt, hub_events_fn) or [])


# -------------------------------------------------------------------------------------------- 5. briefing
def build_briefing_material(rt, events: list[dict]) -> tuple[str, list[dict]]:
    """The material for reader.write_briefing (same as POST /live/briefing) and the sorted turns it covers."""
    return _briefing_material(rt, _fold(events))


def _briefing_material(rt, st: dict) -> tuple[str, list[dict]]:
    turns = sorted(attributed_turns(st, rt.cfg).values(), key=lambda t: t["t_start"])
    start = utc(rt.cfg.clip_start_utc)
    tz = _session_tz(rt.cfg.timezone)

    def hhmm(t: float) -> str:
        return (start + timedelta(seconds=t)).astimezone(tz).strftime("%H:%M")

    lines = []
    by_turn = {}
    for claim in st["claims"].values():
        by_turn.setdefault(claim["turn_id"], []).append(claim)
    for t in turns:
        if t["side"] == "chair":
            continue
        ins = st["insights"].get(t["id"], {})
        pts = st["points"].get(t["id"], {})
        claims = by_turn.get(t["id"], ())
        speaker, party = t["speaker"], t.get("party") or ""
        lines.append(f"[{hhmm(t['t_start'])}] turn_id={t['id']} {speaker}{' (' + t['role'] + ')' if t.get('role') else ''}, {party}")
        if ins.get("headline"):
            lines.append(f"  headline: {ins['headline']}")
        if ins.get("answer") in ("partial", "not_addressed"):
            lines.append(f"  answer: {ins['answer']} ({ins.get('answer_note', '')})")
        if ins.get("position") not in (None, "unclear", "not_stated"):
            lines.append(f"  position: {ins['position']} ({ins.get('position_reason', '')})")
        for c in claims:
            k = st["checks"].get(c["id"])
            verdict = ""
            if check_stage(k) == "done" and k["status"] != "unverified":
                verdict = f" [fact-check: {k['status']}: {k.get('conclusion') or k.get('summary', '')}]"
            lines.append(f"  - {pts.get(c['id'], {}).get('point') or c['argument']}{verdict}")
        lines.append(f"  speech: {t['text'][:SPEECH_LIMIT]}")
    for d in st["divisions"].values():
        if d.get("status") == "result":
            lines.append(f"[{d['utc'][11:16]}] Division: {d['title']}: Ayes {d['ayes']}, Noes {d['noes']}")
    return "\n".join(lines), turns


async def build_briefing_event(rt, st: dict) -> dict:
    """Write the briefing (10-20 s) and return its event, ready to publish."""
    from .reader import write_briefing
    material, turns = _briefing_material(rt, st)
    version = snapshot(st, rt.cfg)
    started = time.perf_counter()
    out = await write_briefing(rt.reader, material)
    draft = anchored_briefing(out.model_dump(), {t["id"]: t for t in turns}, rt.cfg.source_language, generated=True)
    return {"type": "briefing", "id": "briefing", "session": rt.cfg.id, "turns": len(turns), **version,
            "until": round(turns[-1]["t_end"], 1) if turns else 0.0,
            "seconds": round(time.perf_counter() - started, 1), **draft}


async def write_batch_briefing(rt, hub_events_fn=None, briefing_builder=None, *, retry=False) -> bool:
    """The end-of-sitting briefing. A failure is logged, never raised: the transcript, claims and checks stay."""
    try:
        if briefing_builder is not None:
            await briefing_builder(rt)
            return True
        async with rt.briefing_lock:
            events = _session_events(rt, hub_events_fn)
            if events is None:
                log.warning("%s: no hub events, briefing skipped", rt.cfg.id)
                return False
            st = _fold(events)
            if not retry and st["briefing"] and st["briefing"].get("input_hash") == input_hash(st, rt.cfg):
                return True
            event = await build_briefing_event(rt, st)
            latest = _fold(_session_events(rt, hub_events_fn) or [])
            if rt.retired or event["input_hash"] != input_hash(latest, rt.cfg):
                if not rt.retired:
                    rt.publish({"type": "analysis.failed", "phase": "briefing", "retryable": True})
                log.warning("%s: inputs changed during writing, briefing skipped", rt.cfg.id)
                return False
            rt.publish(event)
            return True
    except Exception as error:
        rt.fail_phase("briefing", error)
        log.warning("%s: batch briefing failed: %s", rt.cfg.id, error)
        return False


async def retry_failed_phases(rt, on_progress=None) -> dict:
    """Retry a snapshot of transient failures once, in turn order, before any failed briefing."""
    state = rt.event_hub.sessions[rt.cfg.id]
    pending = [key for key, retryable in state.failures.items() if retryable]
    pending.sort(key=lambda key: (key[0] == "briefing", state.turns.get(key[1], {}).get("t_start", 0), key[0]))
    retried = 0
    for phase, tid in pending:
        if rt.retired or not state.failures.get((phase, tid)):
            continue
        await _report(on_progress, "briefing" if phase == "briefing" else "analysing",
                      retried / len(pending), f"Retrying {phase}")
        retried += 1
        try:
            if phase == "claims":
                await rt.analyse(state.turns[tid])
            elif phase == "reading":
                await rt.read(state.turns[tid], retry=True)
            elif phase == "points":
                claims = [c for c in state.claims.values() if c.get("turn_id") == tid]
                await rt.write_points(state.turns[tid], claims)
            elif phase == "briefing":
                await write_batch_briefing(rt, retry=True)
        except Exception as error:
            rt.fail_phase(phase, error, tid)
    return {"session": rt.cfg.id, "retried": retried, "turns": len(state.turns),
            "claims": len(state.claims), "briefing": bool(state.briefing)}


# ---------------------------------------------------------------------------------------------- the batch
BILL_PRELOAD_WAIT_S = float(os.getenv("DESPATCH_BILL_PRELOAD_WAIT_S", "20"))


async def wait_for_bills(rt, timeout: float | None = None) -> None:
    """Wait (bounded) for `rt.bills_ready`. Its timeout, failure or cancellation never aborts the batch; only the
    batch task's own cancellation propagates. The warm-up itself is shielded and keeps running."""
    task = getattr(rt, "bills_ready", None)
    if task is None:
        return
    try:
        await asyncio.wait_for(asyncio.shield(task), BILL_PRELOAD_WAIT_S if timeout is None else timeout)
    except TimeoutError:
        log.info("%s: Bill preload still running; checking with what is indexed", rt.cfg.id)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
        log.info("%s: Bill preload was cancelled; checking with what is indexed", rt.cfg.id)
    except Exception as error:  # noqa: BLE001
        log.warning("%s: Bill preload failed (%s); checking with what is indexed", rt.cfg.id, type(error).__name__)


async def run_batch_analysis(
    rt,
    *,
    on_progress=None,
    portraits: bool = True,
    auto_briefing: bool = True,
    client=None,
    hub_events_fn=None,
    briefing_builder=None,
) -> dict:
    """Analyse the whole recording of `rt` (a server.Runtime) at once and publish everything a live run would.

    on_progress: callable(stage, progress 0-1, message), sync or async. Stages: extracting_audio, transcribing,
        analysing, portraits, factchecking, briefing, done.
    client: a Mistral client (tests inject a fake); by default one is made from MISTRAL_API_KEY.
    hub_events_fn: returns the hub events (for this session); by default server.hub.events when loaded.
    briefing_builder: async callable(rt) that writes and publishes the briefing instead of the built-in one.
    Returns {"session", "turns" (turns made by this batch), "claims", "briefing" (whether one was written)}.
    """
    cfg = rt.cfg
    if not cfg.video or not cfg.video_path.exists():
        raise FileNotFoundError("Recording file is missing.")
    started = time.perf_counter()
    tmp = tempfile.TemporaryDirectory(prefix="despatch_batch_", ignore_cleanup_errors=True)
    workdir = Path(tmp.name)
    try:
        # 1. audio
        await _report(on_progress, "extracting_audio", P_EXTRACT[0], "Extracting audio")
        chunks = await extract_audio_chunks(cfg.video_path, workdir)
        await _report(on_progress, "extracting_audio", P_EXTRACT[1],
                      f"Audio ready ({len(chunks)} part{'s' if len(chunks) != 1 else ''})")

        # 2. transcript
        if client is None:
            from mistralai.client import Mistral
            client = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        segments = await transcribe_chunks(rt, chunks, client, on_progress)
        last_t = max((s["end"] for s in segments), default=0.0)
        # The Bill warm-up ran alongside transcription: give it a bounded moment before claims are checked.
        await wait_for_bills(rt)

        # 3. turns, claims and readings
        await _report(on_progress, "analysing", P_ANALYSE[0], "Building turns")
        if rt.feed:
            await rt.reveal(last_t)
        closed = await build_turns(rt, segments, last_t)
        rt.stats["position"] = round(last_t, 1)
        if closed:
            await analyse_turns(rt, closed, on_progress)
        # A cancelled batch must not publish coverage for turns it never saved.
        rt.record_audio([[offset, offset + length] for _, offset, length in chunks if length])
        if getattr(rt, "draft", None) is not None:
            rt.draft.validate_turns(len(closed))  # skip portraits, checks and briefing after a failed pass
        await _report(on_progress, "analysing", P_ANALYSE[1], f"Analysed {len(closed)} turns")

        # 4. portraits and fact-checks
        if portraits and closed:
            await find_portraits(rt, closed, workdir, on_progress)
        await _report(on_progress, "portraits", P_PORTRAITS[1], "Faces done")
        await wait_for_checks(rt, hub_events_fn, on_progress)
        counts = _check_totals(_session_events(rt, hub_events_fn) or [])
        pending = counts["checks_pending"]
        await _report(on_progress, "factchecking", P_CHECKS[1],
                      f"Pending checks · {pending}" if pending else "Fact-checks done")

        # 5. briefing
        briefed = False
        speaking = [t for t in rt.turns if t.get("side") != "chair"]
        if auto_briefing and len(speaking) >= 2:
            await _report(on_progress, "briefing", P_BRIEFING[0], "Writing the briefing")
            briefed = await write_batch_briefing(rt, hub_events_fn, briefing_builder)
        rt.status()
        log.info("%s: batch analysis of %d segments -> %d turns, %d words in %.0f s", cfg.id, len(segments),
                 len(closed), sum(token_count(ev["text"]) for ev, _ in closed), time.perf_counter() - started)
        state = rt.event_hub.sessions.get(cfg.id)
        incomplete = pending or (state and state.failures) or (auto_briefing and len(speaking) >= 2 and not briefed)
        await _report(on_progress, "done", 1.0, "Partial analysis" if incomplete else "Analysis complete")
        return {"session": cfg.id, "turns": len(closed), "claims": rt.stats.get("claims", 0), "briefing": briefed}
    finally:
        tmp.cleanup()
