"""Where a sitting's files live, and the archive index the library and search read.

`MediaStore` owns the files on disk: the recording under _local/video/, its poster frame under
_local/thumbs/ (kept apart so the video folder only ever holds video), the saved faces and the
imported sitting's JSON.

`ArchiveIndex` is a small SQLite file (WAL, FTS5 when compiled in) with one summary row per sitting
and a full-text table of sittings, claims and turns. It is filled from the hub's event log and only
ever re-reads the sittings that new events touched, so opening the library stays cheap however
long the log grows.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from despatch.live import sessions
from despatch.live.sessions import ROOT, SessionConfig
from despatch.live.turns import is_unknown_speaker_key

log = logging.getLogger(__name__)

THUMBS_DIR = ROOT / "_local/thumbs"
FACES_DIR = ROOT / "_local/faces"

VERDICTS = ("supported", "contradicted", "misleading", "context", "unverified", "checking")
_SLUG_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]")
_WORD = re.compile(r"\w+", re.UNICODE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_session_slug(session_id: str) -> str:
    """A file-name stem for a sitting id: letters, digits, '-' and '_' only, never empty or a path.

    An id that is already safe is returned unchanged; anything rewritten gets a short hash so two
    different ids never share a file.
    """
    raw = str(session_id or "")
    slug = _SLUG_UNSAFE.sub("-", raw).strip("-_")[:96]
    if slug == raw and slug:
        return slug
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    return f"{slug}-{digest}" if slug else f"session-{digest}"


_static_paths_added = False


def _which_with_static(name: str) -> str | None:
    global _static_paths_added
    found = shutil.which(name)
    if found:
        return found
    if not _static_paths_added:
        _static_paths_added = True
        try:
            import static_ffmpeg
            static_ffmpeg.add_paths()
        except Exception as error:  # not installed, or its download failed
            log.debug("static_ffmpeg unavailable: %s", error)
            return None
        return shutil.which(name)
    return None


def _ffmpeg_bin() -> str | None:
    return _which_with_static("ffmpeg")


def _ffprobe_bin() -> str | None:
    return _which_with_static("ffprobe")


async def _run(args: list[str], timeout: float) -> tuple[int, bytes, bytes] | None:
    """Run a command without a shell; None when it cannot start or runs past `timeout`."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except (OSError, ValueError) as error:
        log.debug("cannot run %s: %s", args[0], error)
        return None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return None
    return proc.returncode if proc.returncode is not None else -1, out, err


