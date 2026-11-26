"""Is a URL safe for the server to call? (webhooks: https only, never a private address)."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

Resolver = Callable[[str, int], Iterable[str]]


def system_resolver(host: str, port: int) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


def public_address(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not (addr.is_multicast or addr.is_reserved or addr.is_loopback
                                   or addr.is_link_local or addr.is_private or addr.is_unspecified)


def check_webhook_url(url: str, resolve: Resolver | None = system_resolver) -> str:
    """Return the URL if it may receive webhooks, else raise ValueError with the reason.

    https only, no credentials in the URL, and every address the host resolves to must be public
    (no loopback, private, link-local, CGNAT or metadata addresses). Called again before each delivery,
    so a DNS record changed after the subscription (rebinding) is caught too.
    """
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError("the URL is missing or too long")
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise ValueError("webhook URLs must use https")
    if parts.username or parts.password:
        raise ValueError("webhook URLs must not carry credentials")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise ValueError("the URL has no host")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("webhook URLs must point at a public host")
    try:
        port = parts.port or 443
    except ValueError as error:
        raise ValueError("the URL has an invalid port") from error
    try:
        ipaddress.ip_address(host.strip("[]"))
        addresses: Iterable[str] = [host.strip("[]")]
    except ValueError:
        if resolve is None:
            return url.strip()
        try:
            addresses = list(resolve(host, port))
        except OSError as error:
            raise ValueError(f"the host {host} does not resolve") from error
    addresses = list(addresses)
    if not addresses:
        raise ValueError(f"the host {host} does not resolve")
    bad = [a for a in addresses if not public_address(a)]
    if bad:
        raise ValueError("webhook URLs must not point at private, loopback or reserved addresses")
    return url.strip()
