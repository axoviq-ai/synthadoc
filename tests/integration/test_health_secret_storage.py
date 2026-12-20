# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""With sign-in on, a server that cannot use its secret folder answers /health as degraded.

Found on a real Linux host: a root-owned ``/state`` left a container "healthy" that refused every
request. The answer stays 200 (the CLI only asks whether something is listening); the Docker
health check reads the body.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from synthadoc.integration.http_server import create_app
from synthadoc.security import paths

BASE = "http://localhost:7070"


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    h = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(h))
    return h


def _enforce(wiki):
    config = wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")


def _break_secret_folder(monkeypatch):
    def refuse(*a, **k):
        raise paths.SecretPathError("cannot create it", "give it to the server's user")
    monkeypatch.setattr(paths, "secret_dir", refuse)


def _make_admin_key(wiki):
    from synthadoc.auth.admin_key import ensure_admin_key
    ensure_admin_key(wiki)


def test_healthy_when_the_secret_folder_works(tmp_wiki, home):
    _enforce(tmp_wiki)
    _make_admin_key(tmp_wiki)
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as client:
        reply = client.get("/health")
    assert reply.status_code == 200 and reply.json() == {"status": "ok"}


def test_degraded_when_sign_in_is_on_and_the_secret_folder_is_unusable(tmp_wiki, home, monkeypatch):
    _enforce(tmp_wiki)
    _make_admin_key(tmp_wiki)
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as client:
        _break_secret_folder(monkeypatch)
        reply = client.get("/health")
    assert reply.status_code == 200
    body = reply.json()
    assert body["status"] == "degraded" and "secret" in body["reason"].lower()
    assert str(tmp_wiki) not in reply.text and "give it to" not in reply.text   # no paths, no hint


def test_sign_in_off_never_looks_at_the_secret_folder(tmp_wiki, home, monkeypatch):
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as client:
        _break_secret_folder(monkeypatch)
        assert client.get("/health").json() == {"status": "ok"}


def test_degraded_until_restart_when_the_admin_key_was_not_loaded_at_start(tmp_wiki, home):
    """The folder is fixed while the server runs: sign-in storage works again, but the admin
    listener and its key are made only at start, so ``stop`` and ``status`` still fail."""
    _enforce(tmp_wiki)
    paths.ensure_wiki_id(tmp_wiki)                       # a wiki id, but no admin key was made
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as client:
        body = client.get("/health").json()
    assert body["status"] == "degraded" and "restart" in body["reason"].lower()
