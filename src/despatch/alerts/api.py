"""The alerts service inside the live server: one hub subscription in, HTTP API and SSE out.

    service = AlertService(hub, root=ROOT / "_local/alerts", public_url=..., sittings=..., followed=...)
    api.include_router(service.router)          # before the "/" static mount
    tasks = service.start(http_client)          # in the lifespan; service.stop() on the way out

Endpoints (all JSON unless said):
  GET  /alerts/rules                 rules (channel secrets masked)
  POST /alerts/rules                 create      PUT /alerts/rules/{id}  update      DELETE /alerts/rules/{id}
  POST /alerts/propose               {sentence} -> draft rule from Mistral (F3)
  POST /alerts/preview               {rule} -> how often it would have fired over the logged sittings
  POST /alerts/import                {watch} -> rules from the browser's old localStorage list
  POST /alerts/rules/{id}/test       send a test message to the rule's channels
  GET  /alerts/matches               alerts raised (?session=&rule=)
  GET  /alerts/deliveries            what was sent where, with status
  GET  /alerts/digests               digests        POST /alerts/digests/{id}/send   close and send now
  GET  /alerts/digest/{id}           HTML: the digest, always the latest version
  GET  /alerts/act?do=&target=&sig=  signed links: mute (Mute today), highlight (Highlight)
  GET  /alerts/channels              email mode (SMTP or outbox), TTS availability
  GET  /alerts/stream                SSE: alert, delivery, digest.closed, rule.muted, highlight
  POST /alerts/speak                 {text} -> audio/mpeg (Voxtral TTS), 503 when unavailable (F8)
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import glob
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from collections import OrderedDict
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path
from typing import Callable

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from .calllist import CallListWatcher
from .channels import Channels, Notice, channel_problem
from .engine import AlertEngine, load_key
from .nl import propose
from .preview import replay, sittings_in
from .rules import Rule, import_watch_rules
from .store import AlertStore, keep_secrets, public_rule

log = logging.getLogger("despatch.alerts")
TTS_MODEL = os.getenv("DESPATCH_TTS_MODEL", "voxtral-mini-tts-latest")
TTS_VOICE = os.getenv("DESPATCH_TTS_VOICE", "gb_oliver_neutral")


# -- the archive the preview replays ----------------------------------------------------------------
def read_log(path: Path) -> list[dict]:
    """Events of a hub log (.sqlite3 or .jsonl), read from a copy so the original is never touched."""
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / path.name
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copyfile(src, str(copy) + suffix)
        db = sqlite3.connect(copy)
        try:
            return [json.loads(b) for (b,) in db.execute("SELECT body FROM events ORDER BY seq")]
        except sqlite3.DatabaseError:
            return []
        finally:
            db.close()


class Archive:
    """Sittings for previews: this server's log plus any extra logs named in DESPATCH_ALERTS_ARCHIVE
    (comma-separated globs). A sitting found in several logs is taken from the one with most events."""

    def __init__(self, live_events: Callable[[], list[dict]], extra: str | None = None, ttl: float = 300.0):
        self.live_events = live_events
        self.extra = extra if extra is not None else os.getenv("DESPATCH_ALERTS_ARCHIVE", "")
        self.ttl = ttl
        self.cached: tuple[float, dict[str, list[dict]]] | None = None

    def extra_paths(self) -> list[Path]:
        out = []
        for pattern in filter(None, (p.strip() for p in self.extra.split(","))):
            out += [Path(p) for p in sorted(glob.glob(os.path.expanduser(pattern))) if not p.endswith(("-wal", "-shm"))]
        return out

    def sittings(self) -> dict[str, list[dict]]:
        if not self.cached or time.monotonic() - self.cached[0] > self.ttl:
            best: dict[str, list[dict]] = {}
            for path in self.extra_paths():
                try:
                    for s, evs in sittings_in(read_log(path)).items():
                        if len(evs) > len(best.get(s, [])):
                            best[s] = evs
                except (OSError, ValueError, sqlite3.Error) as error:
                    log.info("alerts: could not read archive %s: %s", path.name, type(error).__name__)
            self.cached = (time.monotonic(), best)
        out = dict(self.cached[1])
        for s, evs in sittings_in(self.live_events()).items():     # this server's log is always fresh
            if len(evs) >= len(out.get(s, [])):
                out[s] = evs
        return out


class AlertService:
    def __init__(self, hub, *, root: Path, public_url: str, sittings: Callable[[], dict] = dict,
                 followed: Callable[[], dict[str, str]] = dict, archive: Archive | None = None,
                 channels: Channels | None = None):
        self.hub = hub
        self.root = Path(root)
        self.store = AlertStore(self.root / "alerts.sqlite3")
        self.channels = channels or Channels(self.root / "outbox")
        self.all_sittings = sittings          # () -> {id: SessionConfig}
        self.followed = followed              # () -> {parliamentlive event id: session id}
        self._sittings_at, self._sittings = 0.0, {}
        self.engine = AlertEngine(self.store, self.channels, public_url=public_url,
                                  key=load_key(self.root / "secret.key"), sittings=self.sitting,
                                  history=lambda s: hub.session_events(s))
        self.archive = archive or Archive(lambda: hub.events)
        self.tasks: list[asyncio.Task] = []
        self.http: httpx.AsyncClient | None = None
        self.tts_cache: OrderedDict[str, bytes] = OrderedDict()
        self.watcher: CallListWatcher | None = None
        self.router = build_router(self)

    # -- what the engine knows about sittings ----------------------------------------------------
    def sitting(self, session: str) -> dict | None:
        if time.monotonic() - self._sittings_at > 30:
            try:
                self._sittings = self.all_sittings() or {}
            except Exception:  # noqa: BLE001
                self._sittings = {}
            self._sittings_at = time.monotonic()
        cfg = self._sittings.get(session)
        if cfg is None:
            return None
        return {"title": cfg.title, "date": cfg.date, "clip_start_utc": cfg.clip_start_utc,
                "parliamentlive_event": cfg.parliamentlive_event}

    def sitting_or_guess(self, session: str) -> dict:
        return self.sitting(session) or self.engine.extra_sittings.get(session) or {"title": session, "date": session[:10]}

    # -- background work ---------------------------------------------------------------------------
    async def consume(self):
        """The single hook: every durable event of every sitting, as the hub stores it."""
        sub = self.hub.subscribe(None, None)
        try:
            while True:
                _, event = await sub.queue.get()
                try:
                    await self.engine.handle(event)
                except Exception as error:  # noqa: BLE001  alerts never stop the live chain
                    log.warning("alerts: %s event not handled: %s", event.get("type"), error)
        finally:
            self.hub.unsubscribe(sub)

    async def sweep(self, idle: float):
        while True:
            await asyncio.sleep(60)
            with contextlib.suppress(Exception):
                await self.engine.sweep(idle)

    async def poll_calls(self, every: float):
        while True:
            with contextlib.suppress(Exception):
                await self.watcher.tick()
            await asyncio.sleep(every)

    def start(self, http: httpx.AsyncClient, week=None) -> list[asyncio.Task]:
        self.http = http
        self.tasks.append(asyncio.create_task(self.consume()))
        self.tasks.append(asyncio.create_task(self.sweep(float(os.getenv("DESPATCH_ALERTS_DIGEST_IDLE", "2700")))))
        if os.getenv("DESPATCH_ALERTS_CALLLIST", "1") == "1":
            self.watcher = self.make_watcher(http, week)
            self.tasks.append(asyncio.create_task(self.poll_calls(float(os.getenv("DESPATCH_ALERTS_CALLLIST_EVERY", "90")))))
        return self.tasks

    def make_watcher(self, http: httpx.AsyncClient, week=None) -> CallListWatcher:
        from despatch.live.feeds import ParliamentLiveLog

        async def events():
            followed = self.followed()
            out = {e: {"id": e, "title": None, "started": True} for e in followed}
            if week is not None:
                try:
                    data = await week.get(http, 0, 0)
                    for day in data.get("days", []):
                        for ev in day.get("events", []):
                            if ev.get("status") in ("live", "upcoming", "due") and ev.get("house") == "Commons":
                                out[ev["id"]] = {**out.get(ev["id"], {}), **ev}
                except (httpx.HTTPError, ValueError):
                    pass
            return list(out.values())

        async def share(event_id: str) -> dict:
            res = await http.get(f"https://www.parliamentlive.tv/Event/GetShareVideo/{event_id}", timeout=20)
            res.raise_for_status()
            return res.json()

        async def entries(event_id: str, start: str) -> list[tuple[str, str]]:
            feed = await ParliamentLiveLog(event_id, start).load(http)
            return [(e.utc, e.label) for e in feed.entries]

        return CallListWatcher(self.engine, events=events, share=share, log=entries,
                               session_for=lambda e: self.followed().get(e))

    async def stop(self):
        for t in self.tasks:
            t.cancel()
        self.tasks.clear()

    # -- TTS (F8) ------------------------------------------------------------------------------------
    async def speak(self, text: str) -> bytes:
        text = " ".join(text.split())[:400]
        key = hashlib.sha256(text.encode()).hexdigest()
        if key in self.tts_cache:
            self.tts_cache.move_to_end(key)
            return self.tts_cache[key]
        from mistralai.client import Mistral
        api_key = os.getenv("MISTRAL_API_KEY")
        if not api_key:
            raise RuntimeError("no MISTRAL_API_KEY")
        client = Mistral(api_key=api_key, timeout_ms=30000)
        res = await client.audio.speech.complete_async(input=text, model=TTS_MODEL, voice_id=TTS_VOICE,
                                                       response_format="mp3")
        audio = base64.b64decode(res.audio_data)
        self.tts_cache[key] = audio
        while len(self.tts_cache) > 64:
            self.tts_cache.popitem(last=False)
        return audio


def _err(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def validate_rule(rule: Rule) -> str | None:
    if not rule.triggers:
        return "choose at least one trigger"
    for ch in rule.channels:
        problem = channel_problem(ch)
        if problem:
            return f"{ch.get('kind')}: {problem}"
    if "mention" in rule.triggers and not (rule.terms or rule.topics):
        return "add words, organisations or topics to look for"
    if {"speaks", "call_list"} & set(rule.triggers) and not rule.people:
        return "add the people to watch"
    return None


def digest_page(d: dict) -> str:
    items = "".join(
        f"<li><b>{escape(ln.get('when') or '')}</b> {escape(ln['text'])}"
        + (f' <a href="{escape(ln["links"]["moment"])}">Go</a>' if (ln.get("links") or {}).get("moment") else "")
        + (f' · <a href="{escape(ln["links"]["clip"])}">Clip</a>' if (ln.get("links") or {}).get("clip") else "")
        + "</li>" for ln in d.get("lines", []))
    when = datetime.fromtimestamp(d.get("updated", time.time()), timezone.utc).strftime("%H:%M UTC")
    state = "Final" if d.get("closed") else "Updating as the sitting goes on"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="30"><title>{escape(d.get('subject') or 'Marx digest')}</title>
<style>:root{{color-scheme:light dark;--fg:#1d1d1f;--bg:#fbfbf8;--muted:#6b6b6b}}
@media (prefers-color-scheme:dark){{:root{{--fg:#eee;--bg:#161616;--muted:#9a9a9a}}}}
body{{font:16px/1.5 system-ui,sans-serif;color:var(--fg);background:var(--bg);max-width:46rem;margin:2rem auto;padding:0 16px}}
li{{margin:.5rem 0}} .muted{{color:var(--muted)}}</style></head><body>
<p class="muted">Marx · {escape(d.get('rule_name') or '')}</p><h1>{escape(d.get('sitting') or '')}</h1>
<p><b>{escape(d.get('summary') or '')}</b></p><ul>{items}</ul>
<p class="muted">{state} · version {d.get('version')} · {when}</p></body></html>"""


