"""A briefing describes one snapshot of a sitting. Translation revisions are a separate concern."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from uuid import uuid4

from despatch.factcheck import grounding

from .quotations import attributed_turns
from .reader import model_for_reader

# Save the editable report header with the event. The transcript, claims and sources are
# already in the log and can be replayed up to this version without copying them again.
HEADER = ("title", "house", "date", "as_of", "evaluated_on", "clip_start_utc", "timezone",
          "country", "source_language", "question", "briefing")


def historical_config(cfg, event: dict):
    """Only restore the report header. A dossier may come from outside this deployment."""
    header = event.get("report_header")
    if not isinstance(header, dict):
        raise ValueError("Missing version metadata")
    fields = {}
    for k in HEADER:
        value = header.get(k)
        if not isinstance(value, str) and not (k in ("as_of", "evaluated_on", "question") and value is None):
            raise ValueError("Invalid version metadata")
        fields[k] = value
    return replace(cfg, **fields)


def check_counts(claims: dict, checks: dict) -> tuple[int, int]:
    checkable = [cid for cid, c in claims.items() if c.get("checkable")]
    done = sum(1 for cid in checkable
               if cid in checks and checks[cid].get("final") is not False and checks[cid].get("status") != "checking")
    return done, len(checkable)


def pending_checks(st: dict) -> int:
    done, total = check_counts(st["claims"], st["checks"])
    return total - done


def _fields(items, names):
    return {key: [item.get(name) for name in names] for key, item in items.items()}


def input_hash(st: dict, cfg) -> str:
    """Hash the active evidence and writer settings, excluding transport, timing and translation metadata."""
    data = {
        "schema": 1,
        "config": [getattr(cfg, k) for k in HEADER] + [
            cfg.stance_labels, cfg.format, cfg.layout, cfg.lane_labels, cfg.participants, cfg.bills,
            cfg.evidence_cutoff, cfg.evidence_mode, cfg.review_recorded_speakers, model_for_reader(cfg.source_language)],
        "turns": _fields(attributed_turns(st, cfg), ("t_start", "t_end", "text", "speaker", "speaker_key",
                                                    "party", "role", "side", "source_lang")),
        "insights": _fields({key: item for key, item in st["insights"].items()
                             if item.get("headline") or item.get("answer") or item.get("position")},
                            ("headline", "answer", "answer_note", "position", "position_reason")),
        "claims": _fields(st["claims"], ("turn_id", "speaker", "speaker_key", "argument", "quote", "topic", "checkable")),
        "points": {tid: _fields(points, ("point",)) for tid, points in st["points"].items()},
        "checks": _fields({cid: check for cid, check in st["checks"].items()
                           if check.get("final") is not False and check.get("status") != "checking"},
                          ("status", "summary", "conclusion", "sources", "evidence_cutoff")),
        "divisions": _fields(st["divisions"], ("status", "utc", "title", "ayes", "noes")),
        "documents": sorted(doc["id"] for doc in grounding.list_documents(cfg.id)),
    }
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def snapshot(st: dict, cfg) -> dict:
    return {"input_hash": input_hash(st, cfg), "pending_checks": pending_checks(st), "version_id": uuid4().hex,
            "report_header": {k: getattr(cfg, k) for k in HEADER}}


def status(st: dict, cfg) -> dict:
    event = st["briefing"]
    return {"stale": event.get("input_hash") != input_hash(st, cfg), "pending_checks": pending_checks(st),
            "previous_versions": [v for v in st["briefing_versions"] if v != event.get("version_id")]}


def notice(briefing: dict) -> str:
    lines = []
    if briefing.get("historical"):
        lines.append("Historical briefing. This version reflects the sitting when it was written.")
    elif briefing.get("stale"):
        lines.append("Outdated briefing. Regenerate before sharing. The summary may differ from current evidence.")
    if briefing.get("pending_checks"):
        lines.append(f"Pending checks · {briefing['pending_checks']}")
    return " ".join(lines)
