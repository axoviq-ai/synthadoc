# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""How a request reached the server: over HTTPS or not, and from where.

A password and a session cookie must not cross a network in the clear. The server often
sits behind a reverse proxy that ends TLS, so ``X-Forwarded-Proto`` is honoured, but only
from a proxy on this machine and only for a host name the operator listed
(``[server] allowed_hosts``): anyone else could write that header themselves.
"""
from __future__ import annotations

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


def client_is_loopback(scope) -> bool:
    client = scope.get("client")
    if not client or not client[0]:
        return False
    address = str(client[0]).lower()
    return address == "::1" or address.startswith("127.") or address == "::ffff:127.0.0.1"


def request_is_https(scope, *, proxy_names: Iterable[str]) -> bool:
    if scope.get("scheme") == "https":
        return True
    forwarded = header(scope, b"x-forwarded-proto")
    listed = {name.lower() for name in proxy_names}
    return (forwarded is not None and forwarded.strip().lower() == "https"
            and client_is_loopback(scope) and host_name(scope) in listed)


def _came_through_a_proxy(scope) -> bool:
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
    if _came_through_a_proxy(scope):
        return False
    return client_is_loopback(scope) and host_name(scope) in LOOPBACK_NAMES
