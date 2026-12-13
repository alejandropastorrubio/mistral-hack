"""Derive quotations from the original transcript, without editing evidence or historical events."""
from __future__ import annotations

from despatch.text import is_cjk

from .catalog import hms
from .turns import is_unknown_speaker_key

SPEECH_LIMIT = 900


def quote_credit(q: dict) -> str:
    speaker, at = q.get("speaker") or "", q.get("t_start")
    if isinstance(at, (float, int)) and q.get("source_lang"):
        return f"{speaker} ({hms(at)} · {q['source_lang']})"
    return speaker


def attributed_turns(st: dict, cfg) -> dict[str, dict]:
    """Use the same speaker labels when prompting the writer and when checking its selections."""
    turns = {}
    for tid, turn in st["turns"].items():
        key = turn.get("speaker_key")
        if is_unknown_speaker_key(key) and not cfg.review_recorded_speakers:
            named = st["speakers"].get(key) or {}
            if named.get("name"):
                turn = {**turn, "speaker": named["name"], "party": named.get("party")}
        turns[tid] = turn
    return turns


def _cuts_word(left: str, right: str) -> bool:
    return left.isalnum() and right.isalnum() and not is_cjk(left + right)


def _locate(q: dict, turn: dict, language: str) -> dict | None:
    """Offsets are half-open Unicode code point ranges, not UTF-16 or byte offsets."""
    text = turn.get("text") or ""
    words = q.get("quote")
    if not isinstance(words, str) or not words.strip() or not turn.get("speaker"):
        return None
    identity = {"speaker": turn["speaker"], "speaker_key": turn.get("speaker_key"),
                "source_lang": turn.get("source_lang") or language}
    if any(k in q and q[k] != value for k, value in identity.items()):
        return None
    if "start" in q or "end" in q:
        start, end = q.get("start"), q.get("end")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
            return None
        if text[start:end] != words:
            return None
    else:
        start = text.find(words)
        if start < 0 or text.find(words, start + 1) >= 0:
            return None
        end = start + len(words)
    if (start and _cuts_word(text[start - 1], text[start])) or (end < len(text) and _cuts_word(text[end - 1], text[end])):
        return None
    return {**identity, "turn_id": turn["id"], "t_start": turn.get("t_start"), "start": start, "end": end,
            "quote": text[start:end]}


def claim_quote(claim: dict, turn: dict | None, language: str) -> str:
    match = _locate(claim, turn, language) if turn else None
    return match["quote"] if match else ""


def anchored_briefing(event: dict, turns: dict, language: str, *, generated: bool = False) -> dict:
    """Only older briefings may omit turn IDs. Never guess between multiple possible passages."""
    if "quotes" not in event:
        return event
    if not isinstance(event["quotes"], list):
        return {**event, "quotes": [], "quotes_for_review": 1}
    accepted = []
    for q in event["quotes"]:
        if not isinstance(q, dict) or not q.get("speaker"):
            continue
        tid = q.get("turn_id")
        if isinstance(tid, str) and tid in turns:
            turn = turns[tid]
        elif not generated and "turn_id" not in q:
            # A repeated passage even in just one of several turns makes the attribution ambiguous.
            words = q.get("quote")
            if not isinstance(words, str) or not words.strip():
                continue
            candidates = [t for t in turns.values() if t.get("speaker") == q["speaker"] and words in (t.get("text") or "")]
            if len(candidates) != 1:
                continue
            turn = candidates[0]
        else:
            continue
        if turn.get("side") == "chair":
            continue
        match = _locate(q, turn, language)
        if match and (not generated or match["end"] <= SPEECH_LIMIT):
            accepted.append(match)
    pending = event.get("quotes_for_review", 0)
    count = (pending if type(pending) is int and pending > 0 else 0) + len(event["quotes"]) - len(accepted)
    return {**event, "quotes": accepted, "quotes_for_review": count}
