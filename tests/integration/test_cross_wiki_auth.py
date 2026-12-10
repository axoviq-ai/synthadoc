# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Two real apps with enforcement on: the coordinator reaches its peer with a linked key."""
from __future__ import annotations

import asyncio
import sqlite3
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import keys, peers
from synthadoc.auth.store import AuthStore
from synthadoc.integration import http_server
from synthadoc.integration.http_server import create_app
from synthadoc.security import paths

_REAL_CLIENT = httpx.AsyncClient


class ToApps(httpx.AsyncBaseTransport):
    """Send a request for ``127.0.0.1:<port>`` to the ASGI app registered for that port."""

    def __init__(self, apps):
        self._transports = {port: httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
                            for port, app in apps.items()}

    async def handle_async_request(self, request):
        transport = self._transports.get(request.url.port)
        if transport is None:
            raise httpx.ConnectError("nothing listens there", request=request)
        return await transport.handle_async_request(request)


def skeleton(root):
    for sub in ("wiki", "raw_sources", "hooks", "skills", ".synthadoc/logs"):
        (root / sub).mkdir(parents=True)
    for db in ("jobs.db", "cache.db", "audit.db", "embeddings.db"):
        with sqlite3.connect(root / ".synthadoc" / db):
            pass
    (root / ".synthadoc" / "config.toml").write_text("[auth]\nenforce = true\n")
    return root


@pytest.fixture
def pair(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    coord = skeleton(tmp_path_factory.mktemp("c") / "coord")
    peer = skeleton(tmp_path_factory.mktemp("p") / "peerwiki")
    registry = {"coord": {"path": str(coord), "port": 7070},
                "peerwiki": {"path": str(peer), "port": 7071}}
    resp = MagicMock(text="ok", total_tokens=1, input_tokens=1, output_tokens=1)
    provider = MagicMock(complete=AsyncMock(return_value=resp))
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         patch("synthadoc.providers.make_provider", return_value=provider), \
         patch("synthadoc.cli._wiki.read_registry_all", lambda: registry), \
         TestClient(create_app(wiki_root=peer), base_url="http://127.0.0.1:7071") as peer_client, \
         TestClient(create_app(wiki_root=coord), base_url="http://127.0.0.1:7070") as coord_client:
        apps = {7071: peer_client.app, 7070: coord_client.app}
        viewer = {"Authorization": "Bearer " + AuthStore.open(coord).create_key(
            "viewer", keys.scopes_for_role("viewer"), role="viewer").key}
        with patch("httpx.AsyncClient", lambda **kw: _REAL_CLIENT(transport=ToApps(apps), **kw)):
            yield coord_client, viewer, coord, peer, registry


def ask(client, headers):
    res = client.post("/cross-wiki/query", json={"question": "what is in the wikis?"}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def test_a_linked_peer_and_the_own_wiki_both_answer_with_enforcement_on(pair):
    client, viewer, coord, peer, _ = pair
    peers.link(coord, peer)
    body = ask(client, viewer)
    assert sorted(body["cross_wiki_searched"]) == ["coord", "peerwiki"]
    assert body["cross_wiki_offline"] == [] and body["routing_warning"] == ""


def test_an_unlinked_peer_is_not_linked_not_offline_and_the_own_wiki_still_answers(pair):
    client, viewer, coord, peer, _ = pair
    peers.link(coord, peer)
    peers.unlink(coord, peer)
    body = ask(client, viewer)
    assert body["cross_wiki_offline"] == []
    assert "peerwiki: not linked" in body["routing_warning"]
    assert "coord" in body["cross_wiki_searched"]


def test_a_revoked_key_is_refused_not_offline(pair):
    client, viewer, coord, peer, _ = pair
    result = peers.link(coord, peer)
    AuthStore.open(peer, create=False).revoke_key(result.key_id)
    body = ask(client, viewer)
    assert body["cross_wiki_offline"] == []
    assert "peerwiki: the peer refused" in body["routing_warning"]


def test_an_unlinked_or_refused_peer_contributes_minus_one_to_the_epochs(pair):
    _client, _viewer, coord, peer, registry = pair

    def epochs(headers):
        return asyncio.run(http_server._cw_fetch_peer_epochs(registry, "coord", 5, headers=headers))

    assert epochs({})["peerwiki"] == -1                              # not linked
    result = peers.link(coord, peer)
    head = peers.peer_headers(coord, registry, "coord", allow_plain_http=False)
    assert epochs(head)["peerwiki"] >= 0 and epochs(head)["coord"] == 5
    AuthStore.open(peer, create=False).revoke_key(result.key_id)
    assert epochs(head)["peerwiki"] == -1                            # refused
