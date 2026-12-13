"""Transcript export: plain text, Markdown and SubRip, in original, translated or bilingual mode.

Pure and stdlib-only: the caller supplies the session config, the turns, the speaker profiles
and the turn translations (turn_id -> translation event); nothing here calls a model.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .schema import normalize_lang

FORMATS = {
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "srt": "application/x-subtitles+srt; charset=utf-8",
}
MODES = ("original", "translated", "bilingual")

_LABELS = {
    "en": {"transcript": "Transcript", "unavailable": "translation unavailable; original text",
           "numbered": "Speaker {n}",
           "unknown": "Unidentified speaker", "unknown_commons": "Unidentified member",
           "original": "original", "translated": "translation", "bilingual": "bilingual"},
    "es": {"transcript": "Transcripción", "unavailable": "traducción no disponible; texto original",
           "numbered": "Hablante {n}",
           "unknown": "Orador sin identificar", "unknown_commons": "Interviniente sin identificar",
           "original": "original", "translated": "traducción", "bilingual": "bilingüe"},
    "ru": {"transcript": "Стенограмма", "unavailable": "перевод недоступен; исходный текст",
           "numbered": "Выступающий {n}",
           "unknown": "Неопознанный выступающий", "unknown_commons": "Неопознанный участник",
           "original": "оригинал", "translated": "перевод", "bilingual": "двуязычная версия"},
    "zh": {"transcript": "逐字稿", "unavailable": "翻译暂不可用；原文",
           "numbered": "发言人 {n}",
           "unknown": "未识别发言人", "unknown_commons": "未识别发言人",
           "original": "原文", "translated": "译文", "bilingual": "双语"},
}


def _is_unknown_key(key: str | None) -> bool:
    # Mirrors despatch.live.turns.is_unknown_speaker_key without importing the live package.
    return not key or key == "unknown" or str(key).startswith("cluster:")


def _labels(lang: str) -> dict[str, str]:
    return _LABELS.get(normalize_lang(lang), _LABELS["en"])


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def safe_filename_part(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "")).strip("-._") or "session"


def speaker_label(turn: dict, speakers: dict[str, dict], cfg=None, lang: str = "en") -> str:
    """'Name (Party)' as the dashboard shows it, including self-introduced voices."""
    key = turn.get("speaker_key")
    if _is_unknown_key(key):
        if getattr(cfg, "review_recorded_speakers", False):
            number = re.fullmatch(r"Speaker (\d+)", turn.get("speaker") or "")
            return _labels(lang)["numbered"].format(n=number[1]) if number else _labels(lang)["unknown"]
        # only an anonymous voice cluster can carry a self-introduced name
        profile = (speakers.get(key) or {}) if str(key or "").startswith("cluster:") else {}
        name = profile.get("display_name") or profile.get("name")
        if not name:
            commons = getattr(cfg, "uk_commons", False)
            return _labels(lang)["unknown_commons" if commons else "unknown"]
        party = profile.get("party") or ""
    else:
        name = turn.get("speaker") or _labels(lang)["unknown"]
        party = turn.get("party") or ""
    if party and party != "Speaker" and party.casefold() != str(name).casefold():
        return f"{name} ({party})"
    return str(name)


def _session_tz(name: str | None):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return timezone.utc


def display_time(cfg, seconds: float) -> str:
    """HH:MM:SS as the dashboard shows it: wall clock for Commons and mic debates, elapsed otherwise."""
    seconds = max(0.0, float(seconds or 0))
    if getattr(cfg, "uk_commons", False) or getattr(cfg, "mic", False):
        try:
            start = datetime.fromisoformat(str(cfg.clip_start_utc).replace("Z", "+00:00"))
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            return (start + timedelta(seconds=seconds)).astimezone(_session_tz(cfg.timezone)).strftime("%H:%M:%S")
        except (AttributeError, TypeError, ValueError):
            pass
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def srt_time(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    return f"{ms // 3_600_000:02d}:{ms % 3_600_000 // 60_000:02d}:{ms % 60_000 // 1000:02d},{ms % 1000:03d}"


def _translated_text(tx: dict | None) -> str | None:
    if not tx or tx.get("status") == "failed":
        return None
    text = _one_line((tx.get("fields") or {}).get("text") or "")
    return text or None


def transcript_filename(session: str, fmt: str, mode: str, source_lang: str, target_lang: str) -> str:
    src, dst = normalize_lang(source_lang), normalize_lang(target_lang)
    if mode == "original" or src == dst:
        tag = src
    elif mode == "translated":
        tag = dst
    else:
        tag = f"{src}-{dst}-bilingual"
    return f"{safe_filename_part(session)}-transcript-{tag}.{fmt}"


def format_transcript(
    cfg,
    turns: list[dict],
    speakers: dict[str, dict],
    translations: dict[str, dict],
    *,
    fmt: str,
    mode: str,
    target_lang: str,
) -> tuple[str, str, str]:
    """Render a transcript. Returns `(body, media_type, filename)`."""
    if fmt not in FORMATS:
        raise ValueError(f"unsupported format: {fmt}")
    if mode not in MODES:
        raise ValueError(f"unsupported mode: {mode}")
    src = normalize_lang(getattr(cfg, "source_language", "en"))
    dst = normalize_lang(target_lang)
    if dst == src:
        mode = "original"
    label_lang = src if mode == "original" else dst
    labels = _labels(label_lang)
    tag = f"[{dst.upper()}]"
    ordered = sorted((t for t in turns if _one_line(t.get("text"))),
                     key=lambda t: (float(t.get("t_start") or 0), str(t.get("id") or "")))

    def lines_for(turn: dict) -> tuple[str, str | None, bool]:
        """(main text, second-language text or None, translation missing)."""
        original = _one_line(turn.get("text"))
        if mode == "original":
            return original, None, False
        translated = _translated_text(translations.get(turn.get("id")))
        if mode == "translated":
            return (translated, None, False) if translated else (original, None, True)
        return original, translated, translated is None

    unavailable = f"[{labels['unavailable']}]"
    session_id = getattr(cfg, "id", "session")
    filename = transcript_filename(session_id, fmt, mode, src, dst)

    if fmt == "srt":
        cues = []
        prev_end = 0.0
        for turn in ordered:
            start = max(0.0, float(turn.get("t_start") or 0), prev_end)
            end = max(0.0, float(turn.get("t_end") or 0))
            if end <= start:
                end = start + 0.5
            prev_end = end
            who = speaker_label(turn, speakers, cfg, label_lang)
            main, second, missing = lines_for(turn)
            body = [f"{who}: {main}" + (f" {unavailable}" if missing and mode == "translated" else "")]
            if mode == "bilingual":
                body.append(f"{tag} {second}" if second else f"{tag} {unavailable}")
            cues.append(f"{len(cues) + 1}\n{srt_time(start)} --> {srt_time(end)}\n" + "\n".join(body))
        return ("\n\n".join(cues) + "\n" if cues else ""), FORMATS[fmt], filename

    title = getattr(cfg, "title", "") or session_id
    day = getattr(cfg, "report_date", getattr(cfg, "date", ""))
    meta = " · ".join(x for x in (getattr(cfg, "house", ""), day) if x)
    kind = f"{labels['transcript']} ({labels[mode]}, " + (
        src.upper() if mode == "original" else dst.upper() if mode == "translated" else f"{src.upper()}/{dst.upper()}"
    ) + ")"

    if fmt == "txt":
        out = [title] + ([meta] if meta else []) + [kind, ""]
        for turn in ordered:
            main, second, missing = lines_for(turn)
            out.append(f"[{display_time(cfg, turn.get('t_start'))}] {speaker_label(turn, speakers, cfg, label_lang)}")
            out.append(main + (f" {unavailable}" if missing and mode == "translated" else ""))
            if mode == "bilingual":
                out.append(f"{tag} {second}" if second else f"{tag} {unavailable}")
            out.append("")
        return "\n".join(out).rstrip("\n") + "\n", FORMATS[fmt], filename

    out = [f"# {title}", ""] + ([f"*{meta}*", ""] if meta else []) + [f"**{kind}**", ""]
    for turn in ordered:
        main, second, missing = lines_for(turn)
        out.append(f"**[{display_time(cfg, turn.get('t_start'))}] {speaker_label(turn, speakers, cfg, label_lang)}**")
        out.append("")
        out.append(main + (f" *{unavailable}*" if missing and mode == "translated" else ""))
        if mode == "bilingual":
            out.append("")
            out.append(f"> **{tag}** {second}" if second else f"> **{tag}** *{unavailable}*")
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n", FORMATS[fmt], filename
