# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""One ASGI layer over the whole app, mounts included: no key, no request.

Pure ASGI rather than ``BaseHTTPMiddleware`` so streamed responses are not buffered, and
rather than a FastAPI dependency so the mounted ``/mcp`` app cannot be missed.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from typing import Callable, Iterable, Optional
from urllib.parse import parse_qsl

from synthadoc.auth.authenticator import Authenticator
from synthadoc.auth.csrf import cookie_request_refusal
from synthadoc.auth.limiter import BadKeyLimiter
from synthadoc.auth.principal import LOCAL
from synthadoc.auth.scope_map import is_allowed
from synthadoc.auth.session_token import parse_session_token
from synthadoc.auth.transport import (client_address, client_is_loopback, forwarded_client,
                                      is_loopback_address, looks_proxied)

logger = logging.getLogger(__name__)

# "Bearer " plus a key is 87 bytes; anything much longer is not parsed.
_MAX_HEADER_BYTES = 256

UNAUTHENTICATED_DETAIL = "Authentication required"
PASSWORD_CHANGE_DETAIL = "Password change required"

# A user whose password an administrator chose may do only these until they change it.
_WHILE_PASSWORD_MUST_CHANGE = frozenset({
    ("GET", "/auth/me"), ("POST", "/auth/password"), ("POST", "/auth/logout")})
UNAVAILABLE_DETAIL = "Authentication unavailable"
TOO_MANY_DETAIL = "Too many requests"

# Open ``/mcp/sse`` streams one key may hold. Each one keeps a connection and a task alive.
MAX_STREAMS_PER_KEY = 10
_STREAM_RETRY_SECONDS = 5

# The first event of an MCP SSE stream names the session; it is complete at the blank line.
_ENDPOINT_EVENT_RE = re.compile(
    rb"event: endpoint\r?\ndata: [^\r\n]*?[?&]session_id=([0-9a-fA-F-]{32,36})[^\r\n]*\r?\n\r?\n")
_ENDPOINT_BUFFER_BYTES = 4096

_LOGGED_PATH_CHARS = 200
_LOG_INTERVAL_SECONDS = 60.0


class _Quiet:
    """One line per interval, saying how many were left out; the rest go to DEBUG.

    Anyone who can reach the port chooses how often these happen and what path they carry,
    so they must not be able to fill the log (the per-address limit on wrong keys is ``BadKeyLimiter``).
    """

    def __init__(self, level: int) -> None:
        self._level = level
        self._clock = time.monotonic
        self._last: Optional[float] = None
        self._left_out = 0

    def __call__(self, message: str, *args) -> None:
        now = self._clock()
        if self._last is not None and now - self._last < _LOG_INTERVAL_SECONDS:
            self._left_out += 1
            logger.debug(message, *args)
            return
        if self._left_out:
            message, args = message + " (%d more since the last line)", (*args, self._left_out)
        self._last, self._left_out = now, 0
        logger.log(self._level, message, *args)


def route_path(scope) -> str:
    """The path the router matches: ``path`` with ``root_path`` stripped, as Starlette does.

    Matching on the raw path instead would make ``/app/status`` public behind
    ``root_path="/app"`` while the router served ``/status``.
    """
    path = scope["path"]
    root = scope.get("root_path", "")
    if not root or not path.startswith(root):
        return path
    if path == root:
        return ""
    return path[len(root):] if path[len(root)] == "/" else path


def is_public(method: str, path: str) -> bool:
    """``/health`` (probes send no credential) and the web console's static files (it must
    load before anyone can enter a key). Nothing else."""
    if method == "POST" and path == "/auth/login":        # how anyone gets a credential at all
        return True
    return method == "GET" and (path in ("/health", "/app") or path.startswith("/app/"))


def _bearer(scope) -> Optional[str]:
    values = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
    if len(values) != 1 or len(values[0]) > _MAX_HEADER_BYTES:
        return None
    try:
        scheme, _, token = values[0].decode("ascii").partition(" ")
    except UnicodeDecodeError:
        return None
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


def _has_authorization(scope) -> bool:
    return any(k.lower() == b"authorization" for k, _ in scope.get("headers", []))


