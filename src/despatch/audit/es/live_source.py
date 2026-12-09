"""Live BOE and AEAT access for stages 5 and 6, and the per-run request log of gate G7.

``HttpLiveSource`` is the real ``LiveSource``. It is a thin adapter over ``boe_client.HttpFetcher``, so Stage 1
(and its refresh generations) and the live checks of stages 5–6 share one HTTP code path: the allowlist checked on
every redirect hop before the hop is sent (including through an injected ``httpx.Client``, which never follows
redirects itself), the R4 Accept table, ≤ 5 req/s, retries with backoff on 429/5xx and transport errors, streamed
bodies with per-endpoint byte caps, a wall-clock budget for ``act.php`` and AEAT pages, and one G7 log entry per
request actually sent (successes, redirects, retried statuses, HTTP errors, transport failures, timeouts).

What a caller gets back (the ``LiveSource`` contract ``verify`` and ``novelty`` rely on):

* 200 → ``LiveDoc(status=200)``. ``act.php`` and AEAT pages are cut at their 8 MB cap instead of failing:
  ``truncated=True`` (a capped page cannot prove an anchor is absent).
* 404 → ``LiveDoc(status=404, body=b"")``: a normal answer (no issue that day, no analysis yet, record gone).
* other 4xx → ``LiveDoc`` with that status and the excerpt as body; the caller decides.
* R4 "No soportado ningún mime type" → ``ProgrammingError`` (never retried, never an outcome).
* A host off the allowlist (asked for, or as a redirect target) → ``config.HostNotAllowedError``; nothing sent.
* 429/5xx after the retries, transport errors, timeouts, too many redirects, a JSON/XML body over its cap →
  ``LiveSourceError`` (``retryable`` says whether a rerun can help). Never an outcome: the item stays incomplete.

The request log: ``run_log_path(db_path, run_id)`` is the run's own JSONL file next to its database (never under
``site/``, never shared between runs, never written by fixture runs, which make no HTTP requests).
``check_request_log`` is the enforceable G7 assertion over it.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol
from urllib.parse import urldefrag

import httpx

from . import config, packages
from .boe_client import (BoeError, BoeHTTPError, FetchTimeoutError, HttpFetcher, MimeNotSupportedError,
                         NotFoundError, ResponseTooLargeError)

__all__ = [
    "ACT_MAX_BYTES", "ACT_TIMEOUT_S", "ALLOWED_HOSTS", "ENDPOINTS", "G7Violation", "HttpLiveSource", "LiveDoc",
    "LiveSource", "LiveSourceError", "ProgrammingError", "check_request_log", "run_log_path", "utc_iso",
]

ACT_MAX_BYTES = config.max_bytes_for("act_html")      # 8 MB (§3.6)
ACT_TIMEOUT_S = 20.0
ALLOWED_HOSTS = config.allowed_hosts("mvp")
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

# URL template and the config.ACCEPT_BY_ENDPOINT key (R4: Accept per endpoint, from config's single table).
ENDPOINTS = {
    "block": (packages.API_BLOCK_URL, "bloque"),
    "indice": (config.BOE_CONSOLIDADA + "/id/{identificador}/texto/indice", "indice"),
    "analisis": (packages.API_ANALISIS_URL, "analisis"),
    "metadatos": (packages.API_METADATOS_URL, "metadatos"),
    "sumario": (config.BOE_API + "/boe/sumario/{day}", "sumario"),
    "act": (config.BOE_BASE + "/buscar/act.php?id={identificador}&p={p}&tn=1", "act_html"),
    "external": (None, "aeat_html"),
}


def utc_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class LiveDoc:
    url: str                       # the URL asked for (registry checks compare it to the stored record URL)
    status: int
    body: bytes
    fetched_at: str
    truncated: bool = False
    final_url: str | None = None   # where the redirects ended, when there were any

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class LiveSourceError(RuntimeError):
    """Network, timeout or 429/5xx after retries: an infrastructure failure, never an outcome. ``retryable`` is
    False only when a rerun cannot help without a code or configuration change (a body over its byte cap)."""

    def __init__(self, message: str, *, url: str | None = None, status: int | None = None, retryable: bool = True):
        super().__init__(message)
        self.url = url
        self.status = status
        self.retryable = retryable


class ProgrammingError(RuntimeError):
    """A request the API can never satisfy (R4: JSON asked of an XML-only endpoint, a host off the allowlist)."""


class LiveSource(Protocol):
    def block_xml(self, identificador: str, id_bloque: str) -> LiveDoc: ...
    def indice(self, identificador: str) -> LiveDoc: ...
    def analisis(self, identificador: str) -> LiveDoc: ...
    def metadatos(self, identificador: str) -> LiveDoc: ...      # S2, registry evidence only
    def act_page(self, identificador: str, p: str) -> LiveDoc: ...
    def external_page(self, url: str) -> LiveDoc: ...
    def sumario(self, yyyymmdd: str) -> LiveDoc: ...


class HttpLiveSource:
    """The real Stage 5/6 client over the shared ``HttpFetcher`` (see the module docstring for the contract).

    Pass ``fetcher`` to share one (tests inject an ``httpx.MockTransport`` through it), or let it build one from
    ``client``/``transport``, ``allowed_hosts``, ``log_path`` and ``log_context`` (``{"run_id", "stage"}``). Never
    cached: Stage 5 checks what the source says now. ``http_log`` is the in-memory copy of the G7 entries."""

    def __init__(self, fetcher: HttpFetcher | None = None, *, client: httpx.Client | None = None,
                 transport: httpx.BaseTransport | None = None, allowed_hosts: Iterable[str] = ALLOWED_HOSTS,
                 log_path: str | Path | None = None, log_context: dict[str, Any] | None = None,
                 act_max_bytes: int = ACT_MAX_BYTES, act_timeout_s: float = ACT_TIMEOUT_S, **fetcher_kw: Any):
        if fetcher is None:
            hosts = frozenset(h.lower() for h in allowed_hosts)
            if any(config.is_blocked_host(h) for h in hosts):
                raise ProgrammingError("blocked hosts may never be allowlisted (§2.4)")
            fetcher = HttpFetcher(hosts=hosts, client=client, transport=transport,
                                  log_path=Path(log_path) if log_path is not None else None,
                                  log_context=dict(log_context or {}), **fetcher_kw)
        elif client is not None or transport is not None or log_path is not None or fetcher_kw:
            raise TypeError("pass either a ready fetcher or the options to build one, not both")
        elif log_context:
            fetcher.log_context.update(log_context)
        self.fetcher = fetcher
        self.act_max_bytes = act_max_bytes
        self.act_timeout_s = act_timeout_s

    # -- plumbing --------------------------------------------------------------------------------------------
    @property
    def log_context(self) -> dict[str, Any]:
        return self.fetcher.log_context

    @property
    def http_log(self) -> list[dict]:
        return self.fetcher.http_log

    def close(self) -> None:
        self.fetcher.close()

    def __enter__(self) -> HttpLiveSource:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, url: str, endpoint: str, *, page: bool = False) -> LiveDoc:
        """One logical GET. ``page``: an HTML page read for one anchor (8 MB cap, truncated not failed, 20 s)."""
        kw: dict[str, Any] = {"use_cache": False}
        if page:
            kw.update(max_bytes=self.act_max_bytes, max_seconds=self.act_timeout_s, truncate=True)
        try:
            res = self.fetcher.get(url, endpoint, **kw)
        except MimeNotSupportedError as exc:
            raise ProgrammingError(f"{url}: Accept {config.accept_for(endpoint)!r} not supported (R4)") from exc
        except NotFoundError as exc:
            return LiveDoc(url, 404, b"", utc_iso(), final_url=_moved(url, exc.url))
        except BoeHTTPError as exc:
            if exc.status in _RETRYABLE_STATUSES or exc.status >= 500 or 300 <= exc.status < 400:
                what = "redirect loop or bad redirect" if 300 <= exc.status < 400 else f"HTTP {exc.status}"
                raise LiveSourceError(f"{url}: {what} after retries (retryable): {exc}", url=url,
                                      status=exc.status) from exc
            return LiveDoc(url, exc.status, exc.excerpt.encode("utf-8"), utc_iso(), final_url=_moved(url, exc.url))
        except FetchTimeoutError as exc:
            raise LiveSourceError(f"{url}: timed out (retryable): {exc}", url=url, status=exc.status) from exc
        except ResponseTooLargeError as exc:
            raise LiveSourceError(f"{url}: {exc} (not retryable without raising the cap)", url=url,
                                  status=exc.status, retryable=False) from exc
        except BoeError as exc:        # transport errors after the retries
            raise LiveSourceError(f"{url}: {exc} (retryable)", url=url) from exc
        except httpx.HTTPError as exc:
            raise LiveSourceError(f"{url}: {type(exc).__name__}: {exc} (retryable)", url=url) from exc
        return LiveDoc(url, res.status, res.body, res.fetched_at or utc_iso(), res.truncated,
                       _moved(url, res.final_url))

    # -- LiveSource --------------------------------------------------------------------------------------------
    def block_xml(self, identificador: str, id_bloque: str) -> LiveDoc:
        tpl, endpoint = ENDPOINTS["block"]
        return self._get(tpl.format(identificador=identificador, id_bloque=id_bloque), endpoint)

    def indice(self, identificador: str) -> LiveDoc:
        tpl, endpoint = ENDPOINTS["indice"]
        return self._get(tpl.format(identificador=identificador), endpoint)

    def analisis(self, identificador: str) -> LiveDoc:
        tpl, endpoint = ENDPOINTS["analisis"]
        return self._get(tpl.format(identificador=identificador), endpoint)

    def metadatos(self, identificador: str) -> LiveDoc:
        """S2 ``/metadatos``: the registry record GRAPH-DEROG / GRAPH-STATE / GRAPH-RDL findings rest on."""
        tpl, endpoint = ENDPOINTS["metadatos"]
        return self._get(tpl.format(identificador=identificador), endpoint)

    def sumario(self, yyyymmdd: str) -> LiveDoc:
        tpl, endpoint = ENDPOINTS["sumario"]
        return self._get(tpl.format(day=yyyymmdd), endpoint)

    def act_page(self, identificador: str, p: str) -> LiveDoc:
        tpl, endpoint = ENDPOINTS["act"]
        return self._get(tpl.format(identificador=identificador, p=p), endpoint, page=True)

    def external_page(self, url: str) -> LiveDoc:
        return self._get(urldefrag(url)[0], ENDPOINTS["external"][1], page=True)


def _moved(asked: str, final: str | None) -> str | None:
    return final if final and final != asked else None


# ---------------------------------------------------------------- G7: the run's request log


class G7Violation(RuntimeError):
    """The run's request log shows contact with a host outside the allowlist, or cannot be trusted."""


