# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""One app, two listeners: the admin one takes only the local admin key, the public one never does."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth.admin_key import ensure_admin_key
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app
from synthadoc.integration.listeners import ListenerMark

GOOD = "correct horse battery staple"
PUBLIC = "http://localhost:7070"
ADMIN = "http://127.0.0.1:17070"
LOOPBACK = ("127.0.0.1", 50000)


def _enforce(wiki, extra=""):
    config = wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + f"\n[auth]\nenforce = true\n{extra}")


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    for name in ("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "SYNTHADOC_SECRET_AUTH_ADMIN_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def setup(tmp_wiki, home):
    _enforce(tmp_wiki)
    store = AuthStore.open(tmp_wiki)
    store.create_user("alice", "operator", GOOD, rules="length")
    api_key = store.create_key("ci", ("read", "write", "operate", "admin"), role="admin").key
    admin_key = ensure_admin_key(tmp_wiki).secret.reveal().decode()
    return tmp_wiki, api_key, admin_key


def _client(wiki, listener, *, base=None, client=LOOPBACK, bind_host=None):
    app = create_app(wiki_root=wiki, bind_host=bind_host)
    wrapped = ListenerMark(app, listener)
    default = ADMIN if listener == "admin" else PUBLIC
    return TestClient(wrapped, base_url=base or default, client=client)


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


def test_the_admin_key_works_on_the_admin_listener_and_names_the_local_admin(setup):
    wiki, _, admin_key = setup
    with _client(wiki, "admin") as client:
        assert client.get("/status", headers=_bearer(admin_key)).status_code == 200
        assert client.get("/auth/me", headers=_bearer(admin_key)).json()["type"] == "local_admin"


def test_the_admin_key_is_unknown_on_the_public_listener(setup):
    wiki, _, admin_key = setup
    with _client(wiki, "public") as client:
        assert client.get("/status", headers=_bearer(admin_key)).status_code == 401


def test_an_api_key_a_cookie_and_login_are_not_accepted_on_the_admin_listener(setup):
    wiki, api_key, _ = setup
    with _client(wiki, "public") as public:
        signed = public.post("/auth/login", json={"username": "alice", "password": GOOD})
        assert signed.status_code == 200
        cookie = signed.headers["set-cookie"].split(";", 1)[0]
    with _client(wiki, "admin") as admin:
        assert admin.get("/status", headers=_bearer(api_key)).status_code == 401
        assert admin.get("/status", headers={"Cookie": cookie, "Sec-Fetch-Site": "same-origin"}).status_code == 401
        assert admin.post("/auth/login", json={"username": "alice", "password": GOOD}).status_code == 404


def test_mcp_is_not_served_on_the_admin_listener(setup):
    wiki, _, admin_key = setup
    with _client(wiki, "admin") as admin:
        assert admin.get("/mcp/sse", headers=_bearer(admin_key)).status_code == 404


@pytest.mark.parametrize("forged", [
    {"headers": {"X-Listener": "admin"}}, {"headers": {"listener": "admin"}},
    {"params": {"listener": "admin"}}, {"json": {"state": {"listener": "admin"}}},
])
def test_a_client_cannot_make_a_public_request_an_admin_one(setup, forged):
    wiki, _, admin_key = setup
    with _client(wiki, "public") as client:
        extra = dict(forged)
        extra.setdefault("headers", {})
        extra["headers"] = {**extra["headers"], **_bearer(admin_key)}
        method = client.post if "json" in extra else client.get
        path = "/status" if method is client.get else "/query"
        assert method(path, **extra).status_code in (401, 403)


def test_the_mark_overwrites_a_value_already_on_the_scope():
    seen = {}

    async def app(scope, receive, send):
        seen.update(scope["state"])

    import asyncio
    scope = {"type": "http", "path": "/x", "method": "GET", "state": {"listener": "admin"}}
    asyncio.run(ListenerMark(app, "public")(scope, None, None))
    assert seen["listener"] == "public"


def test_a_non_loopback_host_is_refused_on_the_admin_listener_even_with_a_wide_public_bind(setup):
    wiki, _, admin_key = setup
    with _client(wiki, "admin", bind_host="0.0.0.0", base="http://wiki.example.org:17070") as client:
        assert client.get("/status", headers=_bearer(admin_key)).status_code == 403
    with _client(wiki, "admin", bind_host="0.0.0.0") as client:           # 127.0.0.1 is fine
        assert client.get("/status", headers=_bearer(admin_key)).status_code == 200
    with _client(wiki, "public", bind_host="0.0.0.0", base="http://wiki.example.org:7070") as client:
        assert client.get("/health").status_code == 200                    # the public rule is unchanged


def test_without_a_key_on_disk_the_admin_listener_refuses_everything_and_public_still_works(tmp_wiki, home):
    _enforce(tmp_wiki)
    store = AuthStore.open(tmp_wiki)
    api_key = store.create_key("ci", ("read",), role="viewer").key
    with _client(tmp_wiki, "admin") as admin:
        assert admin.get("/status", headers=_bearer(api_key)).status_code == 401
        assert admin.get("/status", headers=_bearer("sda_" + "A" * 43)).status_code == 401
    with _client(tmp_wiki, "public") as public:
        assert public.get("/status", headers=_bearer(api_key)).status_code == 200


def test_enforcement_off_ignores_the_admin_key_and_serves_both_listeners_as_before(tmp_wiki, home):
    for listener in ("public", "admin"):
        with _client(tmp_wiki, listener) as client:
            assert client.get("/status").status_code == 200


def test_the_not_found_body_on_the_admin_listener_is_not_nested(setup):
    wiki, _, admin_key = setup
    with _client(wiki, "admin") as admin:
        response = admin.get("/mcp/sse", headers=_bearer(admin_key))
    assert response.status_code == 404 and response.json() == {"detail": "Not Found"}


def test_the_admin_listener_does_not_answer_to_proxy_names_only_this_machines(setup):
    wiki, _, admin_key = setup
    config = wiki / ".synthadoc" / "config.toml"
    config.write_text(config.read_text() + '\n[server]\nallowed_hosts = ["wiki.example.com"]\n')
    with _client(wiki, "admin", base="http://wiki.example.com:17070") as admin:
        assert admin.get("/status", headers=_bearer(admin_key)).status_code == 403
    with _client(wiki, "public", base="http://wiki.example.com:7070") as public:
        assert public.get("/health").status_code == 200                   # the public rule keeps it
