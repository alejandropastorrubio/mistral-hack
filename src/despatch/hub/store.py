"""Estado del hub: el log de eventos en orden y la foto de cada sesión.

Los eventos se guardan tal cual llegan (no se les añade nada). Cada uno recibe un
número de secuencia (`seq`, empieza en 1) que el stream manda como `id:` de SSE, para
poder reconectar sin perder nada.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path

from despatch.contracts import DECISIVE_CHECK_STATUSES, has_valid_source_url
from despatch.factcheck.prechecked import fingerprint, matches_fingerprint
from despatch.progress import merge_spans
from despatch.graph.reducer import apply_patch, as_sorted, empty
from despatch.translate.schema import INSIGHT_TEXT_KEYS, content_id, has_translatable_content, normalize_lang

# Campos mínimos para poder colocar cada tipo en la foto.
REQUIRED = {
    "turn": ("id",),
    "claim": ("id",),
    "claim.retract": ("id",),
    "check": ("claim_id",),
    "translation": ("target_type", "id", "revision", "source_hash", "lang"),
}


def validate(event) -> str | None:
    """Motivo por el que un evento no es válido, o None."""
    if not isinstance(event, dict):
        return "cada evento tiene que ser un objeto JSON"
    if not isinstance(event.get("type"), str) or not event["type"]:
        return "falta 'type'"
    if not isinstance(event.get("session"), str) or not event["session"]:
        return f"{event['type']}: falta 'session'"
    missing = [k for k in REQUIRED.get(event["type"], ()) if not event.get(k)]
    if missing:
        return f"{event['type']}: falta {', '.join(missing)}"
    if event["type"] == "check" and event.get("status") in DECISIVE_CHECK_STATUSES:
        sources = event.get("sources")
        if not isinstance(sources, list) or not any(has_valid_source_url(s) for s in sources):
            return f"check: status '{event['status']}' requiere al menos una fuente con URL"
    return None


def _safe_check(check: dict) -> dict:
    """Return a deep copy of a check, downgrading unsourced decisive verdicts to unverified."""
    out = copy.deepcopy(check)
    if out.get("status") in DECISIVE_CHECK_STATUSES:
        sources = out.get("sources")
        if not isinstance(sources, list) or not any(has_valid_source_url(s) for s in sources):
            out["status"] = "unverified"
    return out


def _older(revision, current) -> bool:
    return isinstance(revision, int) and isinstance(current, int) and revision < current


class ClaimState:
    """Reduce claims and their checks together. Their revision counters are independent."""

    def __init__(self):
        self.claims: dict[str, dict] = {}
        self.checks: dict[str, dict] = {}
        self._retracted: dict[str, int | None] = {}
        self._fingerprints: dict[str, str] = {}
        self._ambiguous: set[str] = set()
        self.evidence_cutoff: str | None = None

    def accepts_check(self, check: dict) -> bool:
        if self.evidence_cutoff and check.get("evidence_cutoff") != self.evidence_cutoff:
            return False
        cid = content_id(check)
        claim = self.claims.get(cid)
        if claim is None:
            # Out-of-order logs can start with a check. Revalidate when its claim arrives.
            return cid not in self._retracted
        if check.get("claim_fp"):
            return self._fingerprints[cid] == check["claim_fp"] or (
                "point" in claim and matches_fingerprint(claim, check["claim_fp"])
            )
        return cid not in self._ambiguous

    def apply_evidence(self, event: dict) -> dict | None:
        """Return the superseded claim so callers can invalidate derived display fields."""
        kind = event.get("type")
        if kind == "session.reset":
            self.claims.clear()
            self.checks.clear()
            self._retracted.clear()
            self._fingerprints.clear()
            self._ambiguous.clear()
            self.evidence_cutoff = None
            return None
        if kind == "evidence.cutoff":
            self.evidence_cutoff = event.get("evidence_cutoff")
            self.checks.clear()
            return None
        cid = content_id(event)
        if not cid:
            return None
        rev = event.get("revision")
        if kind == "check":
            if self.accepts_check(event) and not _older(rev, self.checks.get(cid, {}).get("revision")):
                self.checks[cid] = event
            return None
        active = self.claims.get(cid)
        if active and _older(rev, active.get("revision")):
            return None
        tombstone = self._retracted.get(cid)
        if kind == "claim.retract":
            if isinstance(rev, int) and not _older(rev, tombstone):
                self._retracted[cid] = rev
            else:
                self._retracted.setdefault(cid, None)
            self.claims.pop(cid, None)
            self.checks.pop(cid, None)
            return active
        if kind != "claim" or (isinstance(tombstone, int) and isinstance(rev, int) and rev <= tombstone):
            return None
        digest = fingerprint(event)[:16]
        previous = self._fingerprints.get(cid)
        changed = previous is not None and previous != digest
        # A partial history starting at a later revision cannot establish legacy ownership.
        if changed or (previous is None and isinstance(rev, int) and rev > 1):
            self._ambiguous.add(cid)
        self._fingerprints[cid] = digest
        self.claims[cid] = event
        if cid in self.checks and not self.accepts_check(self.checks[cid]):
            del self.checks[cid]
        return active if changed else None


class SessionState(ClaimState):
    """Foto de una sesión: lo que necesita un dashboard que se recarga."""

    def __init__(self, session: str):
        super().__init__()
        self.session = session
        self.processed: list[list[float]] = []
        self.failures: dict[tuple[str, str], bool] = {}
        self.turns: dict[str, dict] = {}    # id -> última pasada
        self.topics: dict[str, dict] = {}   # id -> último topic
        self.insights: dict[str, dict] = {} # id -> último insight
        self.points: dict[str, dict] = {}   # turn_id -> último evento points
        self.briefing: dict | None = None
        self.translations: dict[str, dict[str, dict[str, dict]]] = {}  # target_type -> id -> lang -> tx
        self.graph = empty()

    def apply(self, event: dict) -> None:
        kind = event["type"]
        if kind == "session.reset":
            self.processed.clear()
            self.failures.clear()
            self.turns.clear()
            self.apply_evidence(event)
            self.topics.clear()
            self.insights.clear()
            self.points.clear()
            self.briefing = None
            self.translations.clear()
            self.graph = empty()
        elif kind == "audio.processed":
            if isinstance(event.get("intervals"), list):
                self.processed = merge_spans([*self.processed, *event["intervals"]])
        elif kind == "analysis.failed":
            phase, tid = event.get("phase"), event.get("turn_id", "")
            if phase in ("claims", "reading", "points", "briefing") and isinstance(tid, str):
                if (phase == "briefing" and not tid) or (phase != "briefing" and tid in self.turns):
                    self.failures[phase, tid] = event.get("retryable") is True
        elif kind == "evidence.cutoff":
            self.apply_evidence(event)
            self.briefing = None
            for key in ("check", "briefing"):
                self.translations.pop(key, None)
        elif kind == "turn":
            prev = self.turns.get(event["id"])
            if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                    and event["revision"] < prev["revision"]):
                self.turns[event["id"]] = event
        elif kind in ("claim", "claim.retract", "check"):
            previous = self.apply_evidence(_safe_check(event) if kind == "check" else event)
            if previous:
                cid = previous["id"]
                tid = previous.get("turn_id")
                if points := self.points.get(tid):
                    points["points"].pop(cid, None)
                self.translations.get("claim", {}).pop(cid, None)
                self.translations.get("check", {}).pop(cid, None)
        elif kind == "topic":
            tid = event.get("id")
            if tid:
                prev = self.topics.get(tid)
                if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                        and event["revision"] < prev["revision"]):
                    self.topics[tid] = {**(prev or {}), **event}
        elif kind == "insight":
            iid = event.get("id")
            if iid:
                prev = self.insights.get(iid)
                if isinstance(event.get("revision"), int):
                    if prev and isinstance(prev.get("revision"), int) and event["revision"] < prev["revision"]:
                        self.insights[iid] = {**event, **prev}
                    else:
                        self.insights[iid] = {**(prev or {}), **event}
                elif prev and isinstance(prev.get("revision"), int) and not has_translatable_content(event):
                    merged = {**prev}
                    for k, v in event.items():
                        if k not in ("revision", "source_hash") and k not in INSIGHT_TEXT_KEYS:
                            merged[k] = v
                    self.insights[iid] = merged
                else:
                    self.insights[iid] = {**(prev or {}), **event}
                if event.get("analysis") == "done":
                    self.failures.pop(("claims", iid), None)
                if event.get("analysis") == "failed":
                    self.failures.setdefault(("claims", iid), False)
                if "headline" in event:
                    self.failures.pop(("reading", iid), None)
        elif kind == "points":
            tid = content_id(event)
            if tid:
                prev = self.points.get(tid)
                if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                        and event["revision"] < prev["revision"]):
                    self.failures.pop(("points", tid), None)
                    merged_pts = {**(prev.get("points", {}) if prev else {}), **event.get("points", {})}
                    self.points[tid] = {**(prev or {}), **event, "points": merged_pts}
        elif kind == "briefing":
            prev = self.briefing
            if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                    and event["revision"] < prev["revision"]):
                self.failures.pop(("briefing", ""), None)
                self.briefing = event
        elif kind == "translation":
            ttype = event["target_type"]
            tid = event["id"]
            lang = normalize_lang(event["lang"])
            by_id = self.translations.setdefault(ttype, {}).setdefault(tid, {})
            prev = by_id.get(lang)
            if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                    and event["revision"] < prev["revision"]):
                by_id[lang] = event
        elif kind == "graph.patch":
            apply_patch(self.graph, event)

    def snapshot(self, seq: int) -> dict:
        return copy.deepcopy({
            "session": self.session,
            "seq": seq,
            "turns": sorted(self.turns.values(), key=lambda t: (t.get("t_start") or 0, t["id"])),
            "claims": sorted(self.claims.values(), key=lambda c: (c.get("t_audio") or 0, c["id"])),
            "checks": sorted(self.checks.values(), key=lambda k: k["claim_id"]),
            "topics": sorted(self.topics.values(), key=lambda t: t.get("id", "")),
            "insights": sorted(self.insights.values(), key=lambda i: i.get("id", "")),
            "points": sorted(self.points.values(), key=lambda p: p.get("turn_id") or p.get("id", "")),
            "briefing": self.briefing,
            "translations": self.translations,
            "graph": as_sorted(self.graph),
        })


class Subscription:
    def __init__(self, types: set[str] | None, session: str | None):
        self.types, self.session = types, session
        self.queue: asyncio.Queue[tuple[int, dict]] = asyncio.Queue()

    def wants(self, event: dict) -> bool:
        return ((self.types is None or event["type"] in self.types)
                and (self.session is None or event["session"] == self.session))


class Hub:
    def __init__(self, log_path: Path | None = None):
        self.events: list[dict] = []        # events[seq - 1]
        self.sessions: dict[str, SessionState] = {}
        self._subs: set[Subscription] = set()
        self._log = None
        if log_path:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            # A crash between appending a replacement and committing it leaves the old
            # log length here. Discard only the uncommitted tail of this exact file.
            pending = log_path.with_suffix(log_path.suffix + ".pending")
            if pending.exists():
                inode, offset = json.loads(pending.read_text())
                if log_path.exists() and log_path.stat().st_ino == inode and 0 <= offset <= log_path.stat().st_size:
                    with log_path.open("r+b") as stream:
                        stream.truncate(offset)
                pending.unlink()
            if log_path.exists():           # reanudar tras reiniciar el hub
                for line in log_path.read_text().splitlines():
                    if line.strip():
                        self._store(json.loads(line))
            self._log = log_path.open("a", encoding="utf-8")

    @property
    def seq(self) -> int:
        return len(self.events)

    def publish(self, events: list[dict]) -> list[int]:
        """Valida todos y luego los publica en orden (todo o nada)."""
        for event in events:
            if (error := validate(event)) is not None:
                raise ValueError(error)
        seqs = []
        for event in events:
            seq = self._store(event)
            if self._log:
                self._log.write(json.dumps(event, ensure_ascii=False) + "\n")
            self._notify(seq, event)
            seqs.append(seq)
        if self._log:
            self._log.flush()
        return seqs

    def _notify(self, seq: int, event: dict) -> None:
        for sub in self._subs:
            if sub.wants(event):
                sub.queue.put_nowait((seq, event))

    def publish_cutoff(self, event: dict) -> None:
        """Make the evidence boundary durable before clearing any active checks."""
        self._append_durable([event])
        self._notify(self._store(event), event)

    def _append_durable(self, events: list[dict]) -> None:
        if self._log:
            path = Path(self._log.name)
            pending = path.with_suffix(path.suffix + ".pending")
            temp = pending.with_suffix(".pending.tmp")
            self._log.flush()
            stat = path.stat()
            with temp.open("w") as marker:
                json.dump([stat.st_ino, stat.st_size], marker)
                marker.flush()
                os.fsync(marker.fileno())
            temp.replace(pending)
            try:
                with path.open("a", encoding="utf-8") as stream:
                    for event in events:
                        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                pending.unlink()
            except BaseException:
                with path.open("r+b") as stream:
                    stream.truncate(stat.st_size)
                pending.unlink()
                raise

    def replace_session(self, session: str, draft: Hub) -> None:
        """Commit a validated, private Hub in one event-loop turn, preserving JSONL and SSE order."""
        if set(draft.sessions) != {session} or any(e["type"] == "session.reset" for e in draft.events):
            raise ValueError("Expected one replacement session")
        events = [{"type": "session.reset", "session": session}, *draft.events]
        self._append_durable(events)
        start = self.seq + 1
        self.events.extend(events)
        self.sessions[session] = draft.sessions[session]
        for seq, event in enumerate(events, start):
            self._notify(seq, event)

    def _store(self, event: dict) -> int:
        self.events.append(event)
        session = self.sessions.get(event["session"])
        if session is None:
            session = self.sessions[event["session"]] = SessionState(event["session"])
        session.apply(event)
        return self.seq

    def since(self, seq: int, sub: Subscription) -> list[tuple[int, dict]]:
        """Eventos posteriores a `seq` que le interesan a `sub` (para reconectar)."""
        return [(i, e) for i, e in enumerate(self.events[seq:], start=seq + 1) if sub.wants(e)]

    def resume(self, since: int | None, sub: Subscription) -> tuple[list[tuple[int, dict]], int]:
        """Lo pendiente para quien (re)conecta y el seq a partir del cual seguir en directo.

        Un `since` mayor que el seq actual viene de un hub anterior reiniciado sin --log: todo
        lo de este hub es nuevo para ese cliente, así que se le manda desde el principio.
        """
        if since is None:
            return [], self.seq
        since = 0 if since > self.seq else max(since, 0)
        backlog = self.since(since, sub)
        return backlog, backlog[-1][0] if backlog else since

    def subscribe(self, types: set[str] | None, session: str | None) -> Subscription:
        sub = Subscription(types, session)
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def state(self, session: str | None = None) -> dict:
        if session is not None:
            return (self.sessions.get(session) or SessionState(session)).snapshot(self.seq)
        return {"seq": self.seq,
                "sessions": {s: st.snapshot(self.seq) for s, st in self.sessions.items()}}
