"""`bounded_get`: the only way statute connectors touch the network.

Every request carries our own honest User-Agent and the right `Accept`, whatever client it is handed (the server
client defaults to `Arco/0.1`), never auto-follows redirects (each hop must stay on the connector's own hosts), and
streams the body against a byte cap. A per-host circuit breaker counts only host-health failures.

Inside `local_budget()` (the second reader's optional neighbouring-context lookups), a request whose timeout was cut
short by the caller's own sub-budget deadline, and which then times out, reports `budget` and leaves the breaker
alone: our deadline expiring says nothing about the host. A timeout at the connector's full request timeout, a
network error, a 5xx or a 429 still count there as everywhere else.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from despatch.factcheck.packs import is_trusted_url

logger = logging.getLogger("despatch.factcheck.statute")

USER_AGENT = "DespatchFactCheck/0.1"
MAX_REDIRECTS = 3
BREAKER_THRESHOLD = 3
BREAKER_OPEN_S = 120.0

# Per-endpoint body caps (plan 1.5). A fixture test asserts every pinned probe fits its cap.
CAPS = {
    "clml": 512 * 1024,
    "clml_feed": 512 * 1024,
    "boe_metadatos": 64 * 1024,
    "boe_analisis": 256 * 1024,
    "boe_indice": 1024 * 1024,
    "boe_bloque": 512 * 1024,
    "boe_search": 256 * 1024,
    "bills_json": 2 * 1024 * 1024,
    "akn": 4 * 1024 * 1024,
    "bills_paper": 1536 * 1024,   # a Lords amendment paper PDF (the largest probed marshalled list is 1.28 MB)
}

LEGISLATION_HOST = "www.legislation.gov.uk"
BOE_HOST = "www.boe.es"
BILLS_HOST = "bills-api.parliament.uk"
LEX_HOST = "lex.lab.i.ai.gov.uk"


class CircuitBreaker:
    """Opens after `threshold` consecutive host-health failures; one half-open probe after `open_s`.

    Only host-health outcomes (timeouts, network/protocol errors, 5xx, 429) count as failures. Any other exit of the
    half-open probe (budget, cancellation, a local error) releases it without a verdict, so the breaker can never be
    left wedged with a probe "in flight" that nobody owns.
    """

    def __init__(self, threshold: int = BREAKER_THRESHOLD, open_s: float = BREAKER_OPEN_S,
                 clock: Callable[[], float] = time.monotonic):
        self.threshold = threshold
        self.open_s = open_s
        self._clock = clock
        self.failures = 0
        self.opened_at: float | None = None
        self._probing = False

    @property
    def is_open(self) -> bool:
        return self.opened_at is not None

    def acquire(self) -> str | None:
        """"closed" (normal pass), "probe" (this caller owns the single half-open probe) or None (refused)."""
        if self.opened_at is None:
            return "closed"
        if self._clock() - self.opened_at >= self.open_s and not self._probing:
            self._probing = True  # half-open: exactly one request goes through
            return "probe"
        return None

    def allow(self) -> bool:
        return self.acquire() is not None

    def release(self) -> None:
        """The probe ended without a host-health verdict: free it, counts unchanged (breaker stays open)."""
        self._probing = False

    def success(self) -> None:
        self.failures = 0
        self.opened_at = None
        self._probing = False

    def failure(self) -> None:
        self.failures += 1
        self._probing = False
        if self.failures >= self.threshold:
            self.opened_at = self._clock()

    def neutral(self) -> None:
        """A content outcome (404, 400, too_large, parse failure): host is healthy, half-open probe resolved."""
        self.success()


BREAKERS: dict[str, CircuitBreaker] = {}

# Set (per task context) while an optional lookup runs under a local sub-budget shorter than the connector timeout.
_LOCAL_BUDGET: contextvars.ContextVar[bool] = contextvars.ContextVar("statute_local_budget", default=False)


@contextlib.contextmanager
def local_budget() -> Iterator[None]:
    """Requests started in this context (and tasks created from it) treat a deadline-clamped timeout as `budget`."""
    token = _LOCAL_BUDGET.set(True)
    try:
        yield
    finally:
        _LOCAL_BUDGET.reset(token)


def breaker_for(host: str) -> CircuitBreaker:
    found = BREAKERS.get(host)
    if found is None:
        found = BREAKERS[host] = CircuitBreaker()
    return found


@dataclass
class FetchResult:
    status: int
    body: bytes = b""
    content_type: str = ""
    url: str = ""
    reason: str | None = None  # None on any HTTP response; else transport/timeout/too_large/redirect_untrusted/...

    @property
    def ok(self) -> bool:
        return self.reason is None and self.status == 200


def _host_allowed(url: str, hosts: Iterable[str]) -> bool:
    hosts = tuple(hosts)
    if not is_trusted_url(url, hosts):
        return False
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    return host in hosts  # exact connector host, never a sibling subdomain


async def bounded_get(client: httpx.AsyncClient, url: str, *, accept: str, max_bytes: int, hosts: Iterable[str],
                      timeout: float = 4.0, params: dict | None = None, deadline: float | None = None) -> FetchResult:
    """GET with our UA and `Accept` on every request, manual redirects (≤ 3, each hop on `hosts`), a byte cap and
    per-host breaker. Never raises for network or content problems: the outcome is in `FetchResult.reason`."""
    hosts = tuple(hosts)
    loop = asyncio.get_running_loop()
    if not _host_allowed(url, hosts):
        return FetchResult(0, url=url, reason="untrusted_url")
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        host = (urlparse(current).hostname or "").lower()
        breaker = breaker_for(host)
        # The budget is checked before the breaker, so a spent budget never takes (and strands) the half-open probe.
        remaining = timeout if deadline is None else min(timeout, deadline - loop.time())
        if remaining <= 0.05:
            return FetchResult(0, url=current, reason="budget")
        ticket = breaker.acquire()
        if ticket is None:
            return FetchResult(0, url=current, reason="breaker_open")
        # Our own (shorter) sub-budget, not the host, bounds this request: its timeout is not a host-health verdict.
        clamped = _LOCAL_BUDGET.get() and remaining < timeout
        try:
            outcome = await _one_hop(client, breaker, current, accept, max_bytes, hosts, remaining, params,
                                     clamped=clamped)
        finally:
            if ticket == "probe":
                breaker.release()  # no-op once success/failure resolved it; frees it on cancellation or local error
        if isinstance(outcome, FetchResult):
            return outcome
        current, params = outcome, None
    return FetchResult(0, url=current, reason="too_many_redirects")


_HOST_HEALTH_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError)


async def _one_hop(client: httpx.AsyncClient, breaker: CircuitBreaker, current: str, accept: str, max_bytes: int,
                   hosts: tuple[str, ...], remaining: float, params: dict | None, *,
                   clamped: bool = False) -> FetchResult | str:
    """One request: a final `FetchResult`, or the next (validated) URL of a redirect."""
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    try:
        async with client.stream("GET", current, params=params, headers=headers, follow_redirects=False,
                                 timeout=remaining) as response:
            status = response.status_code
            if status in (301, 302, 303, 307, 308):
                breaker.neutral()
                location = response.headers.get("location", "")
                following = str(response.url.join(location)) if location else ""
                if not following or not _host_allowed(following, hosts):
                    logger.info("Statute redirect refused (redirect_untrusted): %s -> %s", current, following[:200])
                    return FetchResult(status, url=current, reason="redirect_untrusted")
                return following
            content_type = response.headers.get("content-type", "").lower()
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    breaker.neutral()
                    logger.info("Statute body over cap (too_large, %d bytes): %s", max_bytes, current)
                    return FetchResult(status, url=current, content_type=content_type, reason="too_large")
                chunks.append(chunk)
            if status >= 500 or status == 429:
                breaker.failure()
            else:
                breaker.neutral()
            return FetchResult(status, b"".join(chunks), content_type, str(response.url))
    except httpx.TimeoutException:
        if clamped:
            logger.info("Statute fetch hit the local sub-budget (budget, breaker untouched): %s", current)
            return FetchResult(0, url=current, reason="budget")
        breaker.failure()
        return FetchResult(0, url=current, reason="timeout")
    except (*_HOST_HEALTH_ERRORS, OSError) as error:
        breaker.failure()
        logger.info("Statute fetch transport error (%s): %s", type(error).__name__, current)
        return FetchResult(0, url=current, reason="transport")
    except httpx.HTTPError as error:
        # A local or content-level error (decoding, unsupported protocol, invalid URL) says nothing about host health.
        logger.info("Statute fetch local error (%s): %s", type(error).__name__, current)
        return FetchResult(0, url=current, reason="local_error")