def _is_mcp(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


def _session_cookie(scope, name: str) -> Optional[str]:
    """The value of the one cookie called *name*; ``None`` if absent or given more than once
    (which cookie a browser would honour then is not something to guess)."""
    found: list[str] = []
    for key, value in scope.get("headers", []):
        if key.lower() != b"cookie" or len(value) > 4096:
            continue
        for part in value.decode("latin-1").split(";"):
            cookie_name, _, cookie_value = part.strip().partition("=")
            if cookie_name == name:
                found.append(cookie_value)
    return found[0] if len(found) == 1 else None


def _canonical_session(value: str) -> Optional[str]:
    """One spelling per session, as ``mcp`` reads it (it accepts dashes and upper case)."""
    try:
        return uuid.UUID(hex=value).hex
    except ValueError:
        return None


def _posted_session(scope) -> Optional[str]:
    """The ``session_id`` of a message POST; ``None`` unless exactly one is given."""
    query = scope.get("query_string", b"").decode("latin-1")
    values = [v for k, v in parse_qsl(query, keep_blank_values=True) if k == "session_id"]
    return _canonical_session(values[0]) if len(values) == 1 else None


async def _send_json(send, status: int, detail: str, headers: tuple = ()) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
        *headers,
    ]})
    await send({"type": "http.response.body", "body": body})


async def send_unauthorized(send) -> None:
    """One answer for every cause: missing, malformed, unknown, revoked or expired."""
    await _send_json(send, 401, UNAUTHENTICATED_DETAIL, ((b"www-authenticate", b"Bearer"),))


async def send_forbidden(send, detail: str = "Not permitted") -> None:
    await _send_json(send, 403, detail)


async def send_unavailable(send) -> None:
    await _send_json(send, 503, UNAVAILABLE_DETAIL)


