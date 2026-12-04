# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Checks for a request that carries a session **cookie**.

A cookie is sent by the browser whoever asked for the request, so on its own it proves
nothing. ``SameSite`` does not help between two wikis on ``localhost`` (the same site on
different ports), and chat actions can run from a ``GET``. So a cookie request must come from
this server's own page:

* a state-changing request needs the session's CSRF token in ``X-CSRF-Token`` **and** an
  ``Origin`` equal to the server's own (or a host name the operator listed for a proxy). The
  origins CORS allows for development servers do not count here;
* a read must be marked same-origin by the browser (``Sec-Fetch-Site``), or carry the own
  ``Origin``, or carry neither (a program, which holds no cookie).

Requests that authenticate with ``Authorization: Bearer`` never come here: nothing ambient
is attached to them.
"""
from __future__ import annotations

import hmac
from typing import Iterable, Optional
from urllib.parse import urlsplit

from synthadoc.auth.session_token import csrf_token
from synthadoc.auth.transport import header

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# "none" is a person typing or bookmarking the address: a page cannot cause it.
_OWN_FETCH_SITES = frozenset({"same-origin", "none"})


def own_origin(scope) -> Optional[str]:
    """``scheme://host[:port]`` as the server sees it, or ``None`` without a ``Host``."""
    host = header(scope, b"host")
    if not host:
        return None
    return f"{scope.get('scheme', 'http')}://{host}"


def _origin_is_own(origin: str, scope, proxy_names: Iterable[str]) -> bool:
    expected = own_origin(scope)
    if expected is not None and origin.lower() == expected.lower():
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return (parts.scheme in ("http", "https")
            and (parts.hostname or "").lower() in {n.lower() for n in proxy_names})


def cookie_request_refusal(scope, secret: str, *, proxy_names: Iterable[str] = ()) -> Optional[str]:
    """Why a cookie request is refused, or ``None`` when it may proceed. The reason is for
    the log only; the caller answers ``403`` with the same body for every one."""
    method = str(scope.get("method", "")).upper()
    origin = header(scope, b"origin")
    fetch_site = header(scope, b"sec-fetch-site")

    if fetch_site is not None and fetch_site.lower() not in _OWN_FETCH_SITES:
        return "request marked as coming from another origin"
    if origin is not None and not _origin_is_own(origin, scope, proxy_names):
        return "foreign Origin"
    if method in SAFE_METHODS:
        return None

    if origin is None:
        return "no Origin on a state-changing request"
    presented = header(scope, b"x-csrf-token")
    if presented is None or not hmac.compare_digest(
            presented.encode("utf-8", "replace"), csrf_token(secret).encode("ascii")):
        return "missing or wrong CSRF token"
    return None


def public_post_refusal(scope, *, proxy_names: Iterable[str] = ()) -> Optional[str]:
    """Why a public state-changing request (sign-in) is refused, or ``None``. It carries no
    cookie yet, so there is no token to check, but a page on another origin must not be able
    to sign the browser in as someone else: the request must come from the server's own
    origin, or from a client that sends no ``Origin`` at all (a script, not a page)."""
    fetch_site = header(scope, b"sec-fetch-site")
    if fetch_site is not None and fetch_site.lower() not in _OWN_FETCH_SITES:
        return "request marked as coming from another origin"
    origin = header(scope, b"origin")
    if origin is not None and not _origin_is_own(origin, scope, proxy_names):
        return "foreign Origin"
    return None
