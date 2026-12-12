# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""How a request reached the server: over HTTPS or not, and from where.

A password and a session cookie must not cross a network in the clear. The server often
sits behind a reverse proxy that ends TLS, so ``X-Forwarded-Proto`` is honoured, but only
from a proxy on this machine and only for a host name the operator listed
(``[server] allowed_hosts``): anyone else could write that header themselves.
"""
from __future__ import annotations

import ipaddress
from typing import Iterable, Optional
from urllib.parse import urlsplit

LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def header(scope, name: bytes) -> Optional[str]:
    """The first value of a request header, or ``None``."""
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def host_name(scope) -> str:
    """The ``Host`` header's name without port, lower-cased (``[::1]:7070`` -> ``::1``)."""
    raw = header(scope, b"host")
    if not raw:
        return ""
    try:
        return (urlsplit("//" + raw).hostname or "").lower()
    except ValueError:
        return ""


def is_loopback_address(address: Optional[str]) -> bool:
    if not address:
        return False
    address = str(address).lower()
    return address == "::1" or address.startswith("127.") or address == "::ffff:127.0.0.1"


def client_is_loopback(scope) -> bool:
    client = scope.get("client")
    return bool(client) and is_loopback_address(client[0])


def bounded_text(value: object, limit: int = 100) -> str:
    """Text from a client, safe for a log line or an audit row: no control characters, cut."""
    text = "".join(c for c in str(value) if c.isprintable() or c == " ")
    return text[:limit]


def client_address(scope, *, proxy_names: Iterable[str]) -> Optional[str]:
    """The address a request is counted under.

    The peer's own, unless a proxy on this machine relayed it: the peer is loopback **and**
    ``Host`` is a name the operator listed (the two conditions ``request_is_https`` needs).
    Then it is the **last** ``X-Forwarded-For`` entry, because a proxy appends what it saw
    while the first entries are whatever the client wrote. Always an address, never a verdict
    on whether to limit it.
    """
    client = scope.get("client")
    peer = str(client[0]) if client and client[0] else None
    if peer is None:
        return None
    return forwarded_client(scope, proxy_names=proxy_names) or peer


def forwarded_client(scope, *, proxy_names: Iterable[str]) -> Optional[str]:
    """The client address a same-host proxy reported, or ``None`` when there is no such
    report to trust: not a loopback peer, a ``Host`` the operator did not list, no
    ``X-Forwarded-For``, or a last entry that is not an address."""
    client = scope.get("client")
    if not client or not is_loopback_address(client[0]):
        return None
    if host_name(scope) not in {name.lower() for name in proxy_names}:
        return None
    # Every line, in order: a proxy may add its own line instead of appending to the client's.
    forwarded = ",".join(v.decode("latin-1") for k, v in scope.get("headers", [])
                         if k.lower() == b"x-forwarded-for")
    last = forwarded.split(",")[-1].strip()
    try:
        return str(ipaddress.ip_address(last)) if last else None
    except ValueError:
        return None


def request_is_https(scope, *, proxy_names: Iterable[str]) -> bool:
    if scope.get("scheme") == "https":
        return True
    forwarded = header(scope, b"x-forwarded-proto")
    listed = {name.lower() for name in proxy_names}
    return (forwarded is not None and forwarded.strip().lower() == "https"
            and client_is_loopback(scope) and host_name(scope) in listed)


def looks_proxied(scope) -> bool:
    """The request carries any forwarding header."""
    return any(key.lower().startswith(b"x-forwarded-") or key.lower() == b"forwarded"
               for key, _ in scope.get("headers", []))


def sign_in_transport_ok(scope, *, proxy_names: Iterable[str],
                         allow_plain_http: bool = False) -> bool:
    """HTTPS, or a plain connection from this machine to one of its own names, or any
    connection when the operator accepted plain HTTP on purpose (``allow_plain_http``).

    Any forwarding header means a proxy relayed the request, so it is local only if the
    proxy did not rewrite ``Host`` to a loopback name: it then needs HTTPS to count."""
    if allow_plain_http or request_is_https(scope, proxy_names=proxy_names):
        return True
    if looks_proxied(scope):
        return False
    return client_is_loopback(scope) and host_name(scope) in LOOPBACK_NAMES