class AuthMiddleware:
    def __init__(self, app, authenticator: Optional[Authenticator], enforce: bool,
                 authorize: Callable = is_allowed, *,
                 session_authenticator: Optional[Authenticator] = None,
                 cookie_name: Optional[object] = None,          # a name, or a callable giving it
                 proxy_names: Iterable[str] = (),
                 admin_authenticator: Optional[Authenticator] = None,
                 limiter: Optional[BadKeyLimiter] = None) -> None:
        if enforce and authenticator is None:
            raise ValueError("enforcement needs an authenticator")
        self.app = app
        self._authenticator = authenticator
        # A signed-in user's cookie: honoured only when no Authorization header is sent and
        # never on /mcp, which stays bearer-only.
        self._cookie_auth = session_authenticator
        # The only credential the admin listener accepts (``scope["state"]["listener"]``).
        self._admin_auth = admin_authenticator
        self._cookie_name = cookie_name
        self._proxy_names = tuple(proxy_names)
        self._enforce = enforce
        # Wrong keys per client address, public listener only (``None``: no limit).
        self._limiter = limiter
        self._throttled = _Quiet(logging.INFO)
        self._proxy_notice = _Quiet(logging.WARNING)
        # Defaults to the scope table, so leaving it out cannot open everything.
        self._authorize = authorize
        self._refused = _Quiet(logging.INFO)
        self._forbidden = _Quiet(logging.INFO)
        # MCP session id -> id of the key that opened the stream. ``mcp`` does not tie the
        # two together, so any key holder who learnt an id could inject into that stream.
        self._sessions: dict[str, str] = {}
        # Key id -> streams open now. Taken before the app runs (the session id is only known
        # after its first event) and given back in a ``finally``, however the stream ends.
        self._streams: dict[str, int] = {}
        self._stream_refused = _Quiet(logging.INFO)
        self._unavailable = _Quiet(logging.ERROR)

    def _limited_address(self, scope) -> Optional[str]:
        """The address to count wrong keys under, or ``None`` when this request is not limited.

        Not limited: no limiter, the admin listener (loopback, the local admin key, and the way
        back in), and a request from this machine itself. A same-host proxy is told apart by a
        listed ``Host`` (``client_address``); a loopback request that carries proxy headers
        but an unlisted ``Host`` is treated as local too, and the operator is told once.
        """
        if self._limiter is None or scope["state"].get("listener") == "admin":
            return None
        address = client_address(scope, proxy_names=self._proxy_names)
        if address is None:
            return None
        if is_loopback_address(address):
            if (client_is_loopback(scope) and looks_proxied(scope)
                    and forwarded_client(scope, proxy_names=self._proxy_names) is None):
                self._proxy_notice(
                    "a request from this machine carried proxy headers but no usable client "
                    "address: its Host is not in [server] allowed_hosts, or X-Forwarded-For is "
                    "missing or not an address. Add the proxy's host name to [server] "
                    "allowed_hosts and have it send X-Forwarded-For, so client addresses are "
                    "counted (until then these requests are not rate-limited)")
            return None
        return address

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind == "lifespan":
            return await self.app(scope, receive, send)
        # Only this middleware may say who a request is. A server that shared one state dict
        # between requests must not lend the last caller's identity to a public path.
        scope.setdefault("state", {}).pop("principal", None)
        if not self._enforce:
            scope["state"]["principal"] = LOCAL
            return await self.app(scope, receive, send)
        if kind != "http":                                  # no websocket routes exist
            return await send({"type": "websocket.close", "code": 1008})

        method, path = scope.get("method", ""), route_path(scope)
        if is_public(method, path):
            return await self.app(scope, receive, send)

        client = scope.get("client")
        client_ip = client[0] if client else None
        address = self._limited_address(scope)
        if address is not None:
            wait = self._limiter.retry_after(address)
            if wait:
                self._throttled("refused %s %r from %s: too many wrong keys (retry in %ds)",
                                method, path[:_LOGGED_PATH_CHARS], address, wait)
                return await _send_json(send, 429, TOO_MANY_DETAIL,
                                        ((b"retry-after", str(wait).encode("ascii")),))
        principal = None
        credential = _bearer(scope)
        cookie_token: Optional[str] = None
        authenticator = self._authenticator
        cookie_name = self._cookie_name() if callable(self._cookie_name) else self._cookie_name
        if scope["state"].get("listener") == "admin":
            authenticator = self._admin_auth          # may be None: then nothing authenticates
        elif (credential is None and not _has_authorization(scope) and not _is_mcp(path)
                and self._cookie_auth is not None and cookie_name):
            cookie_token = _session_cookie(scope, cookie_name)
            if cookie_token is not None:
                credential, authenticator = cookie_token, self._cookie_auth
        if credential is not None and authenticator is not None:
            try:
                principal = await authenticator.authenticate(credential, client_ip)
            except Exception as exc:                        # not CancelledError
                self._unavailable("authentication unavailable for %s %r from %s: %s %s",
                                  method, path[:_LOGGED_PATH_CHARS], client_ip, exc,
                                  getattr(exc, "detail", "") or "")
                return await send_unavailable(send)
        if principal is None:
            # Not counted when the credential was a session cookie: a stale cookie in a browser
            # is not a guess, and sign-in has its own throttle.
            if address is not None and credential is not None and cookie_token is None:
                self._limiter.record_failure(address)     # a key was sent and not accepted
            self._refused("refused %s %r from %s: authentication required",
                          method, path[:_LOGGED_PATH_CHARS], client_ip)
            return await send_unauthorized(send)
        if not self._authorize(scope, principal, path):
            self._forbidden("refused %s %r from %s: key %s lacks the scope", method,
                            path[:_LOGGED_PATH_CHARS], client_ip, principal.id)
            return await send_forbidden(send)
        if cookie_token is not None:
            # A cookie is sent whoever asked for the request: it must come from our own page.
            parsed = parse_session_token(cookie_token)
            reason = (cookie_request_refusal(scope, parsed[1], proxy_names=self._proxy_names)
                      if parsed else "malformed session token")
            if reason is not None:
                self._forbidden("refused %s %r from %s: cookie request: %s", method,
                                path[:_LOGGED_PATH_CHARS], client_ip, reason)
                return await send_forbidden(send)
            if principal.must_change_password and (method, path) not in _WHILE_PASSWORD_MUST_CHANGE:
                return await send_forbidden(send, PASSWORD_CHANGE_DETAIL)
        scope["state"]["principal"] = principal
        if method == "POST" and path == "/mcp/messages/":
            session = _posted_session(scope)
            if session is None or self._sessions.get(session) != principal.id:
                self._forbidden("refused %s %r from %s: key %s did not open that session",
                                method, path, client_ip, principal.id)
                return await send_forbidden(send)
        if method == "GET" and path == "/mcp/sse":
            return await self._serve_stream(scope, receive, send, principal.id)
        await self.app(scope, receive, send)

    async def _serve_stream(self, scope, receive, send, owner: str) -> None:
        """Pass the SSE stream through, noting which session it opened."""
        if self._streams.get(owner, 0) >= MAX_STREAMS_PER_KEY:
            self._stream_refused("refused MCP stream for key %s: %d are already open",
                                 owner, MAX_STREAMS_PER_KEY)
            return await _send_json(send, 429, TOO_MANY_DETAIL,
                                    ((b"retry-after", str(_STREAM_RETRY_SECONDS).encode("ascii")),))
        self._streams[owner] = self._streams.get(owner, 0) + 1    # no await since the check
        seen = bytearray()
        session: Optional[str] = None

        async def noting(message):
            nonlocal session
            if (session is None and message["type"] == "http.response.body"
                    and len(seen) < _ENDPOINT_BUFFER_BYTES):
                seen.extend(message.get("body", b""))
                found = _ENDPOINT_EVENT_RE.search(seen)
                if found:
                    session = _canonical_session(found.group(1).decode("ascii"))
                    if session is not None:
                        self._sessions[session] = owner
            await send(message)          # recorded before the client can see the whole event

        try:
            await self.app(scope, receive, noting)
        finally:
            if session is not None:
                self._sessions.pop(session, None)
            left = self._streams.get(owner, 1) - 1
            if left > 0:
                self._streams[owner] = left
            else:
                self._streams.pop(owner, None)
