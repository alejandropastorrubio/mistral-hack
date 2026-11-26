"""Where alerts go (F6): email, Slack incoming webhooks and generic signed webhooks.

- Email: SMTP when `DESPATCH_SMTP_HOST` is set (`_PORT`, `_USER`, `_PASSWORD`, `_FROM`, `_TLS` =
  starttls | ssl | none); otherwise the message is written as an .eml file to _local/alerts/outbox/
  (and the dashboard says so). A digest keeps one file, rewritten in place, and one Message-ID
  thread (F5).
- Slack: an incoming webhook (https://hooks.slack.com/...), Block Kit with three link buttons:
  Highlight, Mute today, Clip link. Incoming webhooks cannot receive button clicks, so the buttons
  are signed links back to this server.
- Webhook: JSON POST signed with HMAC-SHA256 (`X-Marx-Signature: t=<unix>,v1=<hex>` over
  "<t>.<body>"), retried with backoff on network errors, 429 and 5xx, never on other 4xx.

Every outgoing URL is checked first: https only, no credentials in it, no localhost or private,
link-local or reserved addresses (also after DNS resolution). Webhook URLs and SMTP passwords are
never logged: deliveries record the channel kind and host only.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import smtplib
import socket
import ssl
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("despatch.alerts")


# -- URL safety ------------------------------------------------------------------------------------
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa")


def _bad_ip(ip: ipaddress._BaseAddress) -> bool:
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
            or ip.is_unspecified or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None
                                     and _bad_ip(ip.ipv4_mapped)))


def url_problem(url: str | None, resolve: bool = True, resolver=None) -> str | None:
    """Why this URL must not be called, or None. `resolve` also checks where the name points."""
    if not url or not isinstance(url, str):
        return "no URL"
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return "not a URL"
    if parts.scheme != "https":
        return "only https URLs are allowed"
    if parts.username or parts.password:
        return "credentials in the URL are not allowed"
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        return "the URL has no host"
    if host == "localhost" or host.endswith(BLOCKED_SUFFIXES) or "." not in host and ":" not in host:
        return "local addresses are not allowed"
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return "private or local addresses are not allowed" if _bad_ip(literal) else None
    if not resolve:
        return None
    try:
        infos = (resolver or socket.getaddrinfo)(host, parts.port or 443, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return "the host does not resolve"
    for info in infos:
        try:
            if _bad_ip(ipaddress.ip_address(info[4][0])):
                return "the host points to a private or local address"
        except ValueError:
            return "the host does not resolve to an IP address"
    return None


def host_of(url: str | None) -> str:
    try:
        return urlsplit(url or "").hostname or "?"
    except ValueError:
        return "?"


def channel_problem(ch: dict, resolve: bool = False) -> str | None:
    """Validation for the editor (no DNS by default: that is done before each send)."""
    kind = ch.get("kind")
    if kind == "email":
        to = ch.get("to") or []
        if isinstance(to, str):
            to = [x.strip() for x in to.split(",") if x.strip()]
        if not to:
            return "add at least one email address"
        bad = [a for a in to if "@" not in a or " " in a or len(a) > 200]
        return f"not an email address: {bad[0]}" if bad else None
    if kind == "slack":
        problem = url_problem(ch.get("url"), resolve=resolve)
        if problem:
            return problem
        if host_of(ch.get("url")) != "hooks.slack.com":
            return "a Slack incoming webhook starts with https://hooks.slack.com/"
        return None
    if kind == "webhook":
        return url_problem(ch.get("url"), resolve=resolve)
    if kind == "browser":
        return None
    return f"unknown channel: {kind}"


def email_list(value) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    return [x.strip() for x in value or [] if x and x.strip()]


# -- what is sent ---------------------------------------------------------------------------------------
@dataclass
class Notice:
    """One thing to deliver: a single alert (urgency now) or a digest (one per rule and sitting)."""
    kind: str                       # alert | digest
    rule_id: str
    rule_name: str
    session: str
    sitting: str                    # sitting title
    subject: str
    lines: list[dict]               # [{text, when, kind, links: {moment, clip}}]
    summary: str = ""               # "3 matches · 1 dodge · 1 false claim"
    links: dict = field(default_factory=dict)     # highlight, mute, clip, moment, digest
    digest_id: str | None = None
    version: int = 1
    match: dict | None = None

    def text(self) -> str:
        out = [self.subject, ""]
        if self.summary:
            out += [self.summary, ""]
        for ln in self.lines:
            out.append(f"• {ln.get('when') or ''} {ln['text']}".strip())
            if (ln.get("links") or {}).get("moment"):
                out.append(f"  {ln['links']['moment']}")
        if self.links.get("digest"):
            out += ["", f"Always up to date: {self.links['digest']}"]
        if self.links.get("mute"):
            out += [f"Mute this alert for today: {self.links['mute']}"]
        return "\n".join(out) + "\n"

    def html(self) -> str:
        items = "".join(
            f"<li><b>{escape(ln.get('when') or '')}</b> {escape(ln['text'])}"
            + (f' · <a href="{escape(ln["links"]["moment"])}">Go to the moment</a>' if (ln.get("links") or {}).get("moment") else "")
            + (f' · <a href="{escape(ln["links"]["clip"])}">Clip</a>' if (ln.get("links") or {}).get("clip") else "")
            + "</li>" for ln in self.lines)
        foot = ""
        if self.links.get("digest"):
            foot += f'<p><a href="{escape(self.links["digest"])}">Always up to date in Marx</a></p>'
        if self.links.get("mute"):
            foot += f'<p style="color:#666"><a href="{escape(self.links["mute"])}">Mute this alert for today</a></p>'
        return (f"<html><body style=\"font-family:system-ui,sans-serif\"><h2>{escape(self.subject)}</h2>"
                f"<p>{escape(self.summary)}</p><ul>{items}</ul>{foot}</body></html>")

    def payload(self, delivery: str) -> dict:
        return {"type": f"marx.{self.kind}", "delivery": delivery, "rule": {"id": self.rule_id, "name": self.rule_name},
                "sitting": {"id": self.session, "title": self.sitting}, "subject": self.subject,
                "summary": self.summary, "items": self.lines, "match": self.match, "links": self.links,
                "digest": {"id": self.digest_id, "version": self.version} if self.digest_id else None}


def slack_blocks(n: Notice) -> dict:
    lines = n.lines[-8:]
    body = "\n".join(f"*{ln.get('when') or ''}* {ln['text']}" for ln in lines)[:2900]
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"Marx · {n.rule_name}"[:150]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": (f"*{n.summary}*\n" if n.summary else "") + body}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"{n.sitting}"[:300]}]},
    ]
    buttons = []
    for label, key, action, style in (("Highlight", "highlight", "highlight", "primary"),
                                      ("Mute today", "mute", "mute_today", None), ("Clip link", "clip", "clip", None)):
        url = n.links.get(key)
        if url and url.startswith(("http://", "https://")):
            b = {"type": "button", "text": {"type": "plain_text", "text": label}, "url": url[:3000], "action_id": action}
            if style:
                b["style"] = style
            buttons.append(b)
    if buttons:
        blocks.append({"type": "actions", "elements": buttons})
    return {"text": f"Marx: {n.subject}"[:3000], "blocks": blocks}


# -- signing --------------------------------------------------------------------------------------------
def sign(secret: str, body: bytes, ts: int | None = None) -> str:
    ts = int(ts if ts is not None else time.time())
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify_signature(secret: str, body: bytes, header: str, tolerance: int = 300, now: float | None = None) -> bool:
    """What a receiver does: recompute and compare in constant time, refusing stale timestamps."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs((now or time.time()) - ts) > tolerance:
        return False
    expected = sign(secret, body, ts).split("v1=", 1)[1]
    return hmac.compare_digest(expected, parts.get("v1", ""))


