"""E8 · Editor mode: a person confirms or overrides a verdict before it reaches briefings and alerts.

A decision is a `check.review` event: {claim_id, decision: confirm | override, status (when overriding), note,
reviewer, at, original_status}. With DESPATCH_EDITOR_MODE=1 only reviewed verdicts go into briefings and alerts;
without it, an override still replaces the checker's verdict wherever it is shown.

A confirmation is for the verdict that was on screen: if the checker later publishes a different final verdict,
the review no longer applies (`effective` returns nothing in editor mode) until someone looks again.

Decisions feed the evaluation set: `export` writes them in the shape of factcheck/eval_set/verdicts.jsonl.

    uv run --no-sync python -m despatch.live.editor --export --server http://127.0.0.1:8125 --session <id>
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

STATUSES = ("supported", "contradicted", "misleading", "context", "unverified")


def editor_mode() -> bool:
    return os.getenv("DESPATCH_EDITOR_MODE", "0") == "1"


def review_event(session: str, body: dict, check: dict | None) -> dict:
    """Validate a decision from the dashboard and turn it into a `check.review` event."""
    claim_id = str(body.get("claim_id") or "")
    decision = body.get("decision")
    if not claim_id or check is None:
        raise ValueError("unknown claim")
    if decision not in ("confirm", "override"):
        raise ValueError("decision must be confirm or override")
    if check.get("final") is False:
        raise ValueError("the check is still running")
    status = check.get("status") if decision == "confirm" else body.get("status")
    if status not in STATUSES:
        raise ValueError("status must be one of " + ", ".join(STATUSES))
    if decision == "override" and status == check.get("status"):
        decision = "confirm"
    return {"type": "check.review", "id": "r_" + claim_id, "session": session, "claim_id": claim_id, "decision": decision,
            "status": status, "original_status": check.get("status"), "note": str(body.get("note") or "")[:500],
            "reviewer": str(body.get("reviewer") or "editor")[:80],
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}


def current(review: dict | None, check: dict | None) -> bool:
    """Does the review still apply to the verdict now published?"""
    return bool(review and check and review.get("original_status") == check.get("status"))


def effective(check: dict | None, review: dict | None, editor: bool | None = None) -> str | None:
    """The verdict to use in briefings and alerts, or None when it must not be used yet."""
    editor = editor_mode() if editor is None else editor
    if not check or check.get("final") is False:
        return None
    if current(review, check):
        return review["status"]
    return None if editor else check.get("status")


def with_reviews(checks: dict, reviews: dict) -> list[dict]:
    """Checks for /live/state, each with its review when there is one (and whether it still applies)."""
    out = []
    for claim_id, check in checks.items():
        review = reviews.get(claim_id)
        out.append({**check, "review": {**review, "current": current(review, check)}} if review else check)
    return out


def export(state: dict, out: Path) -> int:
    """Reviewed verdicts as evaluation rows (label = the editor's verdict)."""
    claims = {c["id"]: c for c in state.get("claims", [])}
    turns = {t["id"]: t for t in state.get("turns", [])}
    rows = []
    for check in state.get("checks", []):
        review = check.get("review")
        claim = claims.get(check.get("claim_id"))
        if not review or not review.get("current") or not claim:
            continue
        turn = turns.get(claim.get("turn_id"))
        rows.append({"id": f"{claim['session']}/{claim['id']}/editor", "origin": "editor", "claim": claim,
                     "turn": {k: turn.get(k) for k in ("id", "speaker", "role", "t_start", "t_end", "text")} if turn else None,
                     "label": review["status"], "uncertain": False, "checker": check.get("status"),
                     "evidence": [{"url": s.get("url"), "what": s.get("quote") or s.get("label")} for s in check.get("sources", [])],
                     "note": f"{review.get('reviewer')}: {review['decision']}. {review.get('note') or ''}".strip()})
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(rows)


def main():
    import httpx
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--export", action="store_true", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--server", default=f"http://127.0.0.1:{os.getenv('DESPATCH_PORT', '8080')}")
    p.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[3] / "_local/eval-verdicts/editor.jsonl")
    args = p.parse_args()
    state = httpx.get(f"{args.server}/live/state", params={"session": args.session}, timeout=60).json()
    print(export(state, args.out), "reviewed verdicts appended to", args.out)


if __name__ == "__main__":
    main()