class MediaStore:
    """The files that belong to a sitting, and the ffmpeg work done on them."""

    def __init__(self, *, video_dir: Path | None = None, thumbs_dir: Path | None = None,
                 faces_dir: Path | None = None, sessions_dir: Path | None = None):
        self._video_dir = Path(video_dir) if video_dir is not None else None
        self._thumbs_dir = Path(thumbs_dir) if thumbs_dir is not None else None
        self._faces_dir = Path(faces_dir) if faces_dir is not None else None
        self._sessions_dir = Path(sessions_dir) if sessions_dir is not None else None

    # Read the module globals at call time, so tests that patch sessions.VIDEO_DIR / IMPORTED work.
    @property
    def video_dir(self) -> Path:
        return self._video_dir if self._video_dir is not None else sessions.VIDEO_DIR

    @property
    def thumbs_dir(self) -> Path:
        return self._thumbs_dir if self._thumbs_dir is not None else THUMBS_DIR

    @property
    def faces_dir(self) -> Path:
        return self._faces_dir if self._faces_dir is not None else FACES_DIR

    @property
    def sessions_dir(self) -> Path:
        return self._sessions_dir if self._sessions_dir is not None else sessions.IMPORTED

    # -- thumbnails -------------------------------------------------------------------
    def thumb_path(self, session_id: str) -> Path:
        return self.thumbs_dir / f"{safe_session_slug(session_id)}.jpg"

    def thumb_url(self, session_id: str) -> str:
        return f"/thumbs/{safe_session_slug(session_id)}.jpg"

    def resolve_thumb_url(self, session_id: str) -> str | None:
        try:
            path = self.thumb_path(session_id)
            if path.is_file() and path.stat().st_size > 0:
                return self.thumb_url(session_id)
        except OSError:
            pass
        return None

    async def probe_duration(self, media_path: Path) -> float | None:
        """Length of a recording in seconds, or None when it is missing or not readable media."""
        try:
            media_path = Path(media_path)
            if not media_path.is_file() or media_path.stat().st_size == 0:
                return None
        except (OSError, TypeError, ValueError):
            return None
        probe = _ffprobe_bin()
        if probe:
            res = await _run([probe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)], 5.0)
            if res is not None:
                code, out, _ = res
                if code == 0:
                    for line in out.decode("utf-8", "replace").split():
                        try:
                            value = float(line)
                        except ValueError:
                            continue
                        if value > 0 and value == value and value != float("inf"):
                            return round(value, 3)
                return None
        ff = _ffmpeg_bin()
        if not ff:
            return None
        res = await _run([ff, "-hide_banner", "-nostdin", "-i", str(media_path)], 5.0)
        if res is None:
            return None
        match = _DURATION_RE.search(res[2].decode("utf-8", "replace"))
        if not match:
            return None
        hours, minutes, seconds = int(match.group(1)), int(match.group(2)), float(match.group(3))
        value = hours * 3600 + minutes * 60 + seconds
        return round(value, 3) if value > 0 else None

    async def extract_thumbnail(self, media_path: Path, session_id: str, seek_s: float = 2.0) -> str | None:
        """Save a poster frame (at most 640 px wide) and return its URL, or None. Never raises."""
        part: Path | None = None
        try:
            media_path = Path(media_path)
            if not media_path.is_file():
                return None
            ff = _ffmpeg_bin()
            if not ff:
                return None
            safe = safe_session_slug(session_id)
            thumbs = self.thumbs_dir
            thumbs.mkdir(parents=True, exist_ok=True)
            final = thumbs / f"{safe}.jpg"
            part = thumbs / f".{safe}.jpg.part"
            seeks = [max(0.0, float(seek_s or 0.0))]
            if seeks[0] > 0:
                seeks.append(0.0)
            for seek in seeks:
                with contextlib.suppress(OSError):
                    part.unlink()
                res = await _run([ff, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                                  "-ss", f"{seek:.3f}", "-i", str(media_path), "-frames:v", "1",
                                  "-vf", "scale='min(640,iw)':-2", "-q:v", "4",
                                  "-c:v", "mjpeg", "-f", "mjpeg", str(part)], 20.0)
                if res is not None and res[0] == 0 and part.is_file() and part.stat().st_size > 0:
                    part.replace(final)
                    return f"/thumbs/{safe}.jpg"
            return None
        except Exception as error:
            log.debug("thumbnail failed for %s: %s", session_id, error)
            return None
        finally:
            if part is not None:
                with contextlib.suppress(OSError):
                    part.unlink()

    # -- deleting ---------------------------------------------------------------------
    @staticmethod
    def recording_scope(cfg: SessionConfig, other_cfgs: list[SessionConfig]) -> str:
        if not cfg.video:
            return "none"
        if any(other.video == cfg.video for other in other_cfgs if other.id != cfg.id):
            return "shared"
        return "exclusive"

    def delete_session_files(self, cfg: SessionConfig, other_cfgs: list[SessionConfig]) -> None:
        """Remove the archive entry first. Only attempt media cleanup if that succeeds."""
        (self.sessions_dir / f"{cfg.id}.json").unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            self.thumb_path(cfg.id).unlink(missing_ok=True)
        faces_name = "".join(c for c in cfg.id if c.isalnum() or c == "-")
        if faces_name:
            faces = self.faces_dir / faces_name
            if faces.exists():
                shutil.rmtree(faces, ignore_errors=True)
        if self.recording_scope(cfg, other_cfgs) != "exclusive":
            return
        try:
            root = self.video_dir.resolve()
            target = (self.video_dir / cfg.video).resolve()
        except (OSError, RuntimeError):
            return
        if target == root or root not in target.parents:
            return
        with contextlib.suppress(OSError):
            if target.is_file():
                target.unlink()