def build_router(svc: AlertService) -> APIRouter:
    r = APIRouter()
    engine, store = svc.engine, svc.store

    @r.get("/alerts/rules")
    async def list_rules():
        return {"rules": [public_rule(x) for x in store.rules()]}

    @r.post("/alerts/rules")
    async def create_rule(request: Request):
        data = await request.json()
        data.pop("id", None)
        rule = Rule.from_dict(data)
        problem = validate_rule(rule)
        if problem:
            return _err(problem)
        store.save_rule(rule)
        engine.rules_changed()
        return public_rule(rule)

    @r.put("/alerts/rules/{rule_id}")
    async def update_rule(rule_id: str, request: Request):
        old = store.rule(rule_id)
        if not old:
            return _err("no such alert", 404)
        data = await request.json()
        data["id"], data["created_at"] = rule_id, old.created_at
        data["channels"] = keep_secrets(data.get("channels") or [], old.channels)
        if "muted_until" not in data:
            data["muted_until"] = old.muted_until
        rule = Rule.from_dict(data)
        problem = validate_rule(rule)
        if problem:
            return _err(problem)
        store.save_rule(rule)
        engine.rules_changed()
        return public_rule(rule)

    @r.delete("/alerts/rules/{rule_id}")
    async def delete_rule(rule_id: str):
        ok = store.delete_rule(rule_id)
        engine.rules_changed()
        return {"deleted": ok}

    @r.post("/alerts/propose")
    async def propose_rule(request: Request):
        body = await request.json()
        try:
            return await propose(str(body.get("sentence") or ""))
        except ValueError as error:
            return _err(str(error))

    @r.post("/alerts/preview")
    async def preview(request: Request):
        body = await request.json()
        rule = Rule.from_dict(body.get("rule") or body)
        sittings = await asyncio.to_thread(svc.archive.sittings)
        today = date.fromisoformat(body["today"]) if body.get("today") else date.today()
        return replay(rule, sittings, svc.sitting_or_guess, today)

    @r.post("/alerts/import")
    async def import_watch(request: Request):
        body = await request.json()
        rules = import_watch_rules(body.get("watch") or body)
        existing = {(tuple(x.keywords), tuple(x.people), tuple(x.triggers)) for x in store.rules()}
        made = []
        for rule in rules:
            if (tuple(rule.keywords), tuple(rule.people), tuple(rule.triggers)) in existing:
                continue
            store.save_rule(rule)
            made.append(public_rule(rule))
        engine.rules_changed()
        return {"imported": made}

    @r.post("/alerts/rules/{rule_id}/test")
    async def test_rule(rule_id: str):
        rule = store.rule(rule_id)
        if not rule:
            return _err("no such alert", 404)
        notice = Notice(kind="alert", rule_id=rule.id, rule_name=rule.name, session="test", sitting="Test message",
                        subject=f"Test: {rule.name}", lines=[{"text": "This is a test alert from Marx.", "when": "",
                                                               "kind": "test", "id": "test", "links": {}}],
                        summary="If you can read this, the channel works.",
                        links={"mute": engine.action_url("mute", rule.id)})
        results = []
        for ch in rule.channels:
            res = await engine.deliver(rule, ch, notice)
            results.append({"channel": ch.get("kind"), "status": res.status, "detail": res.detail, "target": res.target})
        return {"results": results}

    @r.get("/alerts/matches")
    async def matches(session: str | None = None, rule: str | None = None, limit: int = 200):
        return {"matches": store.matches(rule, session, min(max(limit, 1), 1000))}

    @r.get("/alerts/deliveries")
    async def deliveries(limit: int = 100, rule: str | None = None):
        return {"deliveries": store.deliveries(min(max(limit, 1), 500), rule)}

    @r.get("/alerts/digests")
    async def digests(limit: int = 50):
        return {"digests": store.digests(limit=min(max(limit, 1), 500))}

    @r.post("/alerts/digests/{digest_id:path}/send")
    async def send_digest(digest_id: str):
        d = await engine.close_digest(digest_id, force=True)
        return d or _err("no such digest", 404)

    @r.get("/alerts/digest/{digest_id:path}")
    async def show_digest(digest_id: str):
        d = store.digest(digest_id)
        if not d:
            return HTMLResponse("<p>No such digest.</p>", status_code=404)
        return HTMLResponse(digest_page(d))

    @r.get("/alerts/act")
    async def act(do: str, target: str, sig: str):
        if do not in ("mute", "highlight") or not engine.check_sig(do, target, sig):
            return HTMLResponse("<p>This link is not valid.</p>", status_code=403)
        if do == "mute":
            rule = engine.mute_today(target)
            if not rule:
                return HTMLResponse("<p>That alert no longer exists.</p>", status_code=404)
            return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>Muted</title><body style='font:16px system-ui;"
                                f"max-width:40rem;margin:2rem auto;padding:0 16px'><p><b>{escape(rule.name)}</b> is muted "
                                f"until midnight (UK time).</p></body>")
        m = engine.highlight(target)
        if not m:
            return HTMLResponse("<p>That alert no longer exists.</p>", status_code=404)
        return RedirectResponse(engine.moment_url(m["session"], m.get("t")), status_code=303)

    @r.get("/alerts/channels")
    async def channels_status():
        return {"email": svc.channels.email_status(), "tts": {"model": TTS_MODEL, "voice": TTS_VOICE,
                                                               "available": bool(os.getenv("MISTRAL_API_KEY"))},
                "calllist": {"enabled": svc.watcher is not None,
                             "watching": svc.watcher.last if svc.watcher else {}}}

    @r.get("/alerts/stream")
    async def stream(request: Request):
        q = engine.subscribe()

        async def events():
            try:
                yield "retry: 3000\n: connected\n\n"
                while True:
                    try:
                        item = await asyncio.wait_for(q.get(), 15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            finally:
                engine.unsubscribe(q)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @r.post("/alerts/speak")
    async def speak(request: Request):
        body = await request.json()
        text = str(body.get("text") or "").strip()
        if not text:
            return _err("nothing to say")
        try:
            audio = await svc.speak(text)
        except Exception as error:  # noqa: BLE001  the dashboard falls back to the browser's voice
            return _err(f"text to speech unavailable ({type(error).__name__})", 503)
        return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=3600"})

    return r
