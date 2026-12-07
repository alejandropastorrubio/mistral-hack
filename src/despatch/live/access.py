"""Optional shared password for a server reachable from the internet (DESPATCH_ACCESS_KEY).

A visitor opens any page with ?key=<password> once (or types it into the form) and gets a cookie.
The cookie also covers /live/audio, so a shared link can drive the analysis. Requests from this
machine that did not come through a proxy (the fact-check worker talking to /hub) skip the check.
"""

from __future__ import annotations

import hashlib
import hmac
import html
from http.cookies import SimpleCookie
from urllib.parse import parse_qsl, urlencode

COOKIE = "arco_key"
LOOPBACK = {"127.0.0.1", "::1"}

FORM = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Arco</title><style>body{font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;margin:0 16px}
form{display:flex;gap:8px;flex-wrap:wrap}input,button{font:inherit;padding:8px 12px}</style></head>
<body><form method="get">{hidden}<label for="key">Password</label><input id="key" name="key" type="password" autofocus required>
<button>Open</button></form></body></html>"""


class AccessGate:
    def __init__(self, app, key: str):
        self.app = app
        self.token = hashlib.sha256(f"arco:{key}".encode()).hexdigest()
        self.key = key

    def _cookie_ok(self, headers: dict[bytes, bytes]) -> bool:
        jar = SimpleCookie()
        jar.load(headers.get(b"cookie", b"").decode("latin-1"))
        got = jar.get(COOKIE)
        return bool(got) and hmac.compare_digest(got.value, self.token)

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        local = (scope.get("client") or ("",))[0] in LOOPBACK and b"x-forwarded-for" not in headers
        if local:                                              # not through a proxy
            return await self.app(scope, receive, send)
        if self._cookie_ok(headers):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()                                    # websocket.connect
            return await send({"type": "websocket.close", "code": 1008})
        query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        given = next((v for k, v in query if k == "key"), None)
        if given is not None and hmac.compare_digest(given.encode(), self.key.encode()):
            rest = urlencode([(k, v) for k, v in query if k != "key"])
            secure = "; Secure" if scope.get("scheme") == "https" or headers.get(b"x-forwarded-proto") == b"https" else ""
            await send({"type": "http.response.start", "status": 303, "headers": [
                (b"location", (scope["path"] + (f"?{rest}" if rest else "")).encode()),
                (b"set-cookie", f"{COOKIE}={self.token}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax{secure}".encode()),
            ]})
            return await send({"type": "http.response.body", "body": b""})
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"text/html; charset=utf-8")]})
        hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in query if k != "key")
        await send({"type": "http.response.body", "body": FORM.replace("{hidden}", hidden).encode()})
