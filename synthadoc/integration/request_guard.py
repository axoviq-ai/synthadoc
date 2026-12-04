# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which requests the server answers at all, whether or not authentication is on.

* A request a browser makes **for another website** is refused. Browsers say so with
  ``Origin`` and ``Sec-Fetch-Site``; the CLI, MCP clients and other wikis send neither.
* A server bound to this machine only answers to this machine's names, so a website whose
  name has been pointed at 127.0.0.1 cannot pass for the server's own pages.
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional
from urllib.parse import urlsplit

from synthadoc.auth.middleware import _Quiet, _send_json, is_public, route_path

LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})

OTHER_SITE_DETAIL = "Request refused: it came from another website"
UNKNOWN_HOST_DETAIL = "Request refused: unknown host name"


def _host_name(netloc: str) -> str:
    """``[::1]:7070`` -> ``::1``; ``Example.COM:80`` -> ``example.com``."""
    try:
        return (urlsplit("//" + netloc).hostname or "").lower()
    except ValueError:
        return ""


class RequestGuard:
    """Pure ASGI, so it covers mounted apps and does not buffer streams."""

    def __init__(self, app, allowed_origins: Iterable[str],
                 allowed_hosts: Optional[Iterable[str]] = None,
                 proxy_names: Iterable[str] = (),
                 admin_hosts: Optional[Iterable[str]] = None) -> None:
        self.app = app
        self._origins = frozenset(allowed_origins)
        # Configured by the operator for a reverse proxy: trusted as a page's origin too,
        # because a proxy may rewrite Host and the two would then not match.
        self._proxy_names = frozenset(n.lower() for n in proxy_names)
        # None: the server is reachable by names we cannot know, so any is accepted.
        self._hosts = None if allowed_hosts is None else frozenset(
            h.lower().strip("[]") for h in allowed_hosts) | self._proxy_names
        # The admin listener answers only to these names (None: the public rule applies).
        # Proxy names are not added: a proxy never fronts the admin port.
        self._admin_hosts = None if admin_hosts is None else frozenset(
            h.lower().strip("[]") for h in admin_hosts)
        self._refused = _Quiet(logging.WARNING)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers: dict[bytes, str] = {}
        for key, value in scope.get("headers", []):
            headers.setdefault(key.lower(), value.decode("latin-1"))
        detail = self._refusal(scope, headers)
        if detail is None:
            return await self.app(scope, receive, send)
        self._refused("%s (%s %r, origin %r, host %r)", detail, scope.get("method"),
                      route_path(scope)[:200], headers.get(b"origin", "")[:200],
                      headers.get(b"host", "")[:200])
        await _send_json(send, 403, detail)

    def _refusal(self, scope, headers: dict[bytes, str]) -> Optional[str]:
        host = headers.get(b"host")
        hosts = self._hosts
        if (scope.get("state") or {}).get("listener") == "admin" and self._admin_hosts is not None:
            hosts = self._admin_hosts
        if hosts is not None and host is not None and _host_name(host) not in hosts:
            return UNKNOWN_HOST_DETAIL
        origin = headers.get(b"origin")
        if origin is not None:
            if origin in self._origins:
                return None
            parts = urlsplit(origin)
            if parts.scheme in ("http", "https") and (parts.hostname or "") in self._proxy_names:
                return None
            if host and parts.scheme in ("http", "https") and parts.netloc.lower() == host.lower():
                return None                                  # the server's own pages
        elif headers.get(b"sec-fetch-site") not in ("cross-site", "same-site"):
            return None
        # Opening the console (static files) or the health check from a link is harmless.
        if origin is None and is_public(scope.get("method", ""), route_path(scope)):
            return None
        return OTHER_SITE_DETAIL
