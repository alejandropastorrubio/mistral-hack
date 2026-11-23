"""Read-only invited dashboard with one server-driven run of the Travers extract.

Run with python -m despatch.live.invitation next to the existing localhost:8080
backend. Publish only the localhost:8920 listener. The invitation file under
_local/invitation is private. Removing it revokes all browsers.
"""
import asyncio
import base64
from collections import deque
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .push_audio import push
from .sessions import IMPORTED, ROOT, VIDEO_DIR, all_sessions

BASE = "http://127.0.0.1:8080"
CLIP = "2026-11-17-sriram-travers-tax-base"
preview = os.getenv("MARX_OWNER_PREVIEW") == "1"
extended = os.getenv("MARX_EXTENDED_CLIP") == "1"
if extended:
    CLIP += "-extended"
clip_seconds = 148.56 if extended else 47.36
SESSION = CLIP + ("-owner-preview" if preview else "-invited")
DIR = ROOT / "_local" / ("invitation-preview" if preview else "invitation")
KEY = DIR / "access.json"
WEB = ROOT / "web"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
task = None


def credentials():
    if os.getenv("MARX_INVITE_TOKEN"):
        return {"token": os.environ["MARX_INVITE_TOKEN"], "expires": float(os.environ["MARX_INVITE_EXPIRES"])}
    try:
        return json.loads(KEY.read_text())
    except FileNotFoundError:
        return {"token": "", "expires": 0}


def cookie_value(token):
    return hmac.new(token.encode(), b"invited-browser", hashlib.sha256).hexdigest()


@app.middleware("http")
async def protect(request, next_handler):
    cfg = credentials()
    opened = request.url.path in {"/invite", "/unlock"}
    cookie = request.cookies.get("marx_guest", "")
    if cfg["expires"] <= time.time() or (not opened and not secrets.compare_digest(cookie, cookie_value(cfg["token"]))):
        return HTMLResponse("This invitation is unavailable.", 403)
    if request.method == "POST" and request.headers.get("x-marx-action") != "invite":
        return HTMLResponse("Forbidden", 403)
    response = await next_handler(request)
    response.headers.update({"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
                             "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"})
    return response


@app.get("/invite")
def invite():
    return HTMLResponse("""<!doctype html><title>Marx invitation</title><p>Opening private demo…</p>
<script>const token=location.hash.slice(1);history.replaceState(null,'','/invite');
fetch('/unlock',{method:'POST',headers:{'X-Marx-Action':'invite','Authorization':'Bearer '+token}})
.then(r=>{if(r.ok)location.replace('/');else document.querySelector('p').textContent='This invitation is unavailable.'})
.catch(()=>document.querySelector('p').textContent='Connection failed. Reopen the original invitation.')</script>""")


@app.post("/unlock")
def unlock(request: Request):
    cfg = credentials()
    provided = request.headers.get("authorization", "").encode()
    derived = hmac.digest(cfg["token"].encode(), b"short-invite", "sha256")[:16]
    short = base64.urlsafe_b64encode(derived).rstrip(b"=")
    if not (secrets.compare_digest(provided, b"Bearer " + cfg["token"].encode()) or
            secrets.compare_digest(provided, b"Bearer " + short)):
        raise HTTPException(403)
    response = JSONResponse({"ok": True})
    response.set_cookie("marx_guest", cookie_value(cfg["token"]), httponly=True, secure=True,
                        samesite="strict", max_age=max(0, int(cfg["expires"]-time.time())))
    return response


def database():
    if os.getenv("MARX_DATABASE_URL"):
        import psycopg
        return psycopg.connect(os.environ["MARX_DATABASE_URL"])
    return sqlite3.connect(DIR / ("extended-run.sqlite" if extended else "run.sqlite"))


param = "%s" if os.getenv("MARX_DATABASE_URL") else "?"


def status():
    with contextlib.closing(database()) as db:
        row = db.execute("SELECT state,started FROM guest_runs WHERE session=" + param, (SESSION,)).fetchone()
    return {"state": row[0], "started": row[1]} if row else {"state": "ready", "started": None}


async def analyse():
    state = "finished"
    try:
        await asyncio.wait_for(push(BASE, SESSION, 0, clip_seconds, 1), timeout=clip_seconds + 120)
    except (Exception, SystemExit, asyncio.CancelledError):
        state = "interrupted"
    finally:
        with contextlib.closing(database()) as db, db:
            db.execute(f"UPDATE guest_runs SET state={param} WHERE session={param}", (state,SESSION))