# ------------------------------------------------------------------------------------ the archive index
def _merged_coverage(turns: list[dict]) -> float:
    spans = sorted([float(t["t_start"]) - 2, float(t["t_end"]) + 2] for t in turns)
    merged: list[list[float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 15:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return round(sum(max(0.0, b) - max(0.0, a) for a, b in merged), 1)


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coverage_pct(resume_at: float, duration_s: float | None, turns: int, has_briefing: bool) -> int:
    if duration_s and duration_s > 0:
        return min(100, max(0, round((resume_at / duration_s) * 100)))
    return 100 if turns > 0 and has_briefing else 0


def _status(*, turns: int, has_briefing: bool, duration_s: float | None, coverage_pct: int,
            active: bool = False) -> str:
    if active:
        return "analysing"
    if turns == 0:
        return "empty"
    if has_briefing or (duration_s and coverage_pct >= 90):
        return "complete"
    return "partial"


def _cfg_sig(cfg: SessionConfig | None) -> str | None:
    if cfg is None:
        return None
    return json.dumps([cfg.title, cfg.briefing, cfg.question, cfg.house, cfg.date, cfg.source_language,
                       cfg.workspace_id, dict(cfg.portraits), cfg.chair], ensure_ascii=False, sort_keys=True)


def _fts_query(query: str) -> str:
    """Every word of the query as a quoted prefix term, so no punctuation reaches FTS5 syntax."""
    terms = []
    for word in _WORD.findall(query or ""):
        word = word.replace('"', "")
        if word:
            terms.append(f'"{word}"*')
    return " ".join(terms)


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ArchiveIndex:
    """Summary per sitting plus full-text search over sittings, claims and turns."""

    def __init__(self, db_path: Path | str | None = None):
        self._lock = threading.RLock()
        if db_path is None:
            db_path = ROOT / "_local/archive.sqlite3"
        if str(db_path) == ":memory:":
            self._db = sqlite3.connect(":memory:", check_same_thread=False)
        else:
            path = Path(db_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(path), check_same_thread=False)
            with contextlib.suppress(sqlite3.DatabaseError):
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.row_factory = sqlite3.Row
        self._synced_hub_id: int | None = None
        self._synced_seq = 0
        self._speakers: dict[str, dict[str, dict]] = {}   # session -> speaker key -> profile
        self._cfg_sigs: dict[str, str | None] = {}
        self._deleted_sessions: set[str] = set()
        self.fts = False
        self._create_schema()

    # -- schema -----------------------------------------------------------------------
    def _create_schema(self) -> None:
        with self._lock, self._db:
            self._db.execute("""CREATE TABLE IF NOT EXISTS session_meta (
                session_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL DEFAULT 'default',
                duration_s REAL, thumbnail TEXT, updated_at TEXT)""")
            self._db.execute("""CREATE TABLE IF NOT EXISTS session_summary (
                session_id TEXT PRIMARY KEY, hub_seq INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'empty', coverage_s REAL NOT NULL DEFAULT 0.0,
                coverage_pct INTEGER NOT NULL DEFAULT 0, resume_at REAL NOT NULL DEFAULT 0.0,
                turns INTEGER NOT NULL DEFAULT 0, claims INTEGER NOT NULL DEFAULT 0,
                checks_done INTEGER NOT NULL DEFAULT 0, checks_total INTEGER NOT NULL DEFAULT 0,
                verdicts_json TEXT NOT NULL DEFAULT '{}', has_briefing INTEGER NOT NULL DEFAULT 0,
                headline TEXT NOT NULL DEFAULT '', speakers_json TEXT NOT NULL DEFAULT '[]',
                topics_json TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL DEFAULT '')""")
            # What a search result shows, kept beside the text index (FTS5 rows hold only text).
            self._db.execute("""CREATE TABLE IF NOT EXISTS search_items (
                session_id TEXT NOT NULL, kind TEXT NOT NULL, item_id TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}', PRIMARY KEY (session_id, kind, item_id))""")
            try:
                self._db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS search_docs USING fts5(
                    session_id UNINDEXED, kind UNINDEXED, item_id UNINDEXED, title, speaker, body,
                    verdict UNINDEXED, t_audio UNINDEXED, lang UNINDEXED,
                    tokenize = 'unicode61 remove_diacritics 2')""")
                self.fts = True
            except sqlite3.OperationalError as error:
                log.info("FTS5 unavailable, archive search falls back to LIKE: %s", error)
                self._db.execute("""CREATE TABLE IF NOT EXISTS search_docs (
                    session_id TEXT, kind TEXT, item_id TEXT, title TEXT, speaker TEXT, body TEXT,
                    verdict TEXT, t_audio REAL, lang TEXT)""")
                self._db.execute("CREATE INDEX IF NOT EXISTS search_docs_session ON search_docs(session_id)")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- media meta -------------------------------------------------------------------
    def set_media_meta(self, session_id: str, *, duration_s: float | None = None, thumbnail: str | None = None,
                       workspace_id: str = "default") -> None:
        """Record what is known about a sitting's media; a None value keeps what was stored."""
        with self._lock, self._db:
            self._db.execute(
                """INSERT INTO session_meta (session_id, workspace_id, duration_s, thumbnail, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET
                     workspace_id = excluded.workspace_id,
                     duration_s = COALESCE(excluded.duration_s, session_meta.duration_s),
                     thumbnail = COALESCE(excluded.thumbnail, session_meta.thumbnail),
                     updated_at = excluded.updated_at""",
                (session_id, workspace_id or "default", duration_s, thumbnail, _now()))

    def get_media_meta(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM session_meta WHERE session_id = ?", (session_id,)).fetchone()
        return dict(row) if row else None

    # -- syncing from the hub ---------------------------------------------------------
    def _clear_derived(self) -> None:
        with self._db:
            self._db.execute("DELETE FROM session_summary")
            self._db.execute("DELETE FROM search_docs")
            self._db.execute("DELETE FROM search_items")
        self._speakers.clear()
        self._cfg_sigs.clear()

    def _note_speaker_events(self, events: list[dict]) -> None:
        for ev in events:
            sid = ev.get("session")
            kind = ev.get("type")
            if not sid:
                continue
            if kind == "session.reset":
                self._speakers.pop(sid, None)
            elif kind == "speaker" and ev.get("id"):
                cache = self._speakers.setdefault(sid, {})
                prof = cache.get(ev["id"], {})
                cache[ev["id"]] = {**prof, **{k: v for k, v in ev.items() if v not in (None, "", [])},
                                   "_from_speaker": True}
            elif kind == "turn" and ev.get("speaker_key"):
                cache = self._speakers.setdefault(sid, {})
                prof = cache.setdefault(ev["speaker_key"], {"id": ev["speaker_key"]})
                if not prof.get("_from_speaker"):
                    for key in ("speaker", "party", "member_id"):
                        if ev.get(key) not in (None, ""):
                            prof["name" if key == "speaker" else key] = ev[key]
                if ev.get("side") == "chair":
                    prof["_chair"] = True

    def _session_state(self, hub, sid: str):
        state = getattr(hub, "sessions", {}).get(sid) if hub is not None else None
        if state is not None and hasattr(state, "turns"):
            return state
        from despatch.hub.store import SessionState
        state = SessionState(sid)
        for ev in (getattr(hub, "events", None) or []):
            if ev.get("session") == sid and isinstance(ev.get("type"), str):
                with contextlib.suppress(Exception):
                    state.apply(ev)
        return state

    def sync_from_hub(self, hub, cfgs: dict[str, SessionConfig]) -> None:
        """Bring summaries and search rows up to date, re-reading only sittings with new events."""
        with self._lock:
            events = list(getattr(hub, "events", None) or []) if hub is not None else []
            seq = int(getattr(hub, "seq", len(events)) or 0) if hub is not None else 0
            hub_id = id(hub) if hub is not None else None
            if hub_id != self._synced_hub_id or seq < self._synced_seq:
                self._clear_derived()
                self._synced_seq = 0
                self._synced_hub_id = hub_id
            new_events = events[self._synced_seq:seq]
            self._note_speaker_events(new_events)
            touched = {ev.get("session") for ev in new_events if ev.get("session")}
            known = {r[0] for r in self._db.execute("SELECT session_id FROM session_summary")}
            cfgs_map = cfgs or {}
            for sid, cfg in cfgs_map.items():
                self._deleted_sessions.discard(sid)
                if sid not in known or self._cfg_sigs.get(sid) != _cfg_sig(cfg):
                    touched.add(sid)
            if touched:
                with self._db:
                    for sid in sorted(touched):
                        if sid in self._deleted_sessions and sid not in cfgs_map:
                            continue
                        self._index_session(sid, self._session_state(hub, sid), cfgs_map.get(sid), seq)
            self._synced_seq = seq

    def _delete_derived_rows(self, session_id: str) -> None:
        self._db.execute("DELETE FROM session_summary WHERE session_id = ?", (session_id,))
        self._db.execute("DELETE FROM search_docs WHERE session_id = ?", (session_id,))
        self._db.execute("DELETE FROM search_items WHERE session_id = ?", (session_id,))
        self._cfg_sigs.pop(session_id, None)

    def _index_session(self, sid: str, state, cfg: SessionConfig | None, seq: int) -> None:
        turns = [t for t in state.turns.values()
                 if _num(t.get("t_start")) is not None and _num(t.get("t_end")) is not None]
        all_turns = list(state.turns.values())
        claims = dict(state.claims)
        checks = {cid: k for cid, k in state.checks.items() if cid in claims}
        briefing = state.briefing if isinstance(state.briefing, dict) else None
        has_briefing = briefing is not None
        if cfg is None and not all_turns and not claims and not has_briefing:
            self._delete_derived_rows(sid)
            return

        coverage_s = _merged_coverage(turns) if turns else 0.0
        resume_at = round(max((float(t["t_end"]) for t in turns), default=0.0), 1)
        verdicts = dict.fromkeys(VERDICTS, 0)
        for check in checks.values():
            status = check.get("status")
            if status in verdicts:
                verdicts[status] += 1
        checkable = {cid for cid, c in claims.items() if c.get("checkable")}
        checks_total = len(checkable | set(checks))
        checks_done = sum(1 for k in checks.values() if k.get("status") and k.get("status") != "checking")

        headline = ""
        if briefing:
            headline = str(briefing.get("headline") or "")
        if not headline:
            def insight_order(ins: dict):
                tid = ins.get("turn_id") or ins.get("id") or ""
                t_start = _num((state.turns.get(tid) or {}).get("t_start"))
                return (t_start if t_start is not None else -1.0, str(tid))
            for ins in sorted(state.insights.values(), key=insight_order, reverse=True):
                text = ins.get("headline") or ins.get("now")
                if text:
                    headline = str(text)
                    break

        cache = self._speakers.get(sid, {})
        portraits = dict(cfg.portraits) if cfg else {}
        chair_names = {n for n in ((cfg.chair if cfg else ""), "Mr Speaker") if n}
        counts: dict[str, int] = {}
        names: dict[str, dict] = {}
        for t in all_turns:
            key = t.get("speaker_key") or t.get("speaker")
            if not key:
                continue
            prof = cache.get(key, {})
            if t.get("side") == "chair" or prof.get("kind") == "chair" or t.get("speaker") in chair_names:
                continue
            counts[key] = counts.get(key, 0) + 1
            names.setdefault(key, {"name": t.get("speaker"), "party": t.get("party")})
        speakers = []
        for key, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]:
            prof = cache.get(key, {})
            name = prof.get("name") or names[key]["name"] or key
            speakers.append({"id": key, "name": name,
                             "photo": prof.get("photo") or portraits.get(name),
                             "party": prof.get("party") or names[key]["party"]})

        topic_counts: dict[str, int] = {}
        topic_labels: dict[str, str] = {}
        for c in claims.values():
            tid = c.get("topic_id") or c.get("topic")
            if not tid:
                continue
            topic_counts[tid] = topic_counts.get(tid, 0) + 1
            topic = state.topics.get(tid) or {}
            label = topic.get("title") or c.get("topic") or topic.get("label") or tid
            topic_labels.setdefault(tid, str(label))
        topics = [topic_labels[tid] for tid, _n in sorted(topic_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:4]]

        meta = self._db.execute("SELECT duration_s FROM session_meta WHERE session_id = ?", (sid,)).fetchone()
        duration_s = meta["duration_s"] if meta else None
        pct = _coverage_pct(resume_at, duration_s, len(all_turns), has_briefing)
        status = _status(turns=len(all_turns), has_briefing=has_briefing, duration_s=duration_s, coverage_pct=pct)
        now = _now()
        self._db.execute(
            """INSERT OR REPLACE INTO session_summary (session_id, hub_seq, status, coverage_s, coverage_pct,
                 resume_at, turns, claims, checks_done, checks_total, verdicts_json, has_briefing, headline,
                 speakers_json, topics_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (sid, seq, status, coverage_s, pct, resume_at, len(all_turns), len(claims), checks_done, checks_total,
             json.dumps(verdicts), int(has_briefing), headline, json.dumps(speakers, ensure_ascii=False),
             json.dumps(topics, ensure_ascii=False), now))
        self._cfg_sigs[sid] = _cfg_sig(cfg)

        # search rows: the sitting, its claims and its turns
        self._db.execute("DELETE FROM search_docs WHERE session_id = ?", (sid,))
        self._db.execute("DELETE FROM search_items WHERE session_id = ?", (sid,))
        lang_default = (cfg.source_language if cfg else "") or ""
        title = cfg.title if cfg else sid
        docs: list[tuple] = []
        items: list[tuple] = []
        sitting_body = " ".join(x for x in ((cfg.briefing if cfg else ""), (cfg.question or "") if cfg else "",
                                            (cfg.house if cfg else ""), headline) if x)
        docs.append((sid, "sitting", sid, title, "", sitting_body, "", 0.0, lang_default))
        items.append((sid, "sitting", sid, json.dumps({"headline": headline}, ensure_ascii=False)))
        turns_by_id = state.turns
        for cid, c in claims.items():
            check = checks.get(cid) or {}
            verdict = check.get("status") or ""
            turn = turns_by_id.get(c.get("turn_id")) or {}
            speaker_key = c.get("speaker_key") or turn.get("speaker_key") or ""
            speaker = c.get("speaker") or turn.get("speaker") or (cache.get(speaker_key) or {}).get("name") or ""
            lang = str(c.get("lang") or c.get("source_lang") or lang_default)
            t_audio = _num(c.get("t_audio")) or 0.0
            payload = {"speaker_key": speaker_key, "quote": c.get("quote") or "", "argument": c.get("argument") or "",
                       "topic": c.get("topic") or "", "conclusion": check.get("conclusion") or check.get("summary") or "",
                       "party": c.get("party") or turn.get("party")}
            docs.append((sid, "claim", cid, c.get("topic") or "", speaker,
                         " ".join(x for x in (c.get("quote"), c.get("argument")) if x), verdict, t_audio, lang))
            items.append((sid, "claim", cid, json.dumps(payload, ensure_ascii=False)))
        for tid, t in state.turns.items():
            text = t.get("text") or ""
            if not text:
                continue
            speaker_key = t.get("speaker_key") or ""
            lang = str(t.get("lang") or t.get("source_lang") or lang_default)
            docs.append((sid, "turn", tid, "", t.get("speaker") or "", text, "", _num(t.get("t_start")) or 0.0, lang))
            items.append((sid, "turn", tid, json.dumps({"speaker_key": speaker_key, "party": t.get("party")},
                                                       ensure_ascii=False)))
        self._db.executemany(
            "INSERT INTO search_docs (session_id, kind, item_id, title, speaker, body, verdict, t_audio, lang) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", docs)
        self._db.executemany(
            "INSERT OR REPLACE INTO search_items (session_id, kind, item_id, payload_json) VALUES (?, ?, ?, ?)", items)

    # -- reading ----------------------------------------------------------------------
    def summary_for(self, cfg: SessionConfig, hub, *, active_job_id: str | None = None, is_listening: bool = False,
                    media_store: MediaStore | None = None) -> dict:
        with self._lock:
            self.sync_from_hub(hub, {cfg.id: cfg})
            row = self._db.execute("SELECT * FROM session_summary WHERE session_id = ?", (cfg.id,)).fetchone()
            meta = self._db.execute("SELECT * FROM session_meta WHERE session_id = ?", (cfg.id,)).fetchone()
        row = dict(row) if row else {}
        duration_s = meta["duration_s"] if meta else None
        turns = int(row.get("turns") or 0)
        has_briefing = bool(row.get("has_briefing"))
        resume_at = float(row.get("resume_at") or 0.0)
        pct = _coverage_pct(resume_at, duration_s, turns, has_briefing)
        verdicts = dict.fromkeys(VERDICTS, 0)
        with contextlib.suppress(ValueError, TypeError):
            verdicts.update({k: int(v) for k, v in json.loads(row.get("verdicts_json") or "{}").items() if k in verdicts})
        thumbnail = meta["thumbnail"] if meta and meta["thumbnail"] else None
        if not thumbnail and media_store is not None:
            thumbnail = media_store.resolve_thumb_url(cfg.id)

        def _list(raw: str | None) -> list:
            try:
                value = json.loads(raw or "[]")
            except (ValueError, TypeError):
                return []
            return value if isinstance(value, list) else []

        return {
            "status": _status(turns=turns, has_briefing=has_briefing, duration_s=duration_s, coverage_pct=pct,
                              active=bool(active_job_id or is_listening)),
            "duration_s": duration_s,
            "coverage_s": float(row.get("coverage_s") or 0.0),
            "coverage_pct": pct,
            "resume_at": resume_at,
            "turns": turns,
            "claims": int(row.get("claims") or 0),
            "checks_done": int(row.get("checks_done") or 0),
            "checks_total": int(row.get("checks_total") or 0),
            "verdicts": verdicts,
            "has_briefing": has_briefing,
            "headline": row.get("headline") or "",
            "speakers": _list(row.get("speakers_json")),
            "topics": _list(row.get("topics_json")),
            "thumbnail": thumbnail,
            "updated_at": row.get("updated_at") or "",
            "active_job_id": active_job_id,
        }

    def _match_rows(self, query: str, *, kinds: tuple[str, ...], verdict: str | None, lang: str | None,
                    sessions_in: list[str], limit: int) -> list[sqlite3.Row]:
        if not sessions_in:
            return []
        where = [f"session_id IN ({','.join('?' * len(sessions_in))})",
                 f"kind IN ({','.join('?' * len(kinds))})"]
        params: list = [*sessions_in, *kinds]
        if verdict:
            where.append("verdict = ?")
            params.append(verdict)
        if lang:
            where.append("lang = ?")
            params.append(lang)
        words = [w for w in _WORD.findall(query or "") if w]
        cols = "session_id, kind, item_id, title, speaker, body, verdict, t_audio, lang"
        if not words:
            sql = f"SELECT {cols} FROM search_docs WHERE {' AND '.join(where)} ORDER BY session_id, t_audio LIMIT ?"
            return self._db.execute(sql, [*params, limit]).fetchall()
        rows: list[sqlite3.Row] = []
        if self.fts and not _CJK.search(query):
            match = _fts_query(query)
            sql = (f"SELECT {cols} FROM search_docs WHERE search_docs MATCH ? AND {' AND '.join(where)} "
                   "ORDER BY rank LIMIT ?")
            try:
                rows = self._db.execute(sql, [match, *params, limit]).fetchall()
            except sqlite3.OperationalError as error:
                log.debug("fts query %r failed, using LIKE: %s", match, error)
                rows = []
            else:
                return rows
        like = []
        for word in words:
            like.append("(title LIKE ? ESCAPE '\\' OR speaker LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')")
            pattern = f"%{_like_escape(word)}%"
            params += [pattern, pattern, pattern]
        sql = f"SELECT {cols} FROM search_docs WHERE {' AND '.join(where + like)} ORDER BY session_id, t_audio LIMIT ?"
        return self._db.execute(sql, [*params, limit]).fetchall()

    def _payload(self, sid: str, kind: str, item_id: str) -> dict:
        row = self._db.execute("SELECT payload_json FROM search_items WHERE session_id = ? AND kind = ? AND item_id = ?",
                               (sid, kind, item_id)).fetchone()
        if not row:
            return {}
        try:
            value = json.loads(row[0] or "{}")
        except (ValueError, TypeError):
            return {}
        return value if isinstance(value, dict) else {}

    def search(self, query: str, hub, cfgs: dict[str, SessionConfig], *, verdict: str | None = None,
               lang: str | None = None, workspace_id: str = "default", limit: int = 30) -> dict:
        query = str(query or "")
        limit = max(1, min(int(limit or 30), 200))
        verdict = verdict or None
        lang = lang or None
        with self._lock:
            self.sync_from_hub(hub, cfgs)
            in_ws = [sid for sid, cfg in (cfgs or {}).items() if (cfg.workspace_id or "default") == workspace_id]
            claim_rows = self._match_rows(query, kinds=("claim",), verdict=verdict, lang=lang,
                                          sessions_in=in_ws, limit=limit)
            has_words = bool(_WORD.search(query))
            # Without words, list the sittings themselves (turns would only crowd them out).
            other_kinds = ("sitting", "turn") if has_words else ("sitting",)
            other_rows = [] if verdict else self._match_rows(query, kinds=other_kinds, verdict=None, lang=lang,
                                                             sessions_in=in_ws, limit=limit * 4)
            payloads = {(r["session_id"], "claim", r["item_id"]): self._payload(r["session_id"], "claim", r["item_id"])
                        for r in claim_rows}
            for r in other_rows:
                if r["kind"] == "turn":
                    payloads[(r["session_id"], "turn", r["item_id"])] = self._payload(r["session_id"], "turn",
                                                                                     r["item_id"])
            speaker_cache = {sid: dict(self._speakers.get(sid, {})) for sid in in_ws}

        claims = []
        for r in claim_rows:
            sid = r["session_id"]
            cfg = cfgs.get(sid)
            p = payloads.get((sid, "claim", r["item_id"]), {})
            claims.append({"claim_id": r["item_id"], "session_id": sid,
                           "session_title": cfg.title if cfg else sid,
                           "speaker": r["speaker"] or "", "speaker_key": p.get("speaker_key") or "",
                           "quote": p.get("quote") or "", "argument": p.get("argument") or "",
                           "topic": p.get("topic") or r["title"] or "", "verdict": r["verdict"] or None,
                           "conclusion": p.get("conclusion") or "", "t_audio": float(r["t_audio"] or 0.0),
                           "lang": r["lang"] or ""})

        # sittings: a title/briefing match first, then by how many of their claims and turns matched
        hits: dict[str, int] = {}
        direct: set[str] = set()
        for r in claim_rows:
            hits[r["session_id"]] = hits.get(r["session_id"], 0) + 1
        for r in other_rows:
            hits[r["session_id"]] = hits.get(r["session_id"], 0) + 1
            if r["kind"] == "sitting":
                direct.add(r["session_id"])
        newest_first = sorted(hits, key=lambda sid: (cfgs[sid].event_date or cfgs[sid].date) if sid in cfgs else "", reverse=True)
        order = sorted(newest_first, key=lambda sid: (sid not in direct, -hits[sid]))
        sittings = []
        for sid in order[:limit]:
            cfg = cfgs.get(sid)
            if cfg is None:
                continue
            sittings.append({"session_id": sid, "title": cfg.title, "date": cfg.date, "event_date": cfg.event_date, "house": cfg.house,
                             "source_kind": cfg.source_kind, "source_language": cfg.source_language,
                             "matched_title": sid in direct, "hits": hits[sid]})

        # speakers: everyone whose claims (or, without a verdict filter, turns) matched
        speakers: dict[str, dict] = {}

        def add_speaker(sid: str, key: str, name: str, party, kind_verdict: str | None, is_claim: bool):
            if not key and not name:
                return
            prof = speaker_cache.get(sid, {}).get(key, {}) if key else {}
            if prof.get("kind") == "chair" or prof.get("_chair"):
                return
            unknown = not key or is_unknown_speaker_key(key)
            if unknown and not prof.get("name") and not name:
                return
            skey = f"{sid}:{key or name}" if unknown else (key or name)
            entry = speakers.get(skey)
            if entry is None:
                cfg = cfgs.get(sid)
                display = prof.get("name") or name or key
                entry = speakers[skey] = {
                    "speaker_key": skey, "name": display,
                    "photo": prof.get("photo") or (cfg.portraits.get(display) if cfg else None),
                    "party": prof.get("party") or party, "sittings": [],
                    "verdicts": dict.fromkeys(VERDICTS, 0), "claims_count": 0}
            if sid not in [s["session_id"] for s in entry["sittings"]]:
                cfg = cfgs.get(sid)
                entry["sittings"].append({"session_id": sid, "title": cfg.title if cfg else sid})
            if is_claim:
                entry["claims_count"] += 1
                if kind_verdict in entry["verdicts"]:
                    entry["verdicts"][kind_verdict] += 1

        for c in claims:
            p = payloads.get((c["session_id"], "claim", c["claim_id"]), {})
            add_speaker(c["session_id"], c["speaker_key"], c["speaker"], p.get("party"), c["verdict"], True)
        for r in other_rows:
            if r["kind"] != "turn":
                continue
            p = payloads.get((r["session_id"], "turn", r["item_id"]), {})
            add_speaker(r["session_id"], p.get("speaker_key") or "", r["speaker"] or "", p.get("party"), None, False)
        speaker_list = sorted(speakers.values(), key=lambda s: (-s["claims_count"], -len(s["sittings"]), s["name"]))
        return {"query": query, "sittings": sittings, "claims": claims, "speakers": speaker_list[:limit]}

    def delete_session(self, session_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM session_meta WHERE session_id = ?", (session_id,))
            self._delete_derived_rows(session_id)
            self._speakers.pop(session_id, None)
            self._deleted_sessions.add(session_id)
