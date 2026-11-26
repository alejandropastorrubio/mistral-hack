"""What is worth remembering from a sitting, as flat documents ready to index.

One sitting's hub events (everything after its last `session.reset`) become documents of four kinds:

- `turn`        a speech, with its full text
- `claim`       a point made in a speech, with its fact-check verdict once final
- `qa`          a question and the answer it got (CLARITY quality, evasion type)
- `commitment`  a promise made on the floor

Every document carries what the filters need (speaker, topic, verdict, evasion, commitment, date,
sitting, chapter) and the moment it points to (`t`, seconds into the sitting's recording), so a
search result or a citation can open `?session=…&t=…`. Pure functions: no I/O.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from despatch.live.feeds import key

KINDS = ("turn", "claim", "qa", "commitment")
VERDICTS = ("supported", "contradicted", "misleading", "context", "unverified")
FAILED = ("contradicted", "misleading")      # "claims that failed"
UNKNOWN = "unknown"                          # speaker_key of an unidentified voice


@dataclass
class Doc:
    doc_id: str                 # "<session>:<kind>:<event id>"
    session: str
    kind: str
    ref: str                    # the event id (turn, claim, qa or commitment id)
    date: str                   # sitting date, YYYY-MM-DD
    title: str                  # sitting title
    speaker: str                # who said it (for a Q→A: who answered)
    speaker_key: str
    t: float                    # seconds into the recording: the moment to open
    text: str                   # what is searched and what chat reads
    quote: str = ""             # the exact words, when there is a quote
    member_id: int | None = None
    party: str | None = None
    role: str | None = None
    department: str | None = None
    topic: str | None = None
    topic_id: str | None = None
    verdict: str | None = None          # claim: final verdict; None while pending or not checkable
    quality: str | None = None          # qa: clear_reply | ambivalent | clear_non_reply
    evasion: bool = False               # qa: not a clear reply
    evasion_type: str | None = None
    commitment: bool = False            # a promise (commitment docs, and the turn that made it)
    asker: str | None = None            # qa: who asked
    asker_key: str | None = None
    turn_id: str | None = None
    chapter_id: str | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)

    def link(self) -> str:
        return moment_link(self.session, self.t)


def moment_link(session: str, t: float | None) -> str:
    from urllib.parse import quote
    return f"/?session={quote(session)}" + (f"&t={max(0, int(t or 0))}" if t is not None else "")


def date_of(session: str, meta: dict | None = None) -> str:
    if meta and meta.get("date"):
        return str(meta["date"])[:10]
    m = re.match(r"(\d{4}-\d{2}-\d{2})", session)
    return m.group(1) if m else ""


_DEPT = [
    (r"Prime Minister", "Prime Minister's Office"),
    (r"Chancellor of the Exchequer|Chief Secretary to the Treasury|Treasury|Exchequer Secretary|Economic Secretary|Financial Secretary", "Treasury"),
    (r"Chancellor of the Duchy of Lancaster|Paymaster General|Cabinet Office|Minister without Portfolio", "Cabinet Office"),
    (r"Leader of the House of Commons", "Leader of the House"),
    (r"Attorney General|Solicitor General", "Attorney General's Office"),
    (r"Advocate General", "Office of the Advocate General"),
]


def department_of(role: str | None, sitting_title: str = "") -> str | None:
    """The department behind a government post ('Secretary of State for Health and Social Care' ->
    'Health and Social Care'); the sitting's own subject for departmental questions as a fallback."""
    text = role or ""
    for pattern, dept in _DEPT:
        if re.search(pattern, text):
            return dept
    m = re.search(r"(?:Secretary of State|Minister) for (?:the )?([^,(]+)", text) or re.search(r"\(([^)]+)\)", text)
    if m:
        return m.group(1).strip()
    m = re.search(r"(?:Oral )?[Qq]uestions?:?\s*[-–:]?\s*(.+)$", sitting_title or "")
    if m and role and re.search(r"Minister|Secretary|Solicitor|Attorney", role):
        return m.group(1).strip()
    return None


