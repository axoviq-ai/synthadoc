# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""--force on an ingest needs the ``operate`` scope.

Forcing skips the duplicate check and the cache, and it publishes directly instead of
staging. Publishing directly is what ``operate`` is for, so a forced ingest takes it too."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app


def _bearer(store, name, role):
    return {"Authorization": "Bearer " + store.create_key(
        name, keys.scopes_for_role(role), role=role).key}


@pytest.fixture
def client_and_keys(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    heads = {r: _bearer(store, r, r) for r in ("contributor", "operator", "admin")}
    with TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        yield client, heads


def _ingest(client, headers, **extra):
    return client.post("/jobs/ingest", json={"source": "https://example.com/doc", **extra},
                       headers=headers)


def test_a_contributor_cannot_force_an_ingest(client_and_keys):
    client, heads = client_and_keys
    resp = _ingest(client, heads["contributor"], force=True)
    assert resp.status_code == 403
    assert "operate" in resp.json()["detail"]
    assert client.get("/jobs", headers=heads["operator"]).json() == []   # nothing was queued


def test_a_contributor_can_still_ingest_without_force(client_and_keys):
    client, heads = client_and_keys
    assert _ingest(client, heads["contributor"]).status_code == 200
    assert _ingest(client, heads["contributor"], force=False).status_code == 200


@pytest.mark.parametrize("role", ["operator", "admin"])
def test_an_operator_or_admin_can_force_an_ingest(client_and_keys, role):
    client, heads = client_and_keys
    assert _ingest(client, heads[role], force=True).status_code == 200


def test_enforcement_off_leaves_force_alone(tmp_wiki):
    with TestClient(create_app(wiki_root=tmp_wiki)) as client:
        assert client.post("/jobs/ingest", json={"source": "https://example.com/doc",
                                                 "force": True}).status_code == 200
