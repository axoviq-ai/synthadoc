# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The admin listener proves it holds the admin key; the CLI checks that before sending it."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import admin_key
from synthadoc.auth.admin_key import ensure_admin_key
from synthadoc.cli import _credentials
from synthadoc.integration.http_server import create_app
from synthadoc.integration.listeners import ListenerMark

ADMIN = "http://127.0.0.1:17070"
PUBLIC = "http://localhost:7070"
LOOPBACK = ("127.0.0.1", 50000)
CHALLENGE = "cd" * 32


@pytest.fixture
def served(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    for name in ("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "SYNTHADOC_SECRET_AUTH_ADMIN_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    key = ensure_admin_key(tmp_wiki).secret.reveal().decode()
    app = create_app(wiki_root=tmp_wiki)
    with TestClient(ListenerMark(app, "admin"), base_url=ADMIN, client=LOOPBACK) as admin, \
            TestClient(ListenerMark(app, "public"), base_url=PUBLIC, client=LOOPBACK) as public:
        yield admin, public, key


def test_the_admin_listener_answers_a_challenge_with_a_proof_that_verifies(served):
    admin, _public, key = served
    body = admin.get("/health", params={"challenge": CHALLENGE}).json()
    assert body["status"] == "ok" and body["proof"] == admin_key.proof(key, CHALLENGE)


def test_health_without_a_challenge_is_unchanged(served):
    admin, public, _key = served
    assert admin.get("/health").json() == {"status": "ok"}
    assert public.get("/health").json() == {"status": "ok"}


def test_the_public_listener_never_gives_a_proof(served):
    _admin, public, _key = served
    assert "proof" not in public.get("/health", params={"challenge": CHALLENGE}).json()


@pytest.mark.parametrize("challenge", ["", "xyz", "AB" * 32, "ab" * 31, "ab" * 33])
def test_a_malformed_challenge_gets_no_proof(served, challenge):
    admin, _public, _key = served
    assert "proof" not in admin.get("/health", params={"challenge": challenge}).json()


def test_the_cli_check_accepts_this_server_and_rejects_a_server_without_the_key(served, monkeypatch):
    admin, _public, key = served
    monkeypatch.setattr(_credentials, "_http_get",
                        lambda url, params, timeout: admin.get("/health", params=params))
    assert _credentials.server_proves_key(ADMIN, key) is True
    assert _credentials.server_proves_key(ADMIN, admin_key.generate_admin_key()) is False