@app.post("/run")
async def start():
    global task
    with contextlib.closing(database()) as db, db:
        created = db.execute(f"INSERT INTO guest_runs VALUES ({param},'running',{param}) ON CONFLICT (session) DO NOTHING", (SESSION,time.time())).rowcount
    if created:
        task = asyncio.create_task(analyse())
    return status()


app.get("/run")(status)


@app.get("/live/sessions")
def sessions():
    return {"default": SESSION, "sessions": [all_sessions()[SESSION].public()]}


@app.get("/live/chapters")
def chapters():
    return {"chapters": []}


@app.get("/live/state")
async def snapshot():
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(BASE + "/live/state", params={"session": SESSION})
        response.raise_for_status()
        return response.json()


# Short JSON requests also work through proxies that buffer streaming responses.
history = deque(maxlen=2048)
sequence = 0
reader = None


async def relay():
    global sequence
    while credentials()["expires"] > time.time():
        try:
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream("GET", BASE + "/live/stream", params={"session": SESSION}) as upstream:
                    upstream.raise_for_status()
                    async for line in upstream.aiter_lines():
                        if line.startswith("data: "):
                            event = json.loads(line[6:])
                            sequence += 1
                            history.append((sequence, event))
        except (httpx.HTTPError, ValueError):
            pass
        sequence += 1
        history.append((sequence, {"type":"snapshot_required"}))
        await asyncio.sleep(2)


@app.get("/events")
async def events(after: int = -1):
    global reader
    if reader is None or reader.done():
        reader = asyncio.create_task(relay())
    missed = bool(history and 0 <= after < history[0][0] - 1) or after > sequence
    return {"cursor": sequence, "missed": missed, "events":
            [ev for n,ev in history if n > after] if after >= 0 and not missed else []}


@app.get("/")
def dashboard():
    html = (WEB / "index.html").read_text().replace('src="app.js"', 'data-invited="true" src="app.js"')
    return HTMLResponse(html)


@app.get("/sample")
def sample():
    recorded = DIR / "rehearsal.html"
    excerpt = recorded.read_text() if recorded.is_file() and not extended else ""
    return HTMLResponse("""<!doctype html><meta name="viewport" content="width=device-width"><title>Marx · Worked example</title>
<main style="max-width:40rem;margin:8vh auto;padding:1rem;font:1.2rem/1.6 system-ui">
<p>Marx · Editorial example</p><h1>Two taxes, two different bases</h1>
<p>At 00:35 Tony Travers distinguishes Corporation Tax from business rates. UK Corporation Tax is based on taxable profits. In England, business rates are based on the rateable value of the property.</p>
<p><a href="https://www.gov.uk/corporation-tax">Corporation Tax</a> · <a href="https://www.gov.uk/introduction-to-business-rates/how-your-rates-are-calculated">How business rates are calculated</a></p>
<p>This example was prepared before the demo.</p>""" + excerpt + """<a href="/">Return to the clip</a></main>""")


@app.get("/{asset:path}")
def asset(asset: str):
    if asset == "media/" + CLIP + ".mp4":
        return FileResponse(VIDEO_DIR / (CLIP + ".mp4"))
    allowed = {"styles.css", "app.js", "brand/marx-logo.svg", "brand/marx-icon.svg",
               "portraits/tony-travers.jpg", "portraits/aditi-sriram.jpg", "portraits/chris-curtis.jpg", "portraits/dan-neidle.jpg"}
    if asset not in allowed:
        raise HTTPException(404)
    return FileResponse(WEB / asset)


if __name__ == "__main__":
    DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not KEY.exists() and not os.getenv("MARX_INVITE_TOKEN"):
        with os.fdopen(os.open(KEY, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            json.dump({"token":secrets.token_urlsafe(32), "expires":time.time()+72*3600}, f)
    settings = json.loads((IMPORTED / (CLIP+".json")).read_text())
    settings["id"] = SESSION
    (IMPORTED / (SESSION+".json")).write_text(json.dumps(settings))
    with contextlib.closing(database()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS guest_runs (session TEXT PRIMARY KEY, state TEXT, started DOUBLE PRECISION)")
        if not os.getenv("MARX_DATABASE_URL") and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run'").fetchone():
            db.execute("INSERT OR IGNORE INTO guest_runs SELECT ?, state, started FROM run", (SESSION,))
        db.execute(f"UPDATE guest_runs SET state='interrupted' WHERE state='running' AND session={param}", (SESSION,))
    uvicorn.run(app, host="0.0.0.0" if os.getenv("RENDER") else "127.0.0.1", port=int(os.getenv("PORT", 8921 if preview else 8920)), access_log=False)
