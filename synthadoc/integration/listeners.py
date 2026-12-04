# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which listener a request arrived on.

The same app is served on a public port and on a loopback-only admin port. This wrapper
stamps the request with the listener, before anything else sees it, so the authentication
and Host rules can differ. The mark comes only from here: a header, query value or body a
client sends is never read for it, and a value already on the scope is overwritten.
"""
from __future__ import annotations

from typing import Literal

from synthadoc.auth.middleware import _send_json, route_path

NOT_FOUND = {"detail": "Not Found"}
# The admin listener carries no MCP and no sign-in: it takes the local admin key only.
_NOT_ON_ADMIN = ("/mcp", "/auth/login")


class ListenerMark:
    def __init__(self, app, name: Literal["public", "admin"]) -> None:
        self.app = app
        self._name = name

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":                      # lifespan passes straight through
            return await self.app(scope, receive, send)
        scope.setdefault("state", {})["listener"] = self._name
        if self._name == "admin":
            path = route_path(scope)
            if any(path == p or path.startswith(p + "/") for p in _NOT_ON_ADMIN):
                return await _send_json(send, 404, NOT_FOUND)
        await self.app(scope, receive, send)
