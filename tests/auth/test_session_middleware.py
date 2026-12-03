# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The middleware with cookie credentials: which credential wins, what a cookie may do."""
from __future__ import annotations

import json

import pytest

from synthadoc.auth.middleware import AuthMiddleware, is_public
from synthadoc.auth.principal import Principal
from synthadoc.auth.session_token import csrf_token, generate_session

MADE = generate_session()
TOKEN, SECRET, CSRF = MADE.token, MADE.secret, csrf_token(MADE.secret)
KEY = "sd_" + "a" * 12 + "_" + "b" * 64
COOKIE_NAME = "synthadoc_sid_wiki1"
OWN = "http://localhost:7070"


def user(**kw):
    fields = dict(id="u1", type="user", name="alice", role="operator",
                  scopes=frozenset({"read", "write", "operate"}), wiki_id="wiki1",
                  session_id=MADE.session_id, must_change_password=False)
    return Principal(**{**fields, **kw})


class Fake:
    def __init__(self, accepts, principal) -> None:
        self.accepts, self.principal, self.calls = accepts, principal, []

    async def authenticate(self, credential, client_ip):
        self.calls.append(credential)
        return self.principal if credential == self.accepts else None

    def close(self) -> None:
        pass


class Inner:
    def __init__(self) -> None:
        self.seen = []

    async def __call__(self, scope, receive, send):
        self.seen.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"inner"})


def build(principal=None, *, keys_ok=True):
    keys = Fake(KEY if keys_ok else None, Principal("k", "api_key", "ci", None,
                                                    frozenset({"read", "write", "operate"}), "wiki1"))
    sessions = Fake(TOKEN, principal or user())
    inner = Inner()
    app = AuthMiddleware(inner, authenticator=keys, enforce=True, authorize=lambda *_: True,
                         session_authenticator=sessions, cookie_name=COOKIE_NAME)
    return app, keys, sessions, inner


async def call(app, path="/status", method="GET", headers=()):
    base = [("host", "localhost:7070")]
    scope = {"type": "http", "path": path, "method": method, "scheme": "http",
             "client": ("127.0.0.1", 1), "headers": [(k.lower().encode(), v.encode()) for k, v in base + list(headers)]}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


def status(sent):
    return sent[0]["status"]


def body(sent):
    return json.loads(sent[1]["body"]) if len(sent) > 1 and sent[1].get("body", b"")[:1] == b"{" else None


def cookie(value=TOKEN, name=COOKIE_NAME):
    return [("Cookie", f"{name}={value}")]


SAME = [("Sec-Fetch-Site", "same-origin")]
WRITE = [("Origin", OWN), ("X-CSRF-Token", CSRF)]


async def test_a_valid_cookie_signs_the_request_in():
    app, keys, sessions, inner = build()
    sent = await call(app, headers=cookie() + SAME)
    assert status(sent) == 200 and sessions.calls == [TOKEN] and keys.calls == []
    assert inner.seen[0]["state"]["principal"].name == "alice"


async def test_an_unknown_expired_or_malformed_cookie_is_401_with_the_generic_body():
    app, *_ = build()
    for value in ("sds_" + "1" * 12 + "_" + "2" * 64, "junk", ""):
        sent = await call(app, headers=cookie(value) + SAME)
        assert status(sent) == 401 and body(sent) == {"detail": "Authentication required"}


async def test_a_cookie_with_another_name_or_two_copies_is_ignored():
    app, _keys, sessions, _ = build()
    assert status(await call(app, headers=cookie(name="synthadoc_sid_wiki2") + SAME)) == 401
    twice = [("Cookie", f"{COOKIE_NAME}={TOKEN}; {COOKIE_NAME}={TOKEN}")]
    assert status(await call(app, headers=twice + SAME)) == 401 and sessions.calls == []


async def test_a_bearer_header_means_keys_only_even_with_a_valid_cookie():
    app, keys, sessions, inner = build()
    sent = await call(app, headers=[("Authorization", f"Bearer {KEY}")] + cookie())
    assert status(sent) == 200 and sessions.calls == [] and keys.calls == [KEY]
    assert inner.seen[0]["state"]["principal"].type == "api_key"
    # a bad bearer is not rescued by the cookie
    sent = await call(app, headers=[("Authorization", "Bearer nonsense")] + cookie() + SAME)
    assert status(sent) == 401 and sessions.calls == []
    sent = await call(app, headers=[("Authorization", "Basic abc")] + cookie() + SAME)
    assert status(sent) == 401 and sessions.calls == []


@pytest.mark.parametrize("path,method", [("/mcp/sse", "GET"), ("/mcp/messages/", "POST"), ("/mcp", "GET")])
async def test_a_cookie_is_never_accepted_on_the_mcp_mount(path, method):
    app, _keys, sessions, _ = build()
    sent = await call(app, path=path, method=method, headers=cookie() + SAME + WRITE)
    assert status(sent) == 401 and sessions.calls == []


