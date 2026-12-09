"""BOE (S1–S11) and allowlisted HTTP client for the Spain law audit.

Covers: R1 pagination with the uniqueness assertion, R4 per-endpoint Accept headers (a 400 "No soportado ningún
mime type" is a programming error and is never retried), R5 date normalisation, R8/R10 ``as_list``, R12
politeness (sequential, ≤ 5 req/s, generic User-Agent, exponential backoff on 5xx), the host allowlist checked on
every hop of every redirect (§2.4), streamed downloads with per-endpoint byte caps and an optional wall-clock
budget, an opt-in disk cache and an HTTP log for gate G7.

The G7 log has one entry per request actually sent (every attempt of every redirect hop: successes, redirects,
retried statuses, HTTP errors, transport failures, timeouts and over-cap bodies) plus one per cache hit. A URL the
allowlist refuses is never sent, so it is never logged. ``log_context`` (e.g. ``{"run_id", "stage"}``) is merged
into every entry; with ``log_path`` each entry is appended and fsynced as it happens. Stage 1 and the live checks
of stages 5–6 share this one code path (``live_source.HttpLiveSource`` wraps this fetcher).

``FixtureTransport`` replays the recorded offline corpus through the very same code path (no network).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from . import config
from .config import HostNotAllowedError

log = logging.getLogger(__name__)

__all__ = [
    "BoeClient", "BoeError", "BoeHTTPError", "FetchResult", "FetchTimeoutError", "FixtureTransport",
    "HostNotAllowedError", "HttpCache", "HttpFetcher", "ListIntegrityError", "MimeNotSupportedError", "NotFoundError",
    "ResponseTooLargeError", "as_list", "is_correction_title", "resolve_boe_path", "sumario_items", "ymd",
]

_BOE_ID_RE = re.compile(r"^BOE-[A-Z]-\d{4}-\d+$")
_BLOCK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
_YMD_RE = re.compile(r"^\d{8}$")


# --------------------------------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------------------------------
class BoeError(RuntimeError):
    """Base error for the audit HTTP client."""


class BoeHTTPError(BoeError):
    def __init__(self, status: int, url: str, excerpt: str = ""):
        super().__init__(f"HTTP {status} for {url}" + (f": {excerpt}" if excerpt else ""))
        self.status = status
        self.url = url
        self.excerpt = excerpt


class NotFoundError(BoeHTTPError):
    """404. For the sumario (S9) this is a normal "no issue that day" result (R10)."""


class MimeNotSupportedError(BoeHTTPError):
    """R4: BOE answered 400 "No soportado ningún mime type de la cabecera Accept." — fail the run, never retry."""


class ResponseTooLargeError(BoeError):
    """The streamed body went past the endpoint's byte cap."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class FetchTimeoutError(BoeError):
    """One attempt's streamed download ran past its wall-clock budget (``max_seconds``). Retried like a transport
    error; raised once the retries are spent."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class ListIntegrityError(BoeError):
    """R1: len(unique identificador) != sum(page lengths)."""


# --------------------------------------------------------------------------------------------------------------
# Normalisation helpers (R5, R8, R10)
# --------------------------------------------------------------------------------------------------------------
def as_list(value: Any) -> list:
    """R8/R10: BOE's XML-to-JSON flips containers between a dict (one element) and a list (several)."""
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return value
    return [value]


def ymd(raw: Any) -> str | None:
    """Normalise a BOE date to ``YYYYMMDD``.

    S1/S2 serve ``YYYYMMDDTHHMMSSZ``; S4 serves ``YYYYMMDD`` (R5). Raw values from different endpoints must never be
    compared directly; compare these normalised values instead. Returns None for empty or unparseable input.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})(?:$|[T\s])", text)
    if not m:
        return None
    return "".join(m.groups())


def is_correction_title(titulo: str | None) -> bool:
    """R10: corrections carry no boolean flag; detect them by title prefix."""
    t = (titulo or "").lstrip().casefold()
    return t.startswith("corrección de errores") or t.startswith("corrección de erratas")


def resolve_boe_path(path: str, hosts: frozenset[str] | None = None) -> str:
    """R11: S10's ``url_pdf_*`` fields are relative paths; resolve against https://www.boe.es and allowlist-check."""
    if not path:
        raise ValueError("empty BOE path")
    url = urljoin(config.BOE_BASE + "/", path)
    config.check_url_allowed(url, hosts)
    return url


