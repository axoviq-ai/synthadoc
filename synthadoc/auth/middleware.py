# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""One ASGI layer over the whole app, mounts included: no key, no request.

Pure ASGI rather than ``BaseHTTPMiddleware`` so streamed responses are not buffered, and
rather than a FastAPI dependency so the mounted ``/mcp`` app cannot be missed.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Callable, Optional

from synthadoc.auth.authenticator import Authenticator
from synthadoc.auth.principal import LOCAL
from synthadoc.auth.scope_map import is_allowed

logger = logging.getLogger(__name__)

# "Bearer " plus a key is 87 bytes; anything much longer is not parsed.
_MAX_HEADER_BYTES = 256

UNAUTHENTICATED_DETAIL = "Authentication required"
UNAVAILABLE_DETAIL = "Authentication unavailable"

_LOGGED_PATH_CHARS = 200
_LOG_INTERVAL_SECONDS = 60.0


class _Quiet:
    """One line per interval, saying how many were left out; the rest go to DEBUG.

    Anyone who can reach the port chooses how often these happen and what path they carry,
    so they must not be able to fill the log (rate limiting itself is step 9).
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


async def send_forbidden(send) -> None:
    await _send_json(send, 403, "Not permitted")


async def send_unavailable(send) -> None:
    await _send_json(send, 503, UNAVAILABLE_DETAIL)


class AuthMiddleware:
    def __init__(self, app, authenticator: Optional[Authenticator], enforce: bool,
                 authorize: Callable = is_allowed) -> None:
        if enforce and authenticator is None:
            raise ValueError("enforcement needs an authenticator")
        self.app = app
        self._authenticator = authenticator
        self._enforce = enforce
        # Defaults to the scope table, so leaving it out cannot open everything.
        self._authorize = authorize
        self._refused = _Quiet(logging.INFO)
        self._forbidden = _Quiet(logging.INFO)
        self._unavailable = _Quiet(logging.ERROR)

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
        principal = None
        credential = _bearer(scope)
        if credential is not None:
            try:
                principal = await self._authenticator.authenticate(credential, client_ip)
            except Exception as exc:                        # not CancelledError
                self._unavailable("authentication unavailable for %s %r from %s: %s %s",
                                  method, path[:_LOGGED_PATH_CHARS], client_ip, exc,
                                  getattr(exc, "detail", "") or "")
                return await send_unavailable(send)
        if principal is None:
            self._refused("refused %s %r from %s: authentication required",
                          method, path[:_LOGGED_PATH_CHARS], client_ip)
            return await send_unauthorized(send)
        if not self._authorize(scope, principal, path):
            self._forbidden("refused %s %r from %s: key %s lacks the scope", method,
                            path[:_LOGGED_PATH_CHARS], client_ip, principal.id)
            return await send_forbidden(send)
        scope["state"]["principal"] = principal
        await self.app(scope, receive, send)