async def test_a_cookie_write_without_the_token_or_origin_is_forbidden_and_never_reaches_the_app():
    app, _keys, _sessions, inner = build()
    for headers in ([("Origin", OWN)], [("X-CSRF-Token", CSRF)], [("Origin", "http://evil.example"), ("X-CSRF-Token", CSRF)],
                    [("Origin", "http://localhost:5173"), ("X-CSRF-Token", CSRF)], []):
        sent = await call(app, path="/jobs/lint", method="POST", headers=cookie() + headers)
        assert status(sent) == 403 and body(sent) == {"detail": "Not permitted"}
    assert inner.seen == []
    assert status(await call(app, path="/jobs/lint", method="POST", headers=cookie() + WRITE)) == 200


async def test_a_cookie_read_from_another_page_is_forbidden():
    app, _keys, _sessions, inner = build()
    for site in ("same-site", "cross-site"):
        assert status(await call(app, headers=cookie() + [("Sec-Fetch-Site", site)])) == 403
    assert inner.seen == []
    assert status(await call(app, headers=cookie() + SAME)) == 200


async def test_a_bearer_write_needs_no_token_or_origin():
    app, *_ = build()
    assert status(await call(app, path="/jobs/lint", method="POST",
                             headers=[("Authorization", f"Bearer {KEY}")])) == 200


ALLOWED_WHILE_TEMPORARY = [("GET", "/auth/me"), ("POST", "/auth/password"), ("POST", "/auth/logout")]
BLOCKED_WHILE_TEMPORARY = [("GET", "/status"), ("GET", "/query/stream"), ("POST", "/sessions"),
                           ("POST", "/jobs/lint"), ("GET", "/mcp/sse"), ("GET", "/auth/other")]


async def test_a_user_who_must_change_the_password_can_do_nothing_else():
    app, _keys, _sessions, inner = build(user(must_change_password=True))
    for method, path in BLOCKED_WHILE_TEMPORARY:
        if path.startswith("/mcp"):
            continue                                     # cookies never reach /mcp (tested above)
        sent = await call(app, path=path, method=method, headers=cookie() + SAME + WRITE)
        assert status(sent) == 403 and body(sent) == {"detail": "Password change required"}, (method, path)
    assert inner.seen == []
    for method, path in ALLOWED_WHILE_TEMPORARY:
        assert status(await call(app, path=path, method=method, headers=cookie() + SAME + WRITE)) == 200


async def test_the_gate_does_not_apply_to_other_users_or_keys():
    app, *_ = build(user(must_change_password=False))
    assert status(await call(app, headers=cookie() + SAME)) == 200
    assert status(await call(app, headers=[("Authorization", f"Bearer {KEY}")])) == 200


async def test_login_is_public_and_needs_no_credential():
    assert is_public("POST", "/auth/login") and not is_public("GET", "/auth/login")
    assert not is_public("POST", "/auth/logout") and not is_public("POST", "/auth/password")
    app, keys, sessions, inner = build()
    sent = await call(app, path="/auth/login", method="POST")
    assert status(sent) == 200 and keys.calls == [] and sessions.calls == []
    assert "principal" not in inner.seen[0].get("state", {})


async def test_no_identity_leaks_from_one_request_to_the_next():
    app, *_ = build()
    shared = {}
    for headers in (cookie() + SAME, []):
        scope = {"type": "http", "path": "/health", "method": "GET", "scheme": "http",
                 "client": ("127.0.0.1", 1), "headers": [(b"host", b"localhost:7070")], "state": shared}
        async def receive():
            return {"type": "http.request", "body": b""}
        async def send(_m):
            pass
        await app(scope, receive, send)
        assert "principal" not in shared


async def test_with_enforcement_off_nothing_changes():
    keys, sessions, inner = Fake(KEY, None), Fake(TOKEN, user()), Inner()
    app = AuthMiddleware(inner, authenticator=None, enforce=False, session_authenticator=sessions,
                         cookie_name=COOKIE_NAME)
    assert status(await call(app, headers=cookie("bogus"))) == 200
    assert inner.seen[0]["state"]["principal"].type == "local" and sessions.calls == []


async def test_the_cookie_name_may_be_looked_up_late():
    names = {"now": None}
    keys, sessions, inner = Fake(KEY, None), Fake(TOKEN, user()), Inner()
    app = AuthMiddleware(inner, authenticator=keys, enforce=True, authorize=lambda *_: True,
                         session_authenticator=sessions, cookie_name=lambda: names["now"])
    assert status(await call(app, headers=cookie() + SAME)) == 401       # no name yet: no cookie
    names["now"] = COOKIE_NAME                                           # the first user was made
    assert status(await call(app, headers=cookie() + SAME)) == 200
