"""A short, playable digest derived from the current transcript, arguments and fact-checks."""

from __future__ import annotations

from collections import Counter, defaultdict
from math import isfinite

from despatch.analysis.postprocess import estimate_t_audio
from despatch.contracts import has_valid_source_url
from despatch.factcheck.prechecked import matches_fingerprint
from despatch.hub.store import SessionState

MAX_MOMENTS = 6
# A quote's position within a turn is estimated from the transcript. Include lead-in and follow-through.
MAX_EXCERPT_S = 45
PRIORITY = {"contradicted": 5, "misleading": 5, "supported": 5, "position": 4, "promise": 4, "context": 3, "unverified": 1}


def _excerpt(turn: dict, quote: str) -> dict | None:
    text = turn.get("text") or ""
    quote = quote.strip()
    offset = text.find(quote)
    if not quote or offset == -1:
        return None
    start, end = turn.get("t_start"), turn.get("t_end")
    if not all(isinstance(t, (int, float)) and isfinite(t) for t in (start, end)) or not 0 <= start < end:
        return None
    anchor = estimate_t_audio(turn, offset)
    last_word = estimate_t_audio(turn, offset + len(quote))
    if last_word - anchor > MAX_EXCERPT_S:
        return None
    stop = min(end, last_word + 5)
    start = max(start, anchor - 4, last_word - MAX_EXCERPT_S)
    end = min(end, start + MAX_EXCERPT_S, max(stop, start + 12))
    return {"turn_id": turn["id"], "start": start, "end": round(end, 2), "quote": quote,
            "speaker": turn.get("speaker"), "speaker_key": turn.get("speaker_key"), "name_source": turn.get("name_source")}


def _evidence(claim, check):
    if not check or check.get("final") is False or check.get("status") not in (
            "supported", "misleading", "contradicted", "context", "unverified"):
        return None
    if check.get("claim_fp") and not matches_fingerprint(claim, check["claim_fp"]):
        return None
    if not check.get("claim_fp") and (claim.get("revision") or 1) > 1:
        return None
    sources = []
    for source in check.get("sources") or []:
        try:
            if has_valid_source_url(source):
                sources.append(source)
        except ValueError:  # malformed URL in an imported dossier
            continue
    reasons = (check.get("conclusion"), check.get("summary"))
    explanation = " ".join(dict.fromkeys(reason.strip() for reason in reasons if reason and reason.strip()))
    if not sources or not explanation:
        return None
    return {"kind": check["status"], "explanation": explanation, "sources": sources}


def video_highlights(state: SessionState | None) -> list[dict]:
    if not state:
        return []
    candidates = []
    topic_turns = defaultdict(set)
    for claim in state.claims.values():
        turn = state.turns.get(claim.get("turn_id"))
        if not turn:
            continue
        topic = claim.get("topic_id") or claim.get("topic") or ""
        if topic:
            topic_turns[topic].add(turn["id"])
        moment = _excerpt(turn, claim.get("quote") or "")
        if not moment:
            continue
        cid = claim["id"]
        point = (state.points.get(turn["id"], {}).get("points") or {}).get(cid, {})
        evidence = _evidence(claim, state.checks.get(cid))
        if not evidence:
            kind = point.get("kind")
            if kind in ("question", "procedure"):
                continue
            if claim.get("checkable") or kind == "fact":
                label = "unverified"
            elif kind == "promise":
                label = "promise"
            elif kind in ("position", "criticism") or claim.get("stance") in ("proposal", "attack", "defence"):
                label = "position"
            else:
                continue
            evidence = {"kind": label, "explanation": "", "sources": []}
        candidates.append({**moment, **evidence, "title": point.get("point") or claim.get("argument") or moment["quote"],
                           "topic": topic, "claim_id": cid})

    for tid, insight in state.insights.items():
        if insight.get("position") not in ("for", "against", "lean_for", "lean_against") or tid not in state.turns:
            continue
        moment = _excerpt(state.turns[tid], insight.get("position_quote") or "")
        if moment:
            candidates.append({**moment, "kind": "position", "title": insight.get("position_reason") or moment["quote"],
                               "topic": "", "explanation": "", "sources": [], "claim_id": None})

    # A briefing quote adds editorial weight only when its actual words match a grounded excerpt.
    notable = [q["quote"].strip().casefold() for q in (state.briefing or {}).get("quotes", ())
               if isinstance(q, dict) and isinstance(q.get("quote"), str) and q["quote"].strip()]
    editorial = {m["quote"] for m in candidates if any(
        q in m["quote"].casefold() or m["quote"].casefold() in q for q in notable)}
    selected = []
    kinds, topics, speakers = Counter(), Counter(), Counter()
    seen_quotes = set()
    def rank(m):
        topic = m["topic"]
        score = (PRIORITY[m["kind"]] + 2 * (m["quote"] in editorial) + min(3, len(topic_turns.get(topic, ())))
                 - 3 * kinds[m["kind"]] - 2 * topics[topic] - speakers[m["speaker_key"]])
        return (-score, m["start"], m["turn_id"], m["claim_id"] or "")

    while candidates and len(selected) < MAX_MOMENTS:
        best = min(candidates, key=rank)
        selected.append(best)
        kinds[best["kind"]] += 1
        topics[best["topic"]] += 1
        speakers[best["speaker_key"]] += 1
        seen_quotes.add(" ".join(best["quote"].casefold().split()))
        candidates = [m for m in candidates if " ".join(m["quote"].casefold().split()) not in seen_quotes
                      and (m["end"] <= best["start"] or m["start"] >= best["end"])]
    return sorted(selected, key=lambda m: m["start"])
