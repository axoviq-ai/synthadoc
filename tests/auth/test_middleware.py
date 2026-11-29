# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The middleware, driven as raw ASGI so paths reach it exactly as a socket would send them."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from synthadoc.auth.authenticator import AuthUnavailable
from synthadoc.auth.middleware import AuthMiddleware, is_public, route_path
from synthadoc.auth.principal import LOCAL, Principal

KEY = "sd_" + "a" * 12 + "_" + "b" * 64
ALICE = Principal("aaaaaaaaaaaa", "api_key", "alice", "viewer", frozenset({"read"}), "w")


class FakeAuth:
    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.error = error

    async def authenticate(self, credential, client_ip):
        self.calls.append((credential, client_ip))
        if self.error is not None:
            raise self.error
        return ALICE if credential == KEY else None

    def close(self) -> None:
        pass


class Inner:
    def __init__(self) -> None:
        self.scopes: list[dict] = []

    async def __call__(self, scope, receive, send):
        self.scopes.append(scope)
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"inner"})


async def call(app, path="/status", method="GET", headers=(), *, kind="http", **extra):
    scope = {"type": kind, "path": path, "method": method,
             "headers": [(k.lower().encode(), v if isinstance(v, bytes) else v.encode())
                         for k, v in headers],
             "client": ("10.0.0.9", 1), **extra}
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


def status(sent):
    return sent[0]["status"]


def build(error=None, enforce=True):
    auth, inner = FakeAuth(error), Inner()
    return AuthMiddleware(inner, authenticator=auth, enforce=enforce,
                          authorize=lambda *_: True), auth, inner


def bearer(value=KEY, scheme="Bearer"):
    return [("Authorization", f"{scheme} {value}")]


@pytest.mark.parametrize("path", ["/health", "/app", "/app/", "/app/assets/x.js",
                                  "/app/../status"])
async def test_public_get_paths(path):
    # "/app/../status" sent raw stays under /app/, where the router serves the SPA.
    app, auth, inner = build()
    assert status(await call(app, path)) == 200
    assert auth.calls == [] and "principal" not in inner.scopes[0].get("state", {})


@pytest.mark.parametrize("method,path", [
    ("GET", "/healthz"), ("GET", "/health/"), ("GET", "/appx"), ("GET", "/APP"),
    ("GET", "//status"), ("GET", "//health"), ("POST", "/health"), ("HEAD", "/health"),
    ("POST", "/app/"), ("GET", "/"), ("GET", "/docs"), ("GET", "/openapi.json"),
    ("GET", "/mcp/sse"), ("POST", "/mcp/messages/"),
])
async def test_everything_else_needs_a_key(method, path):
    app, _, inner = build()
    assert status(await call(app, path, method)) == 401
    assert inner.scopes == []


def test_is_public_is_exact():
    assert is_public("GET", "/health") and not is_public("get ", "/health")


@pytest.mark.parametrize("path,root,expected", [
    ("/status", "", "/status"),
    ("/proxy/status", "/proxy", "/status"),
    ("/app/status", "/app", "/status"),
    ("/application/x", "/app", "/application/x"),
    ("/app", "/app", ""),
])
def test_route_path_matches_the_router(path, root, expected):
    assert route_path({"path": path, "root_path": root}) == expected


async def test_root_path_cannot_make_a_protected_route_public():
    app, _, inner = build()
    assert status(await call(app, "/app/status", root_path="/app")) == 401
    assert inner.scopes == []


@pytest.mark.parametrize("headers", [
    bearer(), bearer(scheme="bearer"), bearer(scheme="BEARER"),
    [("Authorization", f"Bearer   {KEY}  ")],
])
async def test_accepted_header_forms(headers):
    app, auth, inner = build()
    assert status(await call(app, headers=headers)) == 200
    assert auth.calls == [(KEY, "10.0.0.9")]
    assert inner.scopes[0]["state"]["principal"] is ALICE


@pytest.mark.parametrize("headers", [
    [],
    bearer() + bearer(),
    [("Authorization", "Bearer " + "x" * 300)],
    [("Authorization", KEY)],
    [("Authorization", f"Basic {KEY}")],
    [("Authorization", "Bearer ")],
    [("Authorization", b"Bearer \xff\xfe")],
    [("Proxy-Authorization", f"Bearer {KEY}")],
    [("Cookie", f"Authorization=Bearer {KEY}")],
    [("X-API-Key", KEY)],
], ids=["none", "two", "too-long", "no-scheme", "basic", "empty", "non-ascii", "proxy",
        "cookie", "x-api-key"])