def fold(events: list[dict]) -> dict:
    """The sitting as it stands: last version of each item, everything before the last reset dropped."""
    st: dict = {"turns": {}, "claims": {}, "checks": {}, "speakers": {}, "points": {}, "topics": {},
                "qas": {}, "commitments": {}, "chapters": {}}
    for ev in events:
        kind = ev.get("type")
        if kind == "session.reset":
            st = fold([])
        elif kind == "turn":
            st["turns"][ev["id"]] = ev
        elif kind == "claim":
            st["claims"][ev["id"]] = ev
        elif kind == "claim.retract":
            st["claims"].pop(ev.get("id"), None)
        elif kind == "check":
            st["checks"][ev["claim_id"]] = ev
        elif kind in ("qa", "commitment", "chapter"):
            st[kind + "s"][ev["id"]] = ev
        elif kind in ("qa.retract", "commitment.retract", "chapter.retract"):
            st[kind.split(".")[0] + "s"].pop(ev.get("id"), None)
        elif kind in ("speaker", "topic"):
            bucket = st[kind + "s"]
            bucket[ev["id"]] = {**bucket.get(ev["id"], {}), **ev}
        elif kind == "points":
            st["points"].setdefault(ev.get("turn_id"), {}).update(ev.get("points") or {})
    return st


def final_verdict(check: dict | None) -> str | None:
    """The verdict once it is final; None while sources are still being read."""
    if not check:
        return None
    if check.get("final") is False:
        return None
    status = check.get("status")
    if check.get("final") is None and re.search(r"^Checking sources\.?$|in progress", check.get("summary") or "", re.I):
        return None
    return status if status in VERDICTS else "unverified"


