# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``create_app`` with ``[auth] enforce`` on and off."""
from __future__ import annotations

import re

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from starlette.routing import Mount

from synthadoc.auth.middleware import AuthMiddleware, is_public
from synthadoc.auth.store import AuthStore
from synthadoc.integration.request_guard import RequestGuard
from synthadoc.security.headers import SecurityHeadersMiddleware
from synthadoc.integration.http_server import ContentSizeLimitMiddleware, create_app

# MCP rejects any other Host on its own; keep it from answering in place of authentication.
BASE = "http://localhost:7070"


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    # Outside the wiki: tmp_wiki is tmp_path itself, and a secret home inside it is refused.
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home


def _enforce(wiki, value=True):
    config = wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + f"\n[auth]\nenforce = {'true' if value else 'false'}\n")


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def enforced(tmp_wiki, home):
    _enforce(tmp_wiki)
    store = AuthStore.open(tmp_wiki)
    key = store.create_key("ci", ("read",), role="viewer").key
    return tmp_wiki, store, key


def _client(wiki, **kwargs):
    return TestClient(create_app(wiki_root=wiki, **kwargs), base_url=BASE)


def _routes(app):
    """(method, concrete path) for every route and mount."""
    found = []
    for route in app.routes:
        if isinstance(route, Mount):
            subpaths = ("/sse", "/messages/") if route.path == "/mcp" else ("/x",)
            found += [("GET", route.path + sub) for sub in subpaths]
            found += [("POST", route.path + sub) for sub in subpaths]
            continue
        path = re.sub(r"\{[^}]+\}", "x", route.path)
        found += [(m, path) for m in sorted(route.methods or {"GET"})]
    return found


def test_every_route_needs_a_key(enforced):
    wiki, _, _ = enforced
    app = create_app(wiki_root=wiki)
    routes = _routes(app)
    assert ("POST", "/shutdown") in routes and ("GET", "/mcp/sse") in routes
    assert ("GET", "/docs") in routes
    with TestClient(app, base_url=BASE) as client:
        for method, path in routes:
            if is_public(method, path):
                continue
            response = client.request(method, path)
            assert response.status_code == 401, f"{method} {path} -> {response.status_code}"
        assert client.get("/no-such-route").status_code == 401
        assert client.get("/status/").status_code == 401      # before the slash redirect


def test_health_stays_public_and_says_nothing_else(enforced):
    from synthadoc.auth.admin_key import ensure_admin_key
    ensure_admin_key(enforced[0])           # `serve` makes the key before the app starts
    with _client(enforced[0]) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.content == b'{"status":"ok"}'


@pytest.mark.parametrize("path", ["/app%2f..%2fstatus", "/app/%2e%2e/status"])
def test_traversal_through_the_public_prefix_reaches_nothing(enforced, path):
    with _client(enforced[0]) as client:
        response = client.get(path)
    assert '"pages"' not in response.text and str(enforced[0]) not in response.text


def test_middleware_order(enforced):
    app = create_app(wiki_root=enforced[0])
    # Starlette lists the outermost first.
    # The security headers are outermost so that a refusal from any layer carries them too.
    assert [m.cls for m in app.user_middleware] == [
        SecurityHeadersMiddleware, CORSMiddleware, RequestGuard, AuthMiddleware,
        ContentSizeLimitMiddleware]
    auth = next(m for m in app.user_middleware if m.cls is AuthMiddleware)
    from synthadoc.auth.authenticator import SessionAuthenticator
    assert isinstance(auth.kwargs["session_authenticator"], SessionAuthenticator)
    assert callable(auth.kwargs["cookie_name"])


def test_preflight_needs_no_key_and_401_carries_cors_headers(enforced):
    origin = {"Origin": "app://obsidian.md"}
    with _client(enforced[0]) as client:
        preflight = client.options("/status", headers={
            **origin, "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization"})
        refused = client.get("/status", headers=origin)
    assert preflight.status_code == 200
    assert "authorization" in preflight.headers["access-control-allow-headers"].lower()
    assert refused.status_code == 401
    assert refused.headers["access-control-allow-origin"] == "app://obsidian.md"


def test_unauthenticated_oversized_body_is_refused_before_it_is_read(enforced):
    with _client(enforced[0], max_body_bytes=100) as client:
        response = client.post("/jobs/ingest", content=b"x" * 1000)
    assert response.status_code == 401


def test_key_lifecycle_against_a_running_app(enforced):
    wiki, store, key = enforced
    with _client(wiki) as client:
        assert client.get("/status", headers=_bearer(key)).status_code == 200
        store.revoke_key("ci")
        assert client.get("/status", headers=_bearer(key)).status_code == 401
        new = store.create_key("ci2", ("read",)).key
        assert client.get("/status", headers=_bearer(new)).status_code == 200


def test_the_same_app_can_be_started_again(enforced):
    wiki, _, key = enforced
    app = create_app(wiki_root=wiki, enable_mcp=False)
    for _ in range(2):
        with TestClient(app, base_url=BASE) as client:
            assert client.get("/status", headers=_bearer(key)).status_code == 200


def test_unusable_secret_storage_is_503(enforced, monkeypatch):
    wiki, _, key = enforced
    with _client(wiki) as client:
        monkeypatch.setenv("SYNTHADOC_HOME", str(wiki / "inside-the-wiki"))
        response = client.get("/status", headers=_bearer(key))
    # The new home holds no keys (401) or is refused (503); it is never accepted.
    assert response.status_code in (401, 503)


def test_enforce_on_without_any_key_refuses_and_creates_nothing(tmp_wiki, home):
    _enforce(tmp_wiki)
    with _client(tmp_wiki) as client:
        assert client.get("/status", headers=_bearer("sd_" + "a" * 12 + "_" + "b" * 64)
                          ).status_code == 401
    assert not (home / "auth").exists()


@pytest.mark.parametrize("configured", [None, False])
def test_enforce_off_changes_nothing(tmp_wiki, home, configured):
    if configured is not None:
        _enforce(tmp_wiki, configured)
    with _client(tmp_wiki) as client:
        assert client.get("/status").status_code == 200
        assert client.get("/status", headers=_bearer("garbage")).status_code == 200
    assert not (home / "auth").exists()
    assert not (tmp_wiki / ".synthadoc" / "wiki_id").exists()
