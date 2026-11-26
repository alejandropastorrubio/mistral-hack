"""People across sittings: MP profiles (G3) and evasion rates by minister and department (G5).

Everything here is computed from the index (no model calls). The profile adds recent votes from the
Commons Votes API, each marked when it went against the member's own party.

Evasion rate: of the questions put to someone (Q→A pairs where they answered), the share whose
answer CLARITY rated `ambivalent` or `clear_non_reply`. `non_reply_rate` counts only the latter.
"""

from __future__ import annotations

from collections import defaultdict

import httpx

from .index import Filters
from .records import UNKNOWN, VERDICTS, Doc, moment_link


def _rate(rows: list[Doc]) -> dict:
    n = len(rows)
    evasive = sum(1 for d in rows if d.evasion)
    non_reply = sum(1 for d in rows if d.quality == "clear_non_reply")
    return {"answers": n, "evasive": evasive, "non_reply": non_reply,
            "rate": round(evasive / n, 3) if n else None, "non_reply_rate": round(non_reply / n, 3) if n else None}


def _series(rows: list[Doc]) -> list[dict]:
    by: dict[tuple[str, str], list[Doc]] = defaultdict(list)
    for d in rows:
        by[(d.date, d.session)].append(d)
    return [{"date": date, "session": session, "title": docs[0].title, **_rate(docs)}
            for (date, session), docs in sorted(by.items())]


def evasion_board(index, min_answers: int = 2, filters: Filters | None = None) -> dict:
    """Leaderboard of the people who answered questions, and of departments, with a series per sitting."""
    f = filters or Filters()
    f.kind = ["qa"]
    qas = [d for d in index.docs(f, limit=50000) if d.quality]
    people: dict[str, list[Doc]] = defaultdict(list)
    depts: dict[str, list[Doc]] = defaultdict(list)
    for d in qas:
        if d.speaker_key != UNKNOWN:
            people[d.speaker_key].append(d)
        if d.department:
            depts[d.department].append(d)
    rows = []
    for k, docs in people.items():
        last = docs[-1]
        rows.append({"key": k, "name": last.speaker, "party": last.party, "role": last.role,
                     "department": last.department, **_rate(docs), "series": _series(docs),
                     "ranked": len(docs) >= min_answers})
    rows.sort(key=lambda r: (not r["ranked"], -(r["rate"] or 0), -r["answers"]))
    departments = sorted(({"department": dep, **_rate(docs), "series": _series(docs),
                           "people": sorted({d.speaker for d in docs if d.speaker_key != UNKNOWN})}
                          for dep, docs in depts.items()), key=lambda r: (-(r["rate"] or 0), -r["answers"]))
    return {"min_answers": min_answers, "people": rows, "departments": departments,
            "overall": {**_rate(qas), "series": _series(qas)}}


def _item(d: Doc, **more) -> dict:
    return {"doc_id": d.doc_id, "session": d.session, "title": d.title, "date": d.date, "t": d.t,
            "link": moment_link(d.session, d.t), **more}


async def profile(memory, speaker: str, parliament=None, votes: int = 12) -> dict | None:
    """Everything Marx has on one person across sittings, plus their recent votes."""
    memory.refresh()
    docs = memory.index.docs(Filters(speaker=speaker), limit=20000)
    if not docs:
        return None
    key = next((d.speaker_key for d in docs if d.speaker_key != UNKNOWN), None) or speaker
    own = [d for d in docs if d.speaker_key == key]
    sittings = sorted({(d.date, d.session, d.title) for d in docs}, reverse=True)
    latest = sittings[0][1]
    ident = dict(memory.speakers(latest).get(key) or {})
    for _, session, _ in sittings[1:]:          # fill gaps (photo, posts) from older sittings
        if all(ident.get(f) for f in ("member_id", "party", "photo")):
            break
        for f, v in (memory.speakers(session).get(key) or {}).items():
            ident.setdefault(f, v)
    member_id = ident.get("member_id") or next((d.member_id for d in own if d.member_id), None)
    name = ident.get("name") or next((d.speaker for d in own), speaker)

    turns = [d for d in own if d.kind == "turn"]
    claims = [d for d in own if d.kind == "claim"]
    answered = [d for d in own if d.kind == "qa" and d.quality]
    asked = [d for d in docs if d.kind == "qa" and d.asker_key == key]
    promises = [d for d in own if d.kind == "commitment"]
    verdicts = {v: sum(1 for d in claims if d.verdict == v) for v in VERDICTS}

    by_sitting = []
    for date, session, title in sittings:
        mine = [d for d in own if d.session == session]
        by_sitting.append({
            "session": session, "date": date, "title": title, "link": moment_link(session, None),
            "speeches": [_item(d, text=d.text[:280], role=d.role, chapter_id=d.chapter_id) for d in mine if d.kind == "turn"],
            "claims": sum(1 for d in mine if d.kind == "claim"),
            "answers": _rate([d for d in mine if d.kind == "qa" and d.quality]),
        })

    out = {
        "key": key, "name": name, "member_id": member_id,
        "party": ident.get("party") or next((d.party for d in own if d.party), None),
        "party_colour": ident.get("party_colour"), "photo": ident.get("photo"),
        "constituency": ident.get("constituency"), "house": ident.get("house"),
        "role": next((d.role for d in reversed(own) if d.role), None), "posts": ident.get("posts") or [],
        "mp_since": ident.get("mp_since"),
        "totals": {"sittings": len(sittings), "speeches": len(turns), "claims": len(claims),
                   "checked": sum(1 for d in claims if d.verdict and d.verdict != "unverified"),
                   "promises": len(promises), "questions_asked": len(asked)},
        "verdicts": verdicts,
        "verdict_history": [_item(d, verdict=d.verdict, point=d.extra.get("point") or d.extra.get("argument") or d.text[:200],
                                  quote=d.quote, conclusion=d.extra.get("check_conclusion"), topic=d.topic)
                            for d in claims if d.verdict],
        "evasion": {**_rate(answered), "series": _series(answered)},
        "answers": [_item(d, asker=d.asker, asked=d.extra.get("asked"), given=d.extra.get("given"), quality=d.quality,
                          evasion_type=d.evasion_type, explanation=d.extra.get("explanation")) for d in answered],
        "questions": [_item(d, answerer=d.speaker, asked=d.extra.get("asked"), quality=d.quality) for d in asked],
        "commitments": [_item(d, summary=d.extra.get("summary"), quote=d.quote, kind_of=d.extra.get("kind"),
                              due=d.extra.get("due"), firmness=d.extra.get("firmness")) for d in promises],
        "topics": _topics(own),
        "sittings": by_sitting,
        "votes": [], "votes_error": None, "rebellions": 0,
    }
    if member_id and parliament is not None and votes:
        try:
            out["votes"] = await parliament.votes_with_party(int(member_id), take=votes)
            out["rebellions"] = sum(1 for v in out["votes"] if v.get("rebel"))
        except (httpx.HTTPError, ValueError) as exc:
            out["votes_error"] = f"Commons Votes unavailable ({type(exc).__name__})"
    elif not member_id:
        out["votes_error"] = "No Parliament member id for this speaker, so no votes."
    return out


def _topics(docs: list[Doc]) -> list[dict]:
    count: dict[str, dict] = {}
    for d in docs:
        if d.topic_id and d.kind == "claim":
            row = count.setdefault(d.topic_id, {"id": d.topic_id, "label": d.topic, "n": 0})
            row["n"] += 1
    return sorted(count.values(), key=lambda r: -r["n"])[:12]