def _role(profile: dict | None, ev: dict) -> str | None:
    if ev.get("role"):
        return ev["role"]
    posts = (profile or {}).get("posts") or []
    gov = [p for p in posts if p.get("kind") == "government"]
    return (gov or posts or [{}])[0].get("name") or (profile or {}).get("role")


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _clip(text: str | None, n: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def sitting_docs(session: str, events: list[dict], meta: dict | None = None) -> list[Doc]:
    """Every document of one sitting, from its hub events."""
    st = fold(events)
    meta = meta or {}
    date, title = date_of(session, meta), meta.get("title") or session
    speakers = st["speakers"]
    turns = st["turns"]
    chapter_of: dict[str, str] = {}
    for ch in st["chapters"].values():
        for tid in ch.get("turn_ids") or []:
            chapter_of[tid] = ch["id"]
    commitment_turns = {c.get("turn_id") for c in st["commitments"].values()}

    def who(name: str | None, skey: str | None = None, ev: dict | None = None) -> dict:
        ev = ev or {}
        k = skey or key(name) or UNKNOWN
        if k == UNKNOWN or (name or "").lower().startswith("unidentified"):
            k = UNKNOWN
        prof = speakers.get(k) or {}
        role = _role(prof, ev)
        return {"speaker": (prof.get("name") or name or "Unidentified member") if k != UNKNOWN else "Unidentified member",
                "speaker_key": k,
                "member_id": ev.get("member_id") or prof.get("member_id"),
                "party": ev.get("party") or prof.get("party"),
                "role": role, "department": department_of(role, title)}

    base = {"session": session, "date": date, "title": title}
    out: list[Doc] = []
    for t in turns.values():
        if t.get("side") == "chair" or not (t.get("text") or "").strip():
            continue
        out.append(Doc(doc_id=f"{session}:turn:{t['id']}", kind="turn", ref=t["id"], t=float(t.get("t_start") or 0),
                       text=t["text"].strip(), turn_id=t["id"], chapter_id=chapter_of.get(t["id"]),
                       commitment=t["id"] in commitment_turns,
                       extra={"t_end": t.get("t_end"), "side": t.get("side"), "speaker_status": t.get("speaker_status")},
                       **base, **who(t.get("speaker"), t.get("speaker_key"), t)))
    for c in st["claims"].values():
        check = st["checks"].get(c["id"])
        verdict = final_verdict(check) if (c.get("checkable") or c.get("prechecked") or check) else None
        point = (st["points"].get(c.get("turn_id")) or {}).get(c["id"], {}).get("point")
        lead, quote = point or c.get("argument") or "", c.get("quote") or ""
        parts = [lead] + ([quote] if quote and _plain(quote) not in _plain(lead) and _plain(lead) not in _plain(quote) else [])
        if not lead:
            parts = [quote]
        if check and verdict:
            parts.append(f"Fact-check ({verdict}): {check.get('conclusion') or check.get('summary') or ''}")
        out.append(Doc(doc_id=f"{session}:claim:{c['id']}", kind="claim", ref=c["id"], t=float(c.get("t_audio") or 0),
                       text=" ".join(p for p in parts if p).strip(), quote=c.get("quote") or "",
                       topic=c.get("topic"), topic_id=c.get("topic_id"), verdict=verdict,
                       turn_id=c.get("turn_id"), chapter_id=chapter_of.get(c.get("turn_id") or ""),
                       extra={"argument": c.get("argument"), "point": point, "stance": c.get("stance"),
                              "claim_type": c.get("claim_type"), "checkable": bool(c.get("checkable")),
                              "check_summary": (check or {}).get("summary"),
                              "check_conclusion": (check or {}).get("conclusion"),
                              "sources": [{"label": s.get("label"), "url": s.get("url")} for s in (check or {}).get("sources") or []][:3]},
                       **base, **who(c.get("speaker"), c.get("speaker_key"), c)))
    for qa in st["qas"].values():
        quality = qa.get("answer_quality")
        answerer = who(qa.get("answerer"), None, {"member_id": qa.get("answerer_member_id")})
        asker = who(qa.get("asker"), None, {"member_id": qa.get("asker_member_id")})
        text = (f"Question from {asker['speaker']}: {qa.get('asked') or ''} “{_clip(qa.get('question_quote'), 400)}” "
                f"Answer from {answerer['speaker']}: {qa.get('given') or ''} “{_clip(qa.get('answer_quote'), 400)}”")
        if qa.get("evasion_explanation"):
            text += f" Assessment ({quality}, {qa.get('evasion_type')}): {qa['evasion_explanation']}"
        tq = qa.get("t_question")
        out.append(Doc(doc_id=f"{session}:qa:{qa['id']}", kind="qa", ref=qa["id"],
                       t=float(tq if tq is not None else qa.get("t") or 0), text=text, quote=qa.get("answer_quote") or "",
                       quality=quality, evasion=bool(quality and quality != "clear_reply"),
                       evasion_type=qa.get("evasion_type"), asker=asker["speaker"], asker_key=asker["speaker_key"],
                       turn_id=qa.get("answer_turn_id"), chapter_id=chapter_of.get(qa.get("answer_turn_id") or ""),
                       extra={"asked": qa.get("asked"), "given": qa.get("given"), "t_answer": qa.get("t"),
                              "question_turn_id": qa.get("question_turn_id"),
                              "question_quote": qa.get("question_quote"), "explanation": qa.get("evasion_explanation")},
                       **base, **answerer))
    for cm in st["commitments"].values():
        out.append(Doc(doc_id=f"{session}:commitment:{cm['id']}", kind="commitment", ref=cm["id"],
                       t=float(cm.get("t") or 0), text=f"{cm.get('summary') or ''} “{cm.get('quote') or ''}”".strip(),
                       quote=cm.get("quote") or "", commitment=True, turn_id=cm.get("turn_id"),
                       chapter_id=chapter_of.get(cm.get("turn_id") or ""),
                       extra={"summary": cm.get("summary"), "kind": cm.get("kind"), "due": cm.get("due"),
                              "firmness": cm.get("firmness")},
                       **base, **who(cm.get("speaker"), None, cm)))
    # a turn's topics: the topics of its claims, so a speech can be filtered by topic too
    topics_of: dict[str, tuple[str | None, str | None]] = {}
    for d in out:
        if d.kind == "claim" and d.topic_id and d.turn_id not in topics_of:
            topics_of[d.turn_id] = (d.topic, d.topic_id)
    for d in out:
        if d.kind in ("turn", "commitment", "qa") and not d.topic_id and d.turn_id in topics_of:
            d.topic, d.topic_id = topics_of[d.turn_id]
    return out


def chapters_of(events: list[dict]) -> list[dict]:
    """The sitting's chapters (id, title, time span, turns), for the chat's chapter scope."""
    st = fold(events)
    return sorted(({"id": c["id"], "title": c.get("title"), "t_start": c.get("t_start"), "t_end": c.get("t_end"),
                    "turn_ids": c.get("turn_ids") or []} for c in st["chapters"].values()),
                  key=lambda c: c.get("t_start") or 0)


def speaker_profiles(events: list[dict]) -> dict[str, dict]:
    """key -> merged speaker event (identity, photo, posts, recent votes) for one sitting."""
    return fold(events)["speakers"]