def run_log_path(db_path: str | Path, run_id: str) -> Path:
    """``<database dir>/http_log/<run_id>.jsonl``: one file per run, beside the run's own database."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", run_id)
    if not safe.strip("._"):
        raise ValueError(f"unusable run ID for a log file name: {run_id!r}")
    return Path(db_path).parent / "http_log" / f"{safe}.jsonl"


def check_request_log(path: str | Path, *, run_id: str, hosts: Iterable[str] = ALLOWED_HOSTS) -> dict:
    """G7 over one run's log: every request sent was https to an allowlisted host, never a blocked one, and every
    entry belongs to ``run_id``. A missing file means no request was sent (``requests == 0``). Raises
    ``G7Violation`` listing the offending lines; an unparseable line is itself a violation (the log could hide
    a request). Returns counts by stage, host and outcome."""
    allowed = frozenset(h.lower() for h in hosts)
    path = Path(path)
    summary: dict[str, Any] = {"log": str(path), "requests": 0, "by_stage": {}, "by_host": {}, "by_outcome": {}}
    if not path.exists():
        return summary
    stages: Counter[str] = Counter()
    by_host: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    problems: list[str] = []
    with path.open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                url = str(entry["url"])
            except (ValueError, KeyError, TypeError):
                problems.append(f"line {n}: not a log entry")
                continue
            try:
                host = config.check_url_allowed(url, allowed)
            except (ValueError, config.HostNotAllowedError) as exc:
                problems.append(f"line {n}: {exc}")
                continue
            logged = str(entry.get("host") or "").lower().rstrip(".")
            if logged != host:
                problems.append(f"line {n}: logged host {logged!r} differs from URL host {host!r}")
            if entry.get("run_id") != run_id:
                problems.append(f"line {n}: run_id {entry.get('run_id')!r} is not {run_id!r}")
            if not entry.get("cached"):
                summary["requests"] += 1
            stages[str(entry.get("stage") or "?")] += 1
            by_host[host] += 1
            outcomes[str(entry.get("outcome") or "?")] += 1
    summary.update(by_stage=dict(sorted(stages.items())), by_host=dict(sorted(by_host.items())),
                   by_outcome=dict(sorted(outcomes.items())))
    if problems:
        raise G7Violation(f"G7: {path}: " + "; ".join(problems[:10]) +
                          (f" (+{len(problems) - 10} more)" if len(problems) > 10 else ""))
    return summary