async def test_refused_headers(headers):
    app, _, inner = build()
    assert status(await call(app, headers=headers)) == 401
    assert inner.scopes == []


async def test_query_string_key_is_ignored():
    app, auth, _ = build()
    sent = await call(app, query_string=f"api_key={KEY}&access_token={KEY}".encode())
    assert status(sent) == 401 and auth.calls == []


async def test_every_401_is_identical():
    app, _, _ = build()
    seen = [await call(app), await call(app, headers=bearer("sd_wrong")),
            await call(app, headers=bearer() + bearer())]
    assert seen[0] == seen[1] == seen[2]
    start, body = seen[0]
    assert (b"www-authenticate", b"Bearer") in start["headers"]
    assert json.loads(body["body"]) == {"detail": "Authentication required"}


async def test_client_may_be_absent():
    app, auth, _ = build()
    assert status(await call(app, headers=bearer(), client=None)) == 200
    assert auth.calls == [(KEY, None)]
    assert status(await call(app, client=None)) == 401


@pytest.mark.parametrize("error", [AuthUnavailable("busy"), OSError("disk"), RuntimeError("x")])
async def test_authenticator_failure_is_503_not_open(error):
    app, _, inner = build(error)
    sent = await call(app, headers=bearer())
    assert status(sent) == 503
    assert json.loads(sent[1]["body"]) == {"detail": "Authentication unavailable"}
    assert inner.scopes == []


async def test_cancellation_is_not_turned_into_503():
    app, _, _ = build(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await call(app, headers=bearer())


async def test_enforce_off_passes_everything_as_local():
    inner = Inner()
    app = AuthMiddleware(inner, authenticator=None, enforce=False)
    assert status(await call(app, "/shutdown", "POST")) == 200
    assert inner.scopes[0]["state"]["principal"] is LOCAL


def test_enforce_on_requires_an_authenticator():
    with pytest.raises(ValueError):
        AuthMiddleware(Inner(), authenticator=None, enforce=True)


async def test_websocket_is_refused():
    app, _, inner = build()
    sent = await call(app, kind="websocket", headers=bearer())
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert inner.scopes == []


async def test_lifespan_passes_through():
    app, auth, inner = build()
    await call(app, kind="lifespan")
    assert inner.scopes[0]["type"] == "lifespan" and auth.calls == []


async def test_logs_never_carry_the_header(caplog):
    secret = "sd_" + "c" * 12 + "_" + "d" * 64
    with caplog.at_level(logging.DEBUG):
        app, _, _ = build()
        await call(app, headers=bearer(secret))
        failing, _, _ = build(OSError("disk"))
        await call(failing, headers=bearer(secret))
    assert "/status" in caplog.text and "10.0.0.9" in caplog.text
    assert "d" * 20 not in caplog.text and "Bearer" not in caplog.text


async def test_a_principal_left_on_a_shared_state_is_removed():
    """A transport that reused one state dict must not lend a principal to the next request."""
    app, _, inner = build()
    state: dict = {}
    assert status(await call(app, headers=bearer(), state=state)) == 200
    assert state["principal"] is ALICE
    assert status(await call(app, "/health", state=state)) == 200
    assert "principal" not in inner.scopes[-1]["state"]
    state["principal"] = ALICE
    assert status(await call(app, state=state)) == 401
    assert "principal" not in state


@pytest.mark.parametrize("error,level", [(None, "INFO"), (OSError("disk"), "ERROR")])
async def test_a_flood_of_refusals_does_not_flood_the_log(caplog, error, level):
    app, _, _ = build(error)
    with caplog.at_level(logging.INFO, logger="synthadoc.auth.middleware"):
        for _ in range(50):
            await call(app, "/" + "p" * 5000, headers=bearer() if error else ())
    lines = [r for r in caplog.records if r.levelname == level]
    assert len(lines) == 1
    assert len(lines[0].getMessage()) < 500


async def test_the_next_line_says_how_many_were_left_out(caplog):
    app, _, _ = build()
    now = [0.0]
    app._refused._clock = lambda: now[0]
    with caplog.at_level(logging.INFO, logger="synthadoc.auth.middleware"):
        for _ in range(4):
            await call(app)
        now[0] = 61.0
        await call(app)
    assert "3 more" in caplog.records[-1].getMessage()
