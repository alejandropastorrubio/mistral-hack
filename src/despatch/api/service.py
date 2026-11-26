"""What the public API and the MCP server say about a sitting, worked out in one place.

Reads events only through the hub store's public API (`session_events`, `since`, `seq`), folds them
with the dashboard's rules (derive.py) and attaches a citation to everything it returns: the sitting,
the speaker, the UK time and the official parliamentlive.tv clip of the moment.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from despatch.hub.store import Subscription
from despatch.live.briefing_export import BriefingStore, clip_url, uk_hhmm
from despatch.live.sessions import SessionConfig, all_sessions

from . import derive
from .derive import Sitting

API_VERSION = "v1"


class NotFound(LookupError):
    pass


def _keyed(name: str | None) -> str:
    import re
    return re.sub(r"[^a-z]", "", re.sub(r"\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC|Lord|Baroness)\b\.?", " ",
                                         name or "").lower())


class MarxData:
    """Read model over the hub: sittings, turns, claims with verdicts, Q→A, commitments, positions…"""

    def __init__(self, hub, sessions: Callable[[], dict[str, SessionConfig]] = all_sessions,
                 briefings: BriefingStore | None = None):
        self.hub = hub
        self._sessions = sessions
        self.briefings = briefings if briefings is not None else BriefingStore()
        self._cache: dict[str, tuple[int, Sitting]] = {}

    # -- sittings ------------------------------------------------------------------------------
    def configs(self) -> dict[str, SessionConfig]:
        return self._sessions()

    def config(self, session: str) -> SessionConfig:
        cfg = self.configs().get(session)
        if cfg is None:
            raise NotFound(f"unknown sitting: {session} (list them with GET /api/v1/sittings or the `sittings` tool)")
        return cfg

    def sitting(self, session: str) -> Sitting:
        """The folded sitting, cached until the hub moves on."""
        self.config(session)
        seq = self.hub.seq
        hit = self._cache.get(session)
        if hit and hit[0] == seq:
            return hit[1]
        s = Sitting.from_events(self.hub.session_events(session), session)
        self._cache[session] = (seq, s)
        return s

    def sitting_ref(self, cfg: SessionConfig) -> dict:
        return {"id": cfg.id, "title": cfg.title, "house": cfg.house, "date": cfg.date,
                "parliamentlive_event": cfg.parliamentlive_event,
                "url": f"https://parliamentlive.tv/Event/Index/{cfg.parliamentlive_event}"
                       if cfg.parliamentlive_event else None}

    def sittings(self, since: str | None = None, until: str | None = None, house: str | None = None) -> list[dict]:
        out = []
        for cfg in self.configs().values():
            if (since and cfg.date < since) or (until and cfg.date > until):
                continue
            if house and house.lower() not in cfg.house.lower():
                continue
            s = self.sitting(cfg.id)
            turns = [e.turn for e in s.turns.values() if e.turn]
            out.append({**self.sitting_ref(cfg), "live": cfg.live, "clip_start_utc": cfg.clip_start_utc,
                        "question": cfg.question, "turns": len(turns), "claims": len(s.claims),
                        "answers": len(derive.answers(s)), "commitments": len(s.commitments),
                        "briefing": bool(s.briefing) or bool(self.briefings.versions(cfg.id))})
        return sorted(out, key=lambda x: (x["date"], x["id"]), reverse=True)

    def sitting_detail(self, session: str) -> dict:
        cfg, s = self.config(session), self.sitting(session)
        turns = s.ordered_turns()
        return {**self.sitting_ref(cfg), "live": cfg.live, "clip_start_utc": cfg.clip_start_utc,
                "chair": cfg.chair, "government_parties": list(cfg.government_parties),
                "question": cfg.question, "stance_labels": list(cfg.stance_labels),
                "counts": {"turns": len(turns), "claims": len(s.claims),
                           "checked": sum(1 for c in s.claims.values() if derive.verdict_of(s, c) not in (None, "checking")),
                           "answers": len(derive.answers(s)), "commitments": len(s.commitments),
                           "speakers": len({t.get("speaker_key") for t in turns if t.get("side") != "chair"})},
                "span": {"from": turns[0]["t_start"], "until": turns[-1]["t_end"],
                         "from_uk": self._hhmm(cfg, turns[0]["t_start"]),
                         "until_uk": self._hhmm(cfg, turns[-1]["t_end"])} if turns else None,
                "chapters": [{"id": c["id"], "title": c.get("title"), "t_start": c.get("t_start"),
                              "summary": c.get("summary") or None}
                             for c in sorted(s.chapters.values(), key=lambda c: c.get("t_start") or 0)]}

    # -- citations -----------------------------------------------------------------------------
    @staticmethod
    def _hhmm(cfg: SessionConfig, t: float) -> str:
        if not cfg.uk_commons:
            return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}"
        return uk_hhmm(cfg.clip_start_utc, t)

    def speaker_ref(self, s: Sitting, turn: dict | None, name: str | None = None) -> dict | None:
        if not turn and not name:
            return None
        turn = turn or {}
        key = turn.get("speaker_key") or _keyed(name)
        prof = s.speakers.get(key, {})
        return {"key": key, "name": turn.get("speaker") or prof.get("name") or name,
                "party": prof.get("party") or turn.get("party"), "role": prof.get("role") or turn.get("role"),
                "constituency": prof.get("constituency") or turn.get("constituency"),
                "member_id": prof.get("member_id") or turn.get("member_id"), "side": turn.get("side")}

    def cite(self, cfg: SessionConfig, s: Sitting, turn: dict | None, t_start: float | None = None,
             t_end: float | None = None, name: str | None = None) -> dict:
        """Where something was said: sitting, speaker, UK time and the official clip."""
        a = t_start if t_start is not None else (turn or {}).get("t_start")
        b = t_end if t_end is not None else (turn or {}).get("t_end", a)
        return {"sitting": {"id": cfg.id, "title": cfg.title, "date": cfg.date, "house": cfg.house},
                "speaker": self.speaker_ref(s, turn, name),
                "turn_id": (turn or {}).get("id"),
                "t_start": a, "t_end": b,
                "time_uk": self._hhmm(cfg, a) if a is not None else None,
                "clip_url": clip_url(cfg.parliamentlive_event, cfg.clip_start_utc, a, b) if a is not None else None}

    # -- turns ---------------------------------------------------------------------------------
    def turns(self, session: str, speaker: str | None = None, q: str | None = None,
              since_t: float | None = None, include_chair: bool = True) -> list[dict]:
        cfg, s = self.config(session), self.sitting(session)
        out = []
        for t in s.ordered_turns():
            if not include_chair and t.get("side") == "chair":
                continue
            if speaker and not self._speaker_match(t, speaker):
                continue
            if q and q.lower() not in (t.get("text") or "").lower():
                continue
            if since_t is not None and t["t_start"] < since_t:
                continue
            e = s.turns[t["id"]]
            ins = e.insight or {}
            out.append({"id": t["id"], "text": t.get("text", ""), "continues": bool(t.get("continues")),
                        "headline": ins.get("headline"), "kind": ins.get("kind"),
                        "speaker_status": t.get("speaker_status"), "speaker_confidence": t.get("speaker_confidence"),
                        "claims": [c for c in e.claims if c in s.claims],
                        "cite": self.cite(cfg, s, t)})
        return out

    @staticmethod
    def _speaker_match(turn: dict, who: str) -> bool:
        who_l = who.lower()
        return (turn.get("speaker_key") == who or _keyed(who) == turn.get("speaker_key")
                or who_l in (turn.get("speaker") or "").lower())

    # -- claims and verdicts -------------------------------------------------------------------
    def claims(self, session: str, verdict: str | None = None, speaker: str | None = None,
               checkable_only: bool = False) -> list[dict]:
        cfg, s = self.config(session), self.sitting(session)
        wanted = {v.strip() for v in verdict.split(",")} if verdict else None
        out = []
        for c in sorted(s.claims.values(), key=lambda c: (c.get("t_audio") or 0, c["id"])):
            v = derive.verdict_of(s, c)
            if checkable_only and v is None:
                continue
            if wanted and (v or "not_checkable") not in wanted:
                continue
            turn = s.turn_of(c.get("turn_id"))
            if speaker and not self._speaker_match(turn or {"speaker": c.get("speaker"), "speaker_key": c.get("speaker_key")}, speaker):
                continue
            k = s.checks.get(c["id"]) or {}
            done = v not in (None, "checking")
            out.append({
                "id": c["id"], "point": (s.points.get(c["id"]) or {}).get("point") or c.get("argument"),
                "argument": c.get("argument"), "quote": c.get("quote"), "topic": c.get("topic"),
                "claim_type": c.get("claim_type"), "checkable": derive.checkable(c),
                "verdict": v, "verdict_label": derive.LABEL.get(v) if v else None,
                "verdict_meaning": derive.MEANING.get(v) if v else None,
                "conclusion": (k.get("conclusion") or k.get("summary")) if done else None,
                "confidence": k.get("confidence") if done else None,
                "sources": [{"url": x.get("url"), "label": x.get("label") or x.get("publisher"), "quote": x.get("quote")}
                            for x in (k.get("sources") or [])] if done else [],
                "corrections": (k.get("history") or []) if done else [],
                "cite": self.cite(cfg, s, turn or None, name=c.get("speaker")),
            })
        return out

    # -- Q→A (CLARITY) --------------------------------------------------------------------------
    def answers(self, session: str, quality: str | None = None, speaker: str | None = None,
                role: str = "either") -> list[dict]:
        """`speaker` filters who answered (`role="answerer"`), who asked (`"asker"`) or either."""
        cfg, s = self.config(session), self.sitting(session)
        wanted = {v.strip() for v in quality.split(",")} if quality else None
        out = []
        for x in derive.answers(s):
            if wanted and x.quality not in wanted:
                continue
            answered = speaker and self._speaker_match(x.at, speaker)
            asked = speaker and x.qt is not None and self._speaker_match(x.qt, speaker)
            if speaker and not {"answerer": answered, "asker": asked}.get(role, answered or asked):
                continue
            qa = x.qa or {}
            out.append({
                "id": x.id, "quality": x.quality, "quality_label": derive.QUALITY[x.quality],
                "clarity_type": x.type, "clarity_label": derive.evasion_words(x.type),
                "why": x.why or None, "source": "clarity" if x.qa else "reader",
                "question": {"summary": qa.get("asked"), "quote": x.q,
                             "cite": self.cite(cfg, s, x.qt, name=x.asker) if (x.qt or x.asker) else None},
                "answer": {"summary": qa.get("given"), "quote": x.a, "cite": self.cite(cfg, s, x.at, name=x.answerer)},
            })
        return out

    def dodges(self, session: str, speaker: str | None = None) -> list[dict]:
        """Questions not answered or partly answered; `speaker` is who failed to answer."""
        return self.answers(session, quality="ambivalent,clear_non_reply", speaker=speaker, role="answerer")

    # -- commitments, positions, scoreboard -------------------------------------------------------
    def commitments(self, session: str, speaker: str | None = None) -> list[dict]:
        cfg, s = self.config(session), self.sitting(session)
        out = []
        for c in sorted(s.commitments.values(), key=lambda c: c.get("t") or 0):
            turn = s.turn_of(c.get("turn_id"))
            if speaker and not self._speaker_match(turn or {"speaker": c.get("speaker")}, speaker):
                continue
            out.append({"id": c["id"], "summary": c.get("summary"), "quote": c.get("quote"), "kind": c.get("kind"),
                        "due": c.get("due"), "firmness": c.get("firmness"),
                        "cite": self.cite(cfg, s, turn, name=c.get("speaker"))})
        return out

    def positions(self, session: str) -> list[dict]:
        cfg, s = self.config(session), self.sitting(session)
        labels = list(cfg.stance_labels) or ["For", "Against"]
        words = {"for": labels[0], "against": labels[1], "lean_for": f"{labels[0]} (leaning)",
                 "lean_against": f"{labels[1]} (leaning)", "undecided": "Undecided"}
        return [{"speaker_key": k, "position": p["position"], "position_label": words.get(p["position"], p["position"]),
                 "reason": p["reason"] or None, "quote": p["quote"] or None,
                 "cite": self.cite(cfg, s, s.turn_of(p["turn_id"]))}
                for k, p in derive.positions(s).items()]

    def scoreboard(self, session: str) -> list[dict]:
        cfg, s = self.config(session), self.sitting(session)
        out = []
        for r in derive.scoreboard(s):
            out.append({"speaker": self.speaker_ref(s, r.turn), "seconds": round(r.secs, 1), "speeches": r.speeches,
                        "words": r.words, "longest_s": round(r.longest, 1), "claims": r.claims, "verdicts": r.verdicts,
                        "questions_asked": r.asked, "answers_given": r.gave, "commitments": r.promises,
                        "interruptions_made": r.interrupts, "interrupted": r.interrupted,
                        "first_spoke_uk": self._hhmm(cfg, r.first),
                        "cite": self.cite(cfg, s, r.turn)})
        return out

    def speaker_profile(self, session: str, speaker: str) -> dict:
        cfg, s = self.config(session), self.sitting(session)
        turns = [t for t in s.ordered_turns() if self._speaker_match(t, speaker)]
        key = turns[0]["speaker_key"] if turns else _keyed(speaker)
        prof = s.speakers.get(key)
        if not turns and not prof:
            raise NotFound(f"nobody called {speaker!r} spoke in {session}")
        prof = prof or {}
        stats = derive.speaker_stats(s, key)
        board = next((r for r in self.scoreboard(session) if r["speaker"]["key"] == key), None)
        pos = next((p for p in self.positions(session) if p["speaker_key"] == key), None)
        return {
            "speaker": {**(self.speaker_ref(s, turns[0]) if turns else {"key": key, "name": prof.get("name")}),
                        "mp_since": prof.get("mp_since"), "committees": prof.get("committees") or [],
                        "election": prof.get("election"), "recent_votes": prof.get("recent_votes") or [],
                        "photo": prof.get("photo")},
            "stats": stats, "scoreboard": board, "position": pos,
            "speeches": [{"id": t["id"], "headline": ((s.turns[t["id"]].insight or {}).get("headline")),
                          "cite": self.cite(cfg, s, t)} for t in turns if not t.get("continues")],
            "dodges_given": [x for x in self.dodges(session) if x["answer"]["cite"]["speaker"]["key"] == key],
            "claims": [c for c in self.claims(session) if (c["cite"]["speaker"] or {}).get("key") == key],
            "commitments": [c for c in self.commitments(session) if (c["cite"]["speaker"] or {}).get("key") == key],
        }

    # -- briefing ------------------------------------------------------------------------------
    def briefing(self, session: str, version: str | None = None) -> dict:
        cfg = self.config(session)
        b = self.briefings.get(session, version)
        if b is None and version is None:
            b = self.sitting(session).briefing
        if not b:
            raise NotFound("no briefing has been written for this sitting yet")
        return {"sitting": self.sitting_ref(cfg), **{k: v for k, v in b.items() if k not in ("type", "session")},
                "versions": self.briefings.versions(session)}

    # -- the event log --------------------------------------------------------------------------
    def events(self, since: int = 0, limit: int = 100, session: str | None = None,
               types: Iterable[str] | None = None) -> dict:
        """Durable events after cursor `since` (a hub seq), oldest first, at most `limit`."""
        types = {t for t in (types or []) if t} or None
        since = max(0, int(since))
        batch = self.hub.since(since, Subscription(types, session or None))
        page = batch[:limit]
        return {"events": [{"seq": seq, **ev} for seq, ev in page],
                "next_cursor": page[-1][0] if page else since,
                "has_more": len(batch) > len(page), "head": self.hub.seq}


def as_rows(kind: str, items: list[dict]) -> tuple[list[str], list[list[Any]]]:
    """Flatten an API list into a table for CSV/XLSX exports."""
    def c(x, *path):
        for p in path:
            x = (x or {}).get(p) if isinstance(x, dict) else None
        return x

    def who(cite):
        return c(cite, "speaker", "name")

    if kind == "claims":
        head = ["claim_id", "time_uk", "speaker", "party", "topic", "point", "quote", "checkable", "verdict",
                "verdict_label", "confidence", "conclusion", "sources", "clip_url"]
        rows = [[x["id"], c(x, "cite", "time_uk"), who(x["cite"]), c(x, "cite", "speaker", "party"), x["topic"],
                 x["point"], x["quote"], x["checkable"], x["verdict"], x["verdict_label"], x["confidence"],
                 x["conclusion"], " ".join(s["url"] for s in x["sources"] if s.get("url")), c(x, "cite", "clip_url")]
                for x in items]
    elif kind == "answers":
        head = ["id", "question_time_uk", "asker", "question", "answer_time_uk", "answerer", "answer", "quality",
                "clarity_type", "clarity_label", "why", "question_clip_url", "answer_clip_url"]
        rows = [[x["id"], c(x, "question", "cite", "time_uk"), who(c(x, "question", "cite")),
                 c(x, "question", "quote") or c(x, "question", "summary"), c(x, "answer", "cite", "time_uk"),
                 who(c(x, "answer", "cite")), c(x, "answer", "quote") or c(x, "answer", "summary"), x["quality_label"],
                 x["clarity_type"], x["clarity_label"], x["why"], c(x, "question", "cite", "clip_url"),
                 c(x, "answer", "cite", "clip_url")] for x in items]
    elif kind == "commitments":
        head = ["id", "time_uk", "speaker", "summary", "quote", "kind", "due", "firmness", "clip_url"]
        rows = [[x["id"], c(x, "cite", "time_uk"), who(x["cite"]), x["summary"], x["quote"], x["kind"], x["due"],
                 x["firmness"], c(x, "cite", "clip_url")] for x in items]
    elif kind == "scoreboard":
        head = ["speaker", "party", "side", "seconds", "speeches", "words", "longest_s", "claims", "true", "false",
                "misleading", "needs_context", "asked_answered", "asked_partly", "asked_not_answered",
                "gave_answered", "gave_partly", "gave_not_answered", "commitments", "interruptions_made",
                "interrupted", "first_spoke_uk"]
        rows = [[x["speaker"]["name"], x["speaker"]["party"], x["speaker"]["side"], x["seconds"], x["speeches"],
                 x["words"], x["longest_s"], x["claims"], x["verdicts"]["supported"], x["verdicts"]["contradicted"],
                 x["verdicts"]["misleading"], x["verdicts"]["context"], x["questions_asked"]["clear_reply"],
                 x["questions_asked"]["ambivalent"], x["questions_asked"]["clear_non_reply"],
                 x["answers_given"]["clear_reply"], x["answers_given"]["ambivalent"],
                 x["answers_given"]["clear_non_reply"], x["commitments"], x["interruptions_made"], x["interrupted"],
                 x["first_spoke_uk"]] for x in items]
    else:
        raise NotFound(f"nothing to export called {kind}")
    return head, rows
