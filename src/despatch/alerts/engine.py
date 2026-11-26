"""The alert engine: every durable event of every sitting goes through `handle`.

    event ─► SittingContext ─► match_event(rule) ─► Match (stored once per moment and rule)
                                                     ├► digest of (rule, sitting), edited in place (F5)
                                                     ├► dashboards (/alerts/stream): toast, browser notification (F8)
                                                     └► channels (F6): urgency "now" right away,
                                                        "digest" when the sitting ends or goes quiet

Email is one message per rule and sitting: with urgency "now" the first alert sends it, and the
final version goes in the same thread when the digest closes (only if something was added). With
no SMTP server, the digest's .eml file in the outbox is rewritten on every change. Slack and
webhooks get one message per alert ("now") or one digest when it closes ("digest").

A digest closes when the sitting's automatic briefing is published (the House rose), when
nothing was added for `idle` seconds, or by hand.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote, urlencode

from .channels import Channels, Notice, Result
from .rules import KIND_LABEL, Match, Rule, SittingContext, match_event
from .store import AlertStore

log = logging.getLogger("despatch.alerts")

try:
    from zoneinfo import ZoneInfo
    UK = ZoneInfo("Europe/London")
except Exception:  # noqa: BLE001
    UK = timezone.utc


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def uk_clock(clip_start_utc: str | None, t: float | None) -> str:
    if t is None or not clip_start_utc:
        return ""
    try:
        return (_utc(clip_start_utc) + timedelta(seconds=float(t))).astimezone(UK).strftime("%H:%M")
    except (ValueError, TypeError):
        return ""


def clip_link(event: str | None, clip_start_utc: str | None, t: float | None, t_end: float | None) -> str | None:
    if not event or not clip_start_utc or t is None:
        return None
    base = _utc(clip_start_utc)
    iso = lambda s: (base + timedelta(seconds=max(0.0, s))).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    end = t_end if t_end and t_end > t else t + 60
    return (f"https://videoplayback.parliamentlive.tv/Player/Index/{event}"
            f"?in={quote(iso(t - 2), safe='')}&out={quote(iso(end + 2), safe='')}")


def summary_of(matches: Iterable[dict]) -> str:
    """'3 alerts · 1 dodge · 1 false claim'."""
    items = list(matches)
    counts = Counter(m["kind"] for m in items)
    parts = [f"{len(items)} alert{'s' if len(items) != 1 else ''}"]
    for kind in ("dodge", "false_claim", "contradiction", "commitment", "mention", "speaks", "call_list", "urgent_question"):
        n = counts.get(kind)
        if n:
            label = KIND_LABEL[kind]
            plural = {"dodge": "dodges", "false claim": "false claims", "commitment": "commitments",
                      "contradiction": "contradictions", "mention": "mentions", "urgent question": "urgent questions"}
            parts.append(f"{n} {plural.get(label, label) if n > 1 else label}")
    return " · ".join(parts)


def load_key(path: Path) -> bytes:
    """The key that signs action links (Mute today, Highlight): env, else a file made once."""
    env = os.getenv("DESPATCH_ALERTS_KEY")
    if env:
        return env.encode()
    try:
        return path.read_bytes()
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_hex(32).encode()
        path.write_bytes(key)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return key


class AlertEngine:
    def __init__(self, store: AlertStore, channels: Channels, *, public_url: str, key: bytes,
                 sittings: Callable[[str], dict | None] = lambda s: None,
                 history: Callable[[str], list[dict]] = lambda s: [],
                 clock: Callable[[], float] = time.time):
        self.store = store
        self.channels = channels
        self.public_url = public_url.rstrip("/")
        self.key = key
        self.sittings = sittings          # session -> {title, date, clip_start_utc, parliamentlive_event}
        self.history = history            # session -> its events so far (to rebuild context after a restart)
        self.clock = clock
        self.contexts: dict[str, SittingContext] = {}
        self.extra_sittings: dict[str, dict] = {}   # call-list events nobody follows yet
        self.listeners: set[asyncio.Queue] = set()
        self.rules_cache: list[Rule] | None = None
        self.lock = asyncio.Lock()

    # -- rules ---------------------------------------------------------------------------------
    def rules(self) -> list[Rule]:
        if self.rules_cache is None:
            self.rules_cache = self.store.rules()
        return self.rules_cache

    def rules_changed(self) -> None:
        self.rules_cache = None

    # -- signed action links ---------------------------------------------------------------------
    def sig(self, action: str, target: str) -> str:
        return hmac.new(self.key, f"{action}:{target}".encode(), hashlib.sha256).hexdigest()[:32]

    def check_sig(self, action: str, target: str, sig: str) -> bool:
        return hmac.compare_digest(self.sig(action, target), sig or "")

    def action_url(self, action: str, target: str) -> str:
        return f"{self.public_url}/alerts/act?{urlencode({'do': action, 'target': target, 'sig': self.sig(action, target)})}"

    def moment_url(self, session: str, t: float | None) -> str:
        q = {"session": session}
        if t is not None:
            q["t"] = str(int(t))
        return f"{self.public_url}/?{urlencode(q)}"

    # -- context ---------------------------------------------------------------------------------
    def context(self, session: str) -> SittingContext:
        ctx = self.contexts.get(session)
        if ctx is None:
            ctx = self.contexts[session] = SittingContext(session)
            try:
                for ev in self.history(session):
                    ctx.observe(ev)
            except Exception as error:  # noqa: BLE001
                log.warning("alerts: could not rebuild context of %s: %s", session, error)
        return ctx

    def observe(self, event: dict) -> list[tuple[Rule, Match]]:
        """Matches this event raises (not yet stored or sent)."""
        session = event.get("session")
        if not session:
            return []
        ctx = self.context(session)
        if event.get("type") == "session.reset":
            ctx.observe(event)
            return []
        ctx.observe(event)
        out = []
        for rule in self.rules():
            try:
                out += [(rule, m) for m in match_event(rule, event, ctx)]
            except Exception as error:  # noqa: BLE001  one bad rule must not stop the others
                log.warning("alerts: rule %s failed on %s: %s", rule.id, event.get("type"), error)
        return out

    async def handle(self, event: dict) -> list[dict]:
        """One hub event: match, store, update digests, notify. Returns the new alerts."""
        new = []
        for rule, match in self.observe(event):
            got = await self.raise_alert(rule, match)
            if got:
                new.append(got)
        if event.get("type") == "briefing" and event.get("auto") and event.get("session"):
            await self.close_session(event["session"])
        return new

    # -- one alert ---------------------------------------------------------------------------------
    def sitting(self, session: str) -> dict:
        return self.sittings(session) or self.extra_sittings.get(session) or {"title": session}

    def line_of(self, match: dict, sitting: dict) -> dict:
        links = {"moment": self.moment_url(match["session"], match.get("t")) if match.get("t") is not None else None,
                 "clip": clip_link(sitting.get("parliamentlive_event"), sitting.get("clip_start_utc"),
                                   match.get("t"), match.get("t_end"))}
        when = uk_clock(sitting.get("clip_start_utc"), match.get("t")) or (match.get("when") or "")
        return {"text": match["text"], "when": when, "kind": match["kind"], "id": match["id"],
                "links": {k: v for k, v in links.items() if v}}

    def digest_id(self, rule_id: str, session: str) -> str:
        return f"{rule_id}:{session}"

    async def raise_alert(self, rule: Rule, match: Match) -> dict | None:
        async with self.lock:
            if not self.store.add_match(match, self.clock()):
                return None
            sitting = self.sitting(match.session)
            m = match.to_dict()
            line = self.line_of(m, sitting)
            digest = self.update_digest(rule, m, line, sitting)
        event = {"type": "alert", "rule_id": rule.id, "rule_name": rule.name, "urgency": rule.urgency,
                 "session": match.session, "sitting": sitting.get("title") or match.session,
                 "match": m, "line": line, "digest": {"id": digest["id"], "version": digest["version"],
                                                      "summary": digest["summary"], "count": len(digest["lines"])},
                 "muted": rule.muted(self.clock())}
        self.broadcast(event)
        if rule.muted(self.clock()):
            self.store.log_delivery(rule.id, match.session, "all", "muted", match=m["id"])
            return event
        if rule.urgency == "now":
            notice = self.alert_notice(rule, m, line, sitting, digest)
            for ch in rule.channels:
                if ch.get("kind") == "email":
                    if not digest.get("emailed_version"):
                        await self.send_email_digest(rule, ch, digest)
                    elif not self.channels.smtp_configured:
                        await self.send_email_digest(rule, ch, digest)      # outbox file edited in place
                else:
                    await self.deliver(rule, ch, notice)
        else:
            for ch in rule.channels:
                if ch.get("kind") == "email" and not self.channels.smtp_configured:
                    await self.send_email_digest(rule, ch, digest)          # the outbox shows the digest as it grows
        return event

    def update_digest(self, rule: Rule, m: dict, line: dict, sitting: dict) -> dict:
        did = self.digest_id(rule.id, m["session"])
        digest = self.store.digest(did) or {
            "id": did, "rule_id": rule.id, "session": m["session"], "version": 0, "lines": [], "matches": [],
            "created": self.clock(), "closed": False, "emailed_version": 0, "sent_version": 0}
        if digest.get("closed"):
            digest["closed"] = False          # a replay or a later part of the sitting reopens it
        digest["lines"] = sorted(digest["lines"] + [line], key=lambda ln: (ln.get("when") or "", ln["id"]))
        digest["matches"].append({"id": m["id"], "kind": m["kind"]})
        digest["version"] += 1
        digest["updated"] = self.clock()
        digest["rule_name"] = rule.name
        digest["sitting"] = sitting.get("title") or m["session"]
        digest["summary"] = summary_of(digest["matches"])
        digest["subject"] = f"{rule.name} · {digest['sitting']}"
        return self.store.save_digest(digest)

    def alert_notice(self, rule: Rule, m: dict, line: dict, sitting: dict, digest: dict) -> Notice:
        return Notice(kind="alert", rule_id=rule.id, rule_name=rule.name, session=m["session"],
                      sitting=sitting.get("title") or m["session"],
                      subject=f"{KIND_LABEL.get(m['kind'], m['kind']).capitalize()}: {m['text'][:140]}",
                      lines=[line], summary=f"{digest['summary']} so far in {digest['sitting']}",
                      links={"highlight": self.action_url("highlight", m["id"]), "mute": self.action_url("mute", rule.id),
                             "clip": line["links"].get("clip"), "moment": line["links"].get("moment"),
                             "digest": f"{self.public_url}/alerts/digest/{quote(digest['id'], safe='')}"},
                      digest_id=digest["id"], version=digest["version"], match=m)

    def digest_notice(self, rule: Rule, digest: dict) -> Notice:
        last = digest["lines"][-1] if digest["lines"] else {}
        return Notice(kind="digest", rule_id=rule.id, rule_name=rule.name, session=digest["session"],
                      sitting=digest["sitting"], subject=digest["subject"], lines=digest["lines"],
                      summary=digest["summary"],
                      links={"mute": self.action_url("mute", rule.id),
                             "highlight": self.action_url("highlight", last["id"]) if last.get("id") else None,
                             "clip": (last.get("links") or {}).get("clip"),
                             "moment": (last.get("links") or {}).get("moment"),
                             "digest": f"{self.public_url}/alerts/digest/{quote(digest['id'], safe='')}"},
                      digest_id=digest["id"], version=digest["version"])

    async def deliver(self, rule: Rule, ch: dict, notice: Notice) -> Result:
        delivery = f"d_{secrets.token_hex(6)}"
        result = await self.channels.send(ch, notice, delivery)
        entry = self.store.log_delivery(rule.id, notice.session, ch.get("kind", "?"), result.status,
                                        delivery=delivery, kind=notice.kind, target=result.target,
                                        detail=result.detail, attempts=result.attempts,
                                        digest=notice.digest_id, version=notice.version,
                                        subject=notice.subject[:200])
        self.broadcast({"type": "delivery", **entry})
        if result.status == "failed":
            log.warning("alerts: %s delivery for rule %s failed: %s", ch.get("kind"), rule.id, result.detail)
        return result

    async def send_email_digest(self, rule: Rule, ch: dict, digest: dict) -> Result:
        result = await self.deliver(rule, ch, self.digest_notice(rule, digest))
        if result.status in ("sent", "outbox"):
            digest = self.store.digest(digest["id"]) or digest
            digest["emailed_version"] = digest["version"]
            self.store.save_digest(digest)
        return result

    # -- closing digests -----------------------------------------------------------------------------
    async def close_digest(self, digest_id: str, force: bool = False) -> dict | None:
        digest = self.store.digest(digest_id)
        if not digest or (digest.get("closed") and not force):
            return digest
        rule = self.store.rule(digest["rule_id"])
        if rule and not rule.muted(self.clock()):
            for ch in rule.channels:
                kind = ch.get("kind")
                if kind == "email":
                    if digest.get("emailed_version", 0) < digest["version"] or force:
                        await self.send_email_digest(rule, ch, digest)
                elif rule.urgency == "digest" or force:
                    if digest.get("sent_version", 0) < digest["version"] or force:
                        await self.deliver(rule, ch, self.digest_notice(rule, digest))
            digest = self.store.digest(digest_id) or digest
            digest["sent_version"] = digest["version"]
        digest["closed"] = True
        digest["closed_at"] = self.clock()
        self.store.save_digest(digest)
        self.broadcast({"type": "digest.closed", "id": digest_id, "session": digest["session"]})
        return digest

    async def close_session(self, session: str) -> int:
        n = 0
        for d in self.store.digests(open_only=True, limit=1000):
            if d["session"] == session:
                await self.close_digest(d["id"])
                n += 1
        return n

    async def sweep(self, idle: float) -> int:
        """Close digests nothing was added to for `idle` seconds."""
        n = 0
        now = self.clock()
        for d in self.store.digests(open_only=True, limit=1000):
            if now - d.get("updated", now) >= idle:
                await self.close_digest(d["id"])
                n += 1
        return n

    # -- actions from links (Slack buttons, email) ------------------------------------------------------
    def mute_today(self, rule_id: str) -> Rule | None:
        rule = self.store.rule(rule_id)
        if not rule:
            return None
        now = datetime.fromtimestamp(self.clock(), UK)
        end = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        rule.muted_until = end.timestamp()
        self.store.save_rule(rule)
        self.rules_changed()
        self.broadcast({"type": "rule.muted", "rule_id": rule_id, "muted_until": rule.muted_until})
        return rule

    def highlight(self, match_id: str) -> dict | None:
        rows = self.store.matches(limit=5000)
        m = next((x for x in rows if x["id"] == match_id), None)
        if not m:
            return None
        self.store.log_delivery(m["rule_id"], m["session"], "dashboard", "highlighted", match=match_id, text=m["text"][:200])
        self.broadcast({"type": "highlight", "match": m})
        return m

    # -- dashboards --------------------------------------------------------------------------------------
    def broadcast(self, event: dict) -> None:
        for q in tuple(self.listeners):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.listeners.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.listeners.discard(q)
