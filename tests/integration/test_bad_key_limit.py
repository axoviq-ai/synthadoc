# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Repeated wrong keys from one address are refused with 429 before any lookup."""
from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth.admin_key import ensure_admin_key
from synthadoc.auth.authenticator import ApiKeyAuthenticator
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app
from synthadoc.integration.listeners import ListenerMark

PUBLIC = "http://localhost:7070"
ADMIN = "http://127.0.0.1:17070"
LOOPBACK = ("127.0.0.1", 50000)
FAR = ("203.0.113.9", 50000)
WRONG = "sd_000000000000_" + "0" * 64


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    for name in ("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "SYNTHADOC_SECRET_AUTH_ADMIN_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    return home


def _configure(wiki, server=""):
    config = wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + "\n[auth]\nenforce = true\n" + server)


@pytest.fixture
def setup(tmp_wiki, home):
    _configure(tmp_wiki, '\n[server]\nallowed_hosts = ["wiki.example.com"]\n')
    store = AuthStore.open(tmp_wiki)
    key = store.create_key("ci", ("read",), role="viewer").key
    admin = ensure_admin_key(tmp_wiki).secret.reveal().decode()
    return tmp_wiki, key, admin


@pytest.fixture
def lookups(monkeypatch):
    """Counts the credentials the key authenticator is asked about."""
    seen = []
    original = ApiKeyAuthenticator.authenticate

    async def counting(self, credential, client_ip):
        seen.append(credential)
        return await original(self, credential, client_ip)

    monkeypatch.setattr(ApiKeyAuthenticator, "authenticate", counting)
    return seen


def _clients(wiki, peer, host_public=PUBLIC):
    app = create_app(wiki_root=wiki)
    return (TestClient(ListenerMark(app, "public"), base_url=host_public, client=peer),
            TestClient(ListenerMark(app, "admin"), base_url=ADMIN, client=peer))


def _fail(client, times):
    for n in range(times):
        r = client.get("/status", headers=_bearer(WRONG))
        assert r.status_code == 401, (n, r.status_code)


def test_the_22nd_wrong_key_is_refused_before_any_lookup(setup, lookups):
    wiki, _, _ = setup
    public, _ = _clients(wiki, FAR)
    with public:
        for _ in range(21):
            assert public.get("/status", headers=_bearer(WRONG)).status_code == 401
        before = len(lookups)
        refused = public.get("/status", headers=_bearer(WRONG))
        assert refused.status_code == 429 and int(refused.headers["retry-after"]) >= 1
        assert len(lookups) == before                      # the authenticator was not asked


def test_a_valid_key_from_a_throttled_address_is_refused_too(setup):
    wiki, key, _ = setup
    public, _ = _clients(wiki, FAR)
    with public:
        _fail(public, 21)
        assert public.get("/status", headers=_bearer(key)).status_code == 429


def test_requests_without_a_credential_do_not_count(setup):
    wiki, key, _ = setup
    public, _ = _clients(wiki, FAR)
    with public:
        for _ in range(40):
            assert public.get("/status").status_code == 401
        assert public.get("/status", headers=_bearer(key)).status_code == 200


def test_public_paths_are_still_served_from_a_throttled_address(setup):
    wiki, _, _ = setup
    public, _ = _clients(wiki, FAR)
    with public:
        _fail(public, 21)
        assert public.get("/health").status_code == 200


def test_a_plain_loopback_peer_is_never_limited(setup, lookups):
    wiki, key, _ = setup
    public, _ = _clients(wiki, LOOPBACK)
    with public:
        _fail(public, 40)
        assert public.get("/status", headers=_bearer(key)).status_code == 200


def test_a_same_host_proxy_counts_the_last_forwarded_entry_and_a_spoofed_first_changes_nothing(setup):
    wiki, key, _ = setup
    public, _ = _clients(wiki, LOOPBACK, host_public="http://wiki.example.com")
    with public:
        for n in range(21):
            r = public.get("/status", headers={**_bearer(WRONG),
                                               "X-Forwarded-For": f"10.9.8.{n}, 198.51.100.7"})
            assert r.status_code == 401
        evaded = public.get("/status", headers={**_bearer(WRONG),
                                                "X-Forwarded-For": "10.9.8.99, 198.51.100.7"})
        assert evaded.status_code == 429                    # fresh fake first entries do not help
        other = public.get("/status", headers={**_bearer(key),
                                               "X-Forwarded-For": "1.2.3.4, 203.0.113.50"})
        assert other.status_code == 200                     # another real client is unaffected


def test_forwarded_headers_from_a_far_peer_are_ignored(setup):
    wiki, _, _ = setup
    public, _ = _clients(wiki, FAR)
    with public:
        for n in range(21):
            r = public.get("/status", headers={**_bearer(WRONG), "X-Forwarded-For": f"10.0.0.{n}"})
            assert r.status_code == 401
        r = public.get("/status", headers={**_bearer(WRONG), "X-Forwarded-For": "10.0.0.250"})
        assert r.status_code == 429


def test_a_flood_on_the_public_listener_never_refuses_the_admin_listener(setup):
    wiki, _, admin = setup
    public, admin_client = _clients(wiki, FAR)
    with public, admin_client:
        _fail(public, 21)
        assert public.get("/status", headers=_bearer(WRONG)).status_code == 429
        assert admin_client.get("/status", headers=_bearer(admin)).status_code == 200


def test_admin_listener_failures_do_not_count(setup):
    wiki, key, _ = setup
    public, admin_client = _clients(wiki, FAR)
    with public, admin_client:
        for _ in range(40):
            assert admin_client.get("/status", headers=_bearer(WRONG)).status_code == 401
        assert public.get("/status", headers=_bearer(key)).status_code == 200


def test_proxy_headers_with_an_unlisted_host_are_noticed_once_and_not_limited(setup, caplog):
    wiki, key, _ = setup
    caplog.set_level(logging.INFO)
    public, _ = _clients(wiki, LOOPBACK)               # Host: localhost, not listed
    with public:
        for n in range(25):
            r = public.get("/status", headers={**_bearer(WRONG), "X-Forwarded-For": "198.51.100.7"})
            assert r.status_code == 401                    # treated as direct local: unlimited
    notices = [m for m in caplog.messages if "allowed_hosts" in m]
    assert len(notices) == 1 and "[server] allowed_hosts" in notices[0]


@pytest.mark.parametrize("headers", [
    {"X-Forwarded-Proto": "https"},                       # no forwarded address at all
    {"Forwarded": "for=198.51.100.7"},                    # only the RFC 7239 header
    {"X-Forwarded-For": "1.1.1.1, not-an-address"},       # unusable last entry
])
def test_a_listed_host_without_a_usable_forwarded_address_is_noticed(setup, caplog, headers):
    wiki, _, _ = setup
    caplog.set_level(logging.INFO)
    public, _ = _clients(wiki, LOOPBACK, host_public="http://wiki.example.com")
    with public:
        for _ in range(3):
            assert public.get("/status", headers={**_bearer(WRONG), **headers}).status_code == 401
    notices = [m for m in caplog.messages if "allowed_hosts" in m]
    assert len(notices) == 1


def test_a_usable_forwarded_address_gives_no_notice(setup, caplog):
    wiki, _, _ = setup
    caplog.set_level(logging.INFO)
    public, _ = _clients(wiki, LOOPBACK, host_public="http://wiki.example.com")
    with public:
        public.get("/status", headers={**_bearer(WRONG), "X-Forwarded-For": "198.51.100.7"})
    assert not [m for m in caplog.messages if "allowed_hosts" in m]