# -- sending ----------------------------------------------------------------------------------------------
@dataclass
class Result:
    status: str          # sent | outbox | failed | skipped
    detail: str = ""
    attempts: int = 1
    target: str = ""     # host or 'n recipients' (never the URL)


class Channels:
    def __init__(self, outbox: Path, http: httpx.AsyncClient | None = None, resolver=None,
                 sleep=asyncio.sleep, retries: int = 4, backoff: float = 1.0, env: dict | None = None):
        self.outbox = Path(outbox)
        self.http = http
        self.resolver = resolver
        self.sleep = sleep
        self.retries = retries
        self.backoff = backoff
        self.env = env if env is not None else os.environ

    # email ------------------------------------------------------------------------------------
    @property
    def smtp_configured(self) -> bool:
        return bool(self.env.get("DESPATCH_SMTP_HOST"))

    def email_status(self) -> dict:
        if self.smtp_configured:
            return {"mode": "smtp", "host": self.env.get("DESPATCH_SMTP_HOST"),
                    "from": self.env.get("DESPATCH_SMTP_FROM") or self.env.get("DESPATCH_SMTP_USER")}
        return {"mode": "outbox", "path": str(self.outbox),
                "note": "No SMTP server is configured (DESPATCH_SMTP_HOST): emails are written as .eml files."}

    def build_email(self, n: Notice, to: list[str]) -> EmailMessage:
        msg = EmailMessage()
        sender = self.env.get("DESPATCH_SMTP_FROM") or self.env.get("DESPATCH_SMTP_USER") or "marx@localhost"
        msg["From"] = sender
        msg["To"] = ", ".join(to)
        msg["Subject"] = n.subject
        msg["Date"] = format_datetime(datetime.now(timezone.utc))
        domain = sender.split("@", 1)[1] if "@" in sender else "marx.local"
        if n.digest_id:
            safe = "".join(c if c.isalnum() else "-" for c in n.digest_id)[:120]
            root = f"<marx-{safe}@{domain}>"
            # every version of a digest is one thread: the first message is the root
            msg["Message-ID"] = root if n.version <= 1 else f"<marx-{safe}-v{n.version}@{domain}>"
            if n.version > 1:
                msg["In-Reply-To"] = root
                msg["References"] = root
            msg["X-Marx-Digest"] = n.digest_id
            msg["X-Marx-Version"] = str(n.version)
        else:
            msg["Message-ID"] = make_msgid(domain=domain)
        msg.set_content(n.text())
        msg.add_alternative(n.html(), subtype="html")
        return msg

    def outbox_name(self, n: Notice) -> str:
        key = n.digest_id or f"{n.rule_id}-{n.session}-{(n.match or {}).get('key', 'x')}"
        return "".join(c if c.isalnum() or c in "-_." else "-" for c in key)[:160] + ".eml"

    def _smtp_send(self, msg: EmailMessage) -> None:
        env = self.env
        host, port = env["DESPATCH_SMTP_HOST"], int(env.get("DESPATCH_SMTP_PORT") or 587)
        mode = (env.get("DESPATCH_SMTP_TLS") or ("ssl" if port == 465 else "starttls")).lower()
        ctx = ssl.create_default_context()
        if mode == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=30, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=30)
        with server:
            if mode == "starttls":
                server.starttls(context=ctx)
            if env.get("DESPATCH_SMTP_USER"):
                server.login(env["DESPATCH_SMTP_USER"], env.get("DESPATCH_SMTP_PASSWORD") or "")
            server.send_message(msg)

    async def email(self, ch: dict, n: Notice) -> Result:
        to = email_list(ch.get("to"))
        if not to:
            return Result("skipped", "no recipients")
        msg = self.build_email(n, to)
        target = f"{len(to)} recipient{'s' if len(to) != 1 else ''}"
        if not self.smtp_configured:
            self.outbox.mkdir(parents=True, exist_ok=True)
            path = self.outbox / self.outbox_name(n)
            path.write_bytes(bytes(msg))          # a digest rewrites its own file: edited in place
            return Result("outbox", f"written to {path.name} (no SMTP server configured)", target=target)
        try:
            await asyncio.to_thread(self._smtp_send, msg)
            return Result("sent", target=target)
        except (smtplib.SMTPException, OSError) as error:
            # never echo the server's reply verbatim: it can contain the login
            return Result("failed", f"SMTP error: {type(error).__name__}", target=target)

    # http -------------------------------------------------------------------------------------
    async def _post(self, url: str, body: bytes, headers: dict) -> Result:
        problem = await asyncio.to_thread(url_problem, url, True, self.resolver)
        if problem:
            return Result("failed", f"refused: {problem}", attempts=0, target=host_of(url))
        client = self.http or httpx.AsyncClient()
        last = ""
        try:
            for attempt in range(1, self.retries + 1):
                try:
                    res = await client.post(url, content=body, headers=headers, timeout=15,
                                            follow_redirects=False)
                    if 200 <= res.status_code < 300:
                        return Result("sent", f"HTTP {res.status_code}", attempt, host_of(url))
                    last = f"HTTP {res.status_code}"
                    if res.status_code != 429 and res.status_code < 500:
                        return Result("failed", last, attempt, host_of(url))
                    wait = self.backoff * (4 ** (attempt - 1))
                    if res.status_code == 429:
                        try:
                            wait = max(wait, min(30.0, float(res.headers.get("retry-after", 0))))
                        except ValueError:
                            pass
                except httpx.HTTPError as error:
                    last = type(error).__name__
                    wait = self.backoff * (4 ** (attempt - 1))
                if attempt < self.retries:
                    await self.sleep(wait)
            return Result("failed", f"gave up after {self.retries} attempts ({last})", self.retries, host_of(url))
        finally:
            if self.http is None:
                await client.aclose()

    async def slack(self, ch: dict, n: Notice) -> Result:
        if host_of(ch.get("url")) != "hooks.slack.com":
            return Result("failed", "refused: not a Slack incoming webhook", attempts=0, target=host_of(ch.get("url")))
        body = json.dumps(slack_blocks(n), ensure_ascii=False).encode()
        return await self._post(ch["url"], body, {"Content-Type": "application/json"})

    async def webhook(self, ch: dict, n: Notice, delivery: str) -> Result:
        body = json.dumps(n.payload(delivery), ensure_ascii=False).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "Marx-Alerts/1",
                   "X-Marx-Event": f"marx.{n.kind}", "X-Marx-Delivery": delivery}
        if ch.get("secret"):
            headers["X-Marx-Signature"] = sign(ch["secret"], body)
        return await self._post(ch.get("url") or "", body, headers)

    async def send(self, ch: dict, n: Notice, delivery: str) -> Result:
        kind = ch.get("kind")
        try:
            if kind == "email":
                return await self.email(ch, n)
            if kind == "slack":
                return await self.slack(ch, n)
            if kind == "webhook":
                return await self.webhook(ch, n, delivery)
            if kind == "browser":
                return Result("skipped", "browser notifications are shown by the dashboard")
            return Result("failed", f"unknown channel {kind}")
        except Exception as error:  # noqa: BLE001  a channel must never stop the others
            log.warning("alert channel %s failed: %s", kind, type(error).__name__)
            return Result("failed", type(error).__name__)