def _check_boe_id(identificador: str) -> str:
    if not _BOE_ID_RE.match(identificador or ""):
        raise ValueError(f"not a BOE identificador: {identificador!r}")
    return identificador


def _check_block_id(id_bloque: str) -> str:
    if not _BLOCK_ID_RE.match(id_bloque or ""):
        raise ValueError(f"not a BOE block id: {id_bloque!r}")
    return id_bloque


def normalise_url(url: str) -> str:
    """Canonical form used for cache keys and fixture matching: lower-case host, sorted query, no fragment."""
    p = urlsplit(url)
    query = urlencode(sorted(parse_qsl(p.query, keep_blank_values=True)))
    return urlunsplit((p.scheme, (p.hostname or "").lower(), p.path or "/", query, ""))


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------------------------------------------
# Disk cache
# --------------------------------------------------------------------------------------------------------------
class HttpCache:
    """Write-through disk cache of successful (200) responses, keyed by (Accept, normalised URL)."""

    def __init__(self, directory: Path | str):
        self.dir = Path(directory)

    def _key(self, url: str, accept: str) -> str:
        return hashlib.sha256(f"{accept}\n{normalise_url(url)}".encode()).hexdigest()

    def get(self, url: str, accept: str) -> FetchResult | None:
        key = self._key(url, accept)
        meta_path, body_path = self.dir / f"{key}.json", self.dir / f"{key}.body"
        if not (meta_path.is_file() and body_path.is_file()):
            return None
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
            body = body_path.read_bytes()
        except (OSError, ValueError):
            return None
        if hashlib.sha256(body).hexdigest() != meta.get("sha256"):
            log.warning("cache entry %s is corrupt; ignoring it", key)
            return None
        return FetchResult(url=meta["url"], final_url=meta.get("final_url", meta["url"]), status=200,
                           content_type=meta.get("content_type", ""), body=body, fetched_at=meta.get("fetched_at", ""),
                           from_cache=True)

    def put(self, result: FetchResult, accept: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        key = self._key(result.url, accept)
        body_path, meta_path = self.dir / f"{key}.body", self.dir / f"{key}.json"
        tmp = body_path.with_suffix(".body.tmp")
        tmp.write_bytes(result.body)
        tmp.replace(body_path)
        meta = {"url": result.url, "final_url": result.final_url, "accept": accept, "content_type": result.content_type,
                "fetched_at": result.fetched_at, "sha256": hashlib.sha256(result.body).hexdigest(),
                "bytes": len(result.body)}
        tmp = meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(meta_path)


# --------------------------------------------------------------------------------------------------------------
# Fetcher: allowlist, Accept, politeness, retries, redirects, streaming cap, cache, log
# --------------------------------------------------------------------------------------------------------------
@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str
    body: bytes
    fetched_at: str
    from_cache: bool = False
    truncated: bool = False     # ``get(..., truncate=True)`` stopped at the byte cap; never cached

    def text(self, default_encoding: str = "utf-8") -> str:
        m = re.search(r"charset=([\w\-]+)", self.content_type or "", re.I)
        enc = m.group(1) if m else default_encoding
        try:
            return self.body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            return self.body.decode(default_encoding, errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8-sig"))


_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _is_mime_400(body: bytes) -> bool:
    low = body[:4096].decode("utf-8", errors="replace").casefold()
    return "no soportado" in low and "mime" in low


def _status_outcome(status: int, body: bytes, will_retry: bool) -> str:
    if will_retry:
        return "retry"
    if status == 200:
        return "ok"
    if status in _REDIRECT_STATUSES:
        return "redirect"
    if status == 404:
        return "not_found"
    if status == 400 and _is_mime_400(body):
        return "mime_400"
    return "http_error"


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


@dataclass
class HttpFetcher:
    """Sequential, allowlisted, polite GET client. Inject ``transport`` (e.g. FixtureTransport) for offline runs,
    or a ready ``client`` (redirects are still followed here, hop by hop, never by httpx)."""

    hosts: frozenset[str] = config.MVP_ALLOWED_HOSTS
    transport: httpx.BaseTransport | None = None
    min_interval: float = 1.0 / config.MAX_REQUESTS_PER_SECOND
    max_retries: int = config.MAX_RETRIES
    backoff_base: float = config.BACKOFF_BASE_SECONDS
    timeout: float = config.REQUEST_TIMEOUT_SECONDS
    cache: HttpCache | None = None
    log_path: Path | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    http_log: list[dict] = field(default_factory=list)
    log_context: dict[str, Any] = field(default_factory=dict)    # merged into every G7 entry (run_id, stage)
    fsync_log: bool = True
    client: httpx.Client | None = None
    _client: httpx.Client | None = field(default=None, init=False, repr=False)
    _owns_client: bool = field(default=False, init=False, repr=False)
    _last_request_at: float | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if any(config.is_blocked_host(h) for h in self.hosts):
            raise HostNotAllowedError("blocked hosts may never be allowlisted (§2.4)")
        if self.log_path is not None:
            self.log_path = Path(self.log_path)
        self._owns_client = self.client is None
        self._client = self.client or httpx.Client(transport=self.transport, follow_redirects=False,
                                                   timeout=self.timeout, headers={"User-Agent": config.USER_AGENT})

    def close(self) -> None:
        """Closes the client this fetcher created; an injected ``client`` belongs to whoever passed it."""
        if self._client is not None and self._owns_client:
            self._client.close()

    def __enter__(self) -> HttpFetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- public ------------------------------------------------------------------------------------------------
    def get(self, url: str, endpoint: str, *, use_cache: bool = False, refresh: bool = False,
            max_bytes: int | None = None, max_seconds: float | None = None, truncate: bool = False) -> FetchResult:
        """GET ``url`` with the endpoint's Accept header. Raises on any non-200 outcome.

        ``max_bytes`` overrides the endpoint's byte cap; ``max_seconds`` bounds each attempt's whole streamed
        download (wall clock, on top of httpx's per-read ``timeout``). Over the cap the download aborts with
        ``ResponseTooLargeError``, unless ``truncate``: then the body is cut at the cap and the result is marked
        ``truncated`` (for pages read for one anchor, §3.6). A truncated body is never cached."""
        accept = config.accept_for(endpoint)
        cap = config.max_bytes_for(endpoint) if max_bytes is None else max_bytes
        config.check_url_allowed(url, self.hosts)
        if use_cache and self.cache is not None and not refresh:
            hit = self.cache.get(url, accept)
            if hit is not None:
                self._log(endpoint=endpoint, url=url, requested=url, status=200, size=len(hit.body), cached=True,
                          outcome="cached")
                return hit
        result = self._get_following_redirects(url, endpoint, accept, cap, max_seconds, truncate)
        if use_cache and self.cache is not None and not result.truncated:
            self.cache.put(result, accept)
        return result

    # -- internals ---------------------------------------------------------------------------------------------
    def _throttle(self) -> None:
        if self._last_request_at is not None and self.min_interval > 0:
            wait = self._last_request_at + self.min_interval - self.clock()
            if wait > 0:
                self.sleep(wait)
        self._last_request_at = self.clock()

    def _get_following_redirects(self, url: str, endpoint: str, accept: str, cap: int,
                                 max_seconds: float | None = None, truncate: bool = False) -> FetchResult:
        current = url
        for hop in range(config.MAX_REDIRECTS + 1):
            config.check_url_allowed(current, self.hosts)       # every hop, including redirect targets
            status, headers, body, truncated = self._get_with_retries(current, endpoint, accept, cap, max_seconds,
                                                                      truncate, requested=url, hop=hop)
            if status in _REDIRECT_STATUSES:
                location = headers.get("location")
                if not location:
                    raise BoeHTTPError(status, current, "redirect without Location")
                current = urljoin(current, location)
                continue
            content_type = headers.get("content-type", "")
            if status == 200:
                return FetchResult(url=url, final_url=current, status=200, content_type=content_type, body=body,
                                   fetched_at=_now_iso(), truncated=truncated)
            excerpt = body[:300].decode("utf-8", errors="replace").strip()
            if status == 400 and _is_mime_400(body):
                raise MimeNotSupportedError(status, current, f"Accept={accept!r} rejected (R4): {excerpt}")
            if status == 404:
                raise NotFoundError(status, current, excerpt)
            raise BoeHTTPError(status, current, excerpt)
        raise BoeHTTPError(310, url, f"more than {config.MAX_REDIRECTS} redirects")

    def _get_with_retries(self, url: str, endpoint: str, accept: str, cap: int, max_seconds: float | None = None,
                          truncate: bool = False, *, requested: str | None = None,
                          hop: int = 0) -> tuple[int, httpx.Headers, bytes, bool]:
        attempt = 0
        while True:
            self._throttle()
            where = {"endpoint": endpoint, "url": url, "requested": requested or url, "hop": hop, "attempt": attempt}
            try:
                status, headers, body, truncated = self._stream_once(url, accept, cap, max_seconds, truncate)
            except (httpx.TransportError, FetchTimeoutError) as exc:
                timed_out = isinstance(exc, (FetchTimeoutError, httpx.TimeoutException))
                self._log(**where, status=getattr(exc, "status", None), size=None,
                          outcome="timeout" if timed_out else "transport_error", error=_error_text(exc))
                if attempt >= self.max_retries:
                    if isinstance(exc, FetchTimeoutError):
                        raise
                    raise BoeError(f"transport error for {url}: {exc}") from exc
                log.warning("%s for %s (%s); retry %d", "timeout" if timed_out else "transport error", url, exc,
                            attempt + 1)
            except ResponseTooLargeError as exc:
                self._log(**where, status=exc.status, size=None, outcome="too_large", error=_error_text(exc))
                raise
            except Exception as exc:     # e.g. FixtureMissingError: the request was attempted, so it is logged
                self._log(**where, status=None, size=None, outcome="error", error=_error_text(exc))
                raise
            else:
                will_retry = status in _RETRY_STATUSES and attempt < self.max_retries
                self._log(**where, status=status, size=len(body), outcome=_status_outcome(status, body, will_retry),
                          location=headers.get("location") if status in _REDIRECT_STATUSES else None,
                          truncated=truncated)
                if not will_retry:
                    return status, headers, body, truncated
                log.warning("HTTP %d for %s; retry %d", status, url, attempt + 1)
            self.sleep(self.backoff_base * (2 ** attempt))
            attempt += 1

    def _stream_once(self, url: str, accept: str, cap: int, max_seconds: float | None = None,
                     truncate: bool = False) -> tuple[int, httpx.Headers, bytes, bool]:
        assert self._client is not None
        started = self.clock()
        headers = {"Accept": accept, "User-Agent": config.USER_AGENT}
        with self._client.stream("GET", url, headers=headers, follow_redirects=False,
                                 timeout=self.timeout) as response:
            status = response.status_code
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > cap and not truncate:
                raise ResponseTooLargeError(f"{url}: Content-Length {declared} exceeds cap {cap}", status)
            chunks: list[bytes] = []
            size = 0
            truncated = False
            for chunk in response.iter_bytes():
                if size + len(chunk) > cap:
                    if not truncate:
                        raise ResponseTooLargeError(f"{url}: body exceeds cap of {cap} bytes", status)
                    chunks.append(chunk[: cap - size])
                    truncated = True
                    break
                size += len(chunk)
                chunks.append(chunk)
                if max_seconds is not None and self.clock() - started > max_seconds:
                    raise FetchTimeoutError(f"{url}: download exceeded {max_seconds:g} s", status)
            return status, response.headers, b"".join(chunks), truncated

    def _log(self, *, endpoint: str, url: str, status: int | None, size: int | None, outcome: str,
             cached: bool = False, requested: str | None = None, hop: int = 0, attempt: int = 0,
             error: str | None = None, location: str | None = None, truncated: bool = False) -> None:
        entry: dict[str, Any] = {**self.log_context, "at": _now_iso(), "method": "GET", "endpoint": endpoint,
                                 "url": url, "host": (urlsplit(url).hostname or "").lower(), "status": status,
                                 "bytes": size, "cached": cached, "outcome": outcome, "hop": hop, "attempt": attempt}
        if requested and requested != url:
            entry["requested_url"] = requested
        if location:
            entry["location"] = location
        if error:
            entry["error"] = error
        if truncated:
            entry["truncated"] = True
        self.http_log.append(entry)
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                if self.fsync_log:
                    fh.flush()
                    os.fsync(fh.fileno())


# --------------------------------------------------------------------------------------------------------------
# Offline replay of the recorded corpus
# --------------------------------------------------------------------------------------------------------------
class FixtureMissingError(LookupError):
    """FixtureTransport was asked for a URL the manifest does not hold."""


class FixtureTransport(httpx.BaseTransport):
    """Serve ``manifest.json`` entries offline. Emulates R4: an entry with ``accepts`` answers anything else with
    the recorded 400 mime-type error. Unknown URLs raise FixtureMissingError (never a silent empty result)."""

    def __init__(self, directory: Path | str):
        self.dir = Path(directory)
        manifest = json.loads((self.dir / "manifest.json").read_text("utf-8"))
        self.mime_400_file = manifest.get("mime_400_file")
        self.entries: dict[str, dict] = {}
        for entry in manifest["entries"]:
            self.entries[normalise_url(entry["url"])] = entry
        self.requests: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        entry = self.entries.get(normalise_url(url))
        if entry is None:
            raise FixtureMissingError(f"no fixture for {url}")
        accept = request.headers.get("accept", "")
        accepts = entry.get("accepts")
        if accepts and accept not in accepts:
            body = (self.dir / self.mime_400_file).read_bytes() if self.mime_400_file else b"No soportado mime"
            return httpx.Response(400, headers={"content-type": "application/json"}, content=body)
        headers = dict(entry.get("headers", {}))
        if "content_type" in entry:
            headers["content-type"] = entry["content_type"]
        body = (self.dir / entry["file"]).read_bytes() if entry.get("file") else b""
        return httpx.Response(int(entry.get("status", 200)), headers=headers, content=body)


# --------------------------------------------------------------------------------------------------------------
# Sumario (S9) normalisation
# --------------------------------------------------------------------------------------------------------------
def sumario_items(payload: Any) -> list[dict]:
    """Flatten a sumario JSON payload into items, applying ``as_list`` to every flipping container (R10).

    Each item: identificador, titulo, seccion, departamento, epigrafe, url_xml, url_html, is_correction.
    """
    if payload is None:
        return []
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    out: list[dict] = []
    for d in as_list(data):
        sumario = d.get("sumario", d) if isinstance(d, dict) else {}
        for diario in as_list(sumario.get("diario")):
            for seccion in as_list(diario.get("seccion")):
                for dep in as_list(seccion.get("departamento")):
                    groups = [(None, dep)] + [(ep.get("nombre"), ep) for ep in as_list(dep.get("epigrafe"))]
                    for epigrafe, holder in groups:
                        for item in as_list(holder.get("item")):
                            titulo = item.get("titulo")
                            url_pdf = item.get("url_pdf")
                            out.append({
                                "identificador": item.get("identificador"),
                                "titulo": titulo,
                                "seccion": seccion.get("nombre") or seccion.get("codigo"),
                                "departamento": dep.get("nombre"),
                                "epigrafe": epigrafe,
                                "url_xml": item.get("url_xml"),
                                "url_html": item.get("url_html"),
                                "url_pdf": url_pdf.get("texto") if isinstance(url_pdf, dict) else url_pdf,
                                "is_correction": is_correction_title(titulo),
                            })
    return out


# --------------------------------------------------------------------------------------------------------------
# BOE endpoints
# --------------------------------------------------------------------------------------------------------------
class BoeClient:
    """Typed access to S1–S11. Every method sets the Accept header from ``config.ACCEPT_BY_ENDPOINT``."""

    def __init__(self, fetcher: HttpFetcher | None = None, *, use_cache: bool = False):
        self.fetcher = fetcher or HttpFetcher()
        self.use_cache = use_cache      # disk cache for BOE payloads (resumable sweeps); sync always bypasses it

    @classmethod
    def from_fixtures(cls, directory: Path | str | None = None) -> BoeClient:
        transport = FixtureTransport(directory or config.FIXTURE_CORPUS_DIR)
        return cls(HttpFetcher(transport=transport, min_interval=0.0, sleep=lambda _s: None))

    def close(self) -> None:
        self.fetcher.close()

    # -- URLs ----------------------------------------------------------------------------------------------------
    @staticmethod
    def list_url(offset: int, limit: int, from_: str | None = None, to: str | None = None) -> str:
        params: list[tuple[str, str]] = []
        for name, value in (("from", from_), ("to", to)):
            if value is not None:
                if not _YMD_RE.match(value):
                    raise ValueError(f"{name} must be aaaammdd, got {value!r}")
                params.append((name, value))
        params += [("offset", str(int(offset))), ("limit", str(int(limit)))]
        return f"{config.BOE_CONSOLIDADA}?{urlencode(params)}"

    @staticmethod
    def norma_url(identificador: str, suffix: str = "") -> str:
        return f"{config.BOE_CONSOLIDADA}/id/{_check_boe_id(identificador)}{suffix}"

    @classmethod
    def bloque_url(cls, identificador: str, id_bloque: str) -> str:
        return cls.norma_url(identificador, f"/texto/bloque/{_check_block_id(id_bloque)}")

    @staticmethod
    def diario_xml_url(identificador: str) -> str:
        return f"{config.BOE_BASE}/diario_boe/xml.php?id={_check_boe_id(identificador)}"

    @staticmethod
    def act_url(identificador: str, p: str, id_bloque: str) -> str:
        """S11 deep link (never fetched in bulk, §7.5). ``id_bloque`` is copied from /texto/indice, never built."""
        if not _YMD_RE.match(p or ""):
            raise ValueError(f"p must be aaaammdd, got {p!r}")
        return (f"{config.BOE_BASE}/buscar/act.php?id={_check_boe_id(identificador)}&p={p}&tn=1"
                f"#{_check_block_id(id_bloque)}")

    # -- helpers -------------------------------------------------------------------------------------------------
    def _get(self, url: str, endpoint: str, **kw: Any) -> FetchResult:
        kw.setdefault("use_cache", self.use_cache)
        return self.fetcher.get(url, endpoint, **kw)

    def _json(self, url: str, endpoint: str, **kw: Any) -> Any:
        payload = self._get(url, endpoint, **kw).json()
        status = payload.get("status") if isinstance(payload, dict) else None
        if isinstance(status, dict) and str(status.get("code", "200")) != "200":
            raise BoeError(f"{url}: envelope status {status}")
        return payload

    @staticmethod
    def _data(payload: Any) -> list:
        return as_list(payload.get("data")) if isinstance(payload, dict) else as_list(payload)

    # -- S1 ------------------------------------------------------------------------------------------------------
    def list_page(self, offset: int, limit: int = config.LIST_PAGE_SIZE, *, from_: str | None = None,
                  to: str | None = None) -> list[dict]:
        return self._data(self._json(self.list_url(offset, limit, from_, to), "list"))

    def iter_list_pages(self, page_size: int = config.LIST_PAGE_SIZE, *, from_: str | None = None,
                        to: str | None = None) -> Iterator[tuple[int, list[dict]]]:
        """R1: offset=0, n, 2n, … until ``data == []`` (there is no total-count field)."""
        if page_size <= 0:
            raise ValueError("page_size must be positive (limit=-1 is silently capped at 10,000, R1)")
        offset = 0
        while True:
            rows = self.list_page(offset, page_size, from_=from_, to=to)
            if not rows:
                return
            yield offset, rows
            offset += page_size

    def list_all(self, page_size: int = config.LIST_PAGE_SIZE, *, from_: str | None = None,
                 to: str | None = None) -> tuple[list[dict], list[int]]:
        """All rows plus the page lengths. Raises ListIntegrityError on duplicate identificadores (R1)."""
        rows: list[dict] = []
        lengths: list[int] = []
        for _offset, page in self.iter_list_pages(page_size, from_=from_, to=to):
            rows.extend(page)
            lengths.append(len(page))
        unique = {r.get("identificador") for r in rows}
        if None in unique or len(unique) != sum(lengths):
            raise ListIntegrityError(
                f"list pagination: {len(unique)} unique identificadores vs {sum(lengths)} rows in pages {lengths}")
        return rows, lengths

    # -- S2–S6 ---------------------------------------------------------------------------------------------------
    def metadatos(self, identificador: str) -> dict:
        data = self._data(self._json(self.norma_url(identificador, "/metadatos"), "metadatos"))
        return data[0] if data else {}

    def analisis(self, identificador: str) -> dict:
        data = self._data(self._json(self.norma_url(identificador, "/analisis"), "analisis"))
        return data[0] if data else {}

    def texto_indice(self, identificador: str) -> list[dict]:
        """S4: ``data[0].bloque[]`` (each container through as_list)."""
        blocks: list[dict] = []
        for d in self._data(self._json(self.norma_url(identificador, "/texto/indice"), "indice")):
            if isinstance(d, dict) and "bloque" in d:
                blocks.extend(b for b in as_list(d["bloque"]) if isinstance(b, dict))
            elif isinstance(d, dict) and "id" in d:
                blocks.append(d)
        return blocks

    def texto_xml(self, identificador: str, **kw: Any) -> bytes:
        return self._get(self.norma_url(identificador, "/texto"), "texto", **kw).body

    def bloque_xml(self, identificador: str, id_bloque: str, **kw: Any) -> bytes:
        return self._get(self.bloque_url(identificador, id_bloque), "bloque", **kw).body

    def norma_xml(self, identificador: str) -> bytes:
        return self._get(self.norma_url(identificador), "norma").body

    # -- S8–S10 --------------------------------------------------------------------------------------------------
    def relaciones(self, direction: str) -> list[dict]:
        if direction not in ("anteriores", "posteriores"):
            raise ValueError("direction must be 'anteriores' or 'posteriores'")
        url = f"{config.BOE_API}/datos-auxiliares/relaciones-{direction}"
        return [e for e in self._data(self._json(url, "relaciones")) if isinstance(e, dict)]

    def sumario(self, fecha: str) -> dict | None:
        """S9. A 404 (Sundays, non-publication days) is a normal "no issue" result: returns None (R10)."""
        if not _YMD_RE.match(fecha or ""):
            raise ValueError(f"fecha must be aaaammdd, got {fecha!r}")
        try:
            return self._json(f"{config.BOE_API}/boe/sumario/{fecha}", "sumario")
        except NotFoundError:
            return None

    def diario_xml(self, identificador: str) -> bytes:
        return self._get(self.diario_xml_url(identificador), "diario_xml").body
