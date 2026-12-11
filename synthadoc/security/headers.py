# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Response headers that tell the browser how far to trust what it receives.

Every answer says not to guess its content type and not to send a Referer. The web page and its
files under ``/app`` also carry a Content-Security-Policy that allows scripts from the page's
own files only, so markup that slipped past the renderer still cannot run, and nothing in the
page can be sent to, or loaded from, another host.

Pure ASGI, so a streamed answer (server-sent events, MCP) is not buffered.
"""
from __future__ import annotations

# 'unsafe-inline' is for styles only: the page editor injects <style> elements, and script
# execution is not affected by it. img-src has no http(s): a remote image is a request made for
# whoever wrote the markdown (a tracking pixel, or page text carried out in the URL).
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "object-src 'none'",
])

_EVERY_RESPONSE = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)
_WEB_PAGE = (
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode("ascii")),
    (b"x-frame-options", b"DENY"),                      # browsers that predate frame-ancestors
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
)


def is_web_page_path(path: str) -> bool:
    return path == "/app" or path.startswith("/app/")


class SecurityHeadersMiddleware:
    """Add the headers above to every HTTP response; a header a route set itself is kept."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        wanted = _EVERY_RESPONSE + (_WEB_PAGE if is_web_page_path(scope.get("path", "")) else ())

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [
                    (name, value) for name, value in wanted if name not in present]
            await send(message)

        await self.app(scope, receive, send_with_headers)
