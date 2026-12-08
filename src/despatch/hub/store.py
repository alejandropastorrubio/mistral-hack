"""Estado del hub: el log de eventos en orden y la foto de cada sesión.

Los eventos se guardan tal cual llegan (no se les añade nada). Cada uno recibe un
número de secuencia (`seq`, empieza en 1) que el stream manda como `id:` de SSE, para
poder reconectar sin perder nada.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

from despatch.contracts import DECISIVE_CHECK_STATUSES, has_valid_source_url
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


class SessionState:
    """Foto de una sesión: lo que necesita un dashboard que se recarga."""

    def __init__(self, session: str):
        self.session = session
        self.turns: dict[str, dict] = {}    # id -> última pasada
        self.claims: dict[str, dict] = {}   # id -> claim activo
        self.checks: dict[str, dict] = {}   # claim_id -> último check
        self.retracted: set[str] = set()    # claims retirados: un check tardío no los resucita
        self.topics: dict[str, dict] = {}   # id -> último topic
        self.insights: dict[str, dict] = {} # id -> último insight
        self.points: dict[str, dict] = {}   # turn_id -> último evento points
        self.briefing: dict | None = None
        self.translations: dict[str, dict[str, dict[str, dict]]] = {}  # target_type -> id -> lang -> tx
        self.graph = empty()

    def apply(self, event: dict) -> None:
        kind = event["type"]
        if kind == "session.reset":
            self.turns.clear()
            self.claims.clear()
            self.checks.clear()
            self.retracted.clear()
            self.topics.clear()
            self.insights.clear()
            self.points.clear()
            self.briefing = None
            self.translations.clear()
            self.graph = empty()
        elif kind == "turn":
            prev = self.turns.get(event["id"])
            if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                    and event["revision"] < prev["revision"]):
                self.turns[event["id"]] = event
        elif kind == "claim":
            prev = self.claims.get(event["id"])
            if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                    and event["revision"] < prev["revision"]):
                self.claims[event["id"]] = event
                self.retracted.discard(event["id"])
        elif kind == "claim.retract":
            cid = event["id"]
            self.retracted.add(cid)
            self.claims.pop(cid, None)
            self.checks.pop(cid, None)
            self.translations.get("claim", {}).pop(cid, None)
            self.translations.get("check", {}).pop(cid, None)
        elif kind == "check":
            cid = event.get("claim_id")
            if cid in self.retracted and cid not in self.claims:
                return  # posted before the worker saw the retract: it must not attach to a re-emitted claim
            kid = content_id(event) or event["claim_id"]
            prev = self.checks.get(kid)
            if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                    and event["revision"] < prev["revision"]):
                self.checks[kid] = _safe_check(event)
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
        elif kind == "points":
            tid = content_id(event)
            if tid:
                prev = self.points.get(tid)
                if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                        and event["revision"] < prev["revision"]):
                    merged_pts = {**(prev.get("points", {}) if prev else {}), **event.get("points", {})}
                    self.points[tid] = {**(prev or {}), **event, "points": merged_pts}
        elif kind == "briefing":
            prev = self.briefing
            if not (prev and isinstance(prev.get("revision"), int) and isinstance(event.get("revision"), int)
                    and event["revision"] < prev["revision"]):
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
            for sub in self._subs:
                if sub.wants(event):
                    sub.queue.put_nowait((seq, event))
            seqs.append(seq)
        if self._log:
            self._log.flush()
        return seqs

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
