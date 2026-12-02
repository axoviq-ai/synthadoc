# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Every route that takes a session id checks the owner. A new route that takes one fails
here until it is added to the list and shown to refuse a foreign principal."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.core.orchestrator import Orchestrator
from synthadoc.integration.http_server import create_app

# (method, path) -> how to call it for session ``s`` / run ``r``
PROBES = {
    ("GET", "/sessions/{session_id}/messages"): lambda c, h, s, r: c.get(f"/sessions/{s}/messages", headers=h),
    ("GET", "/query/stream"): lambda c, h, s, r: c.get("/query/stream", params={"q": "hi", "session_id": s}, headers=h),
    ("GET", "/cross-wiki/query/stream"): lambda c, h, s, r: c.get(
        "/cross-wiki/query/stream", params={"q": "hi", "session_id": s}, headers=h),
    ("POST", "/action/confirm"): lambda c, h, s, r: c.post(
        "/action/confirm", json={"session_id": s, "run_id": r, "confirmed": True}, headers=h),
    ("POST", "/action/confirm-scoped"): lambda c, h, s, r: c.post(
        "/action/confirm-scoped", headers=h, json={"session_id": s, "run_id": r, "confirmed": True,
                                                  "mode": "full", "included_block_ids": [],
                                                  "page_body": None}),
}


def _takes_a_session_id(route: APIRoute) -> bool:
    if "{session_id}" in route.path:
        return True
    names = {p.name for p in route.dependant.query_params}
    names |= {f.name for f in route.dependant.body_params}
    if "session_id" in names:
        return True
    body = getattr(route, "body_field", None)
    model = getattr(getattr(body, "field_info", None), "annotation", None) or getattr(body, "type_", None)
    return "session_id" in getattr(model, "model_fields", {})


async def _done_stream(self, question, **kwargs):
    yield {"event": "done", "data": {"citations": [], "hints": [], "cacheable": False}}


@pytest.fixture
def app_and_client(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    heads = {n: {"Authorization": "Bearer " + store.create_key(
        n, keys.scopes_for_role("operator"), role="operator").key} for n in ("a", "b")}
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         patch.object(Orchestrator, "query_stream", new=_done_stream), \
         TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        yield client, heads


def test_the_routes_that_take_a_session_id_are_exactly_the_checked_ones(app_and_client):
    client, _ = app_and_client
    found = {(m, r.path) for r in client.app.routes if isinstance(r, APIRoute)
             and _takes_a_session_id(r) for m in r.methods if m not in ("HEAD", "OPTIONS")}
    assert found == set(PROBES), "a route takes a session id but is not covered here"


@pytest.mark.parametrize("route", sorted(PROBES))
def test_every_such_route_refuses_a_foreign_principal(app_and_client, route):
    client, heads = app_and_client
    session_id = client.post("/sessions", headers=heads["a"]).json()["session_id"]
    asyncio.run(client.app.state.orch._audit.append_message(session_id, "user", "mine"))
    run_id = "run-guard"
    client.app.state.confirm_registry[run_id] = asyncio.Event()
    client.app.state.confirm_owner_registry[run_id] = asyncio.run(
        client.app.state.orch._audit.get_session_owner(session_id))[1]
    foreign = PROBES[route](client, heads["b"], session_id, run_id)
    assert foreign.status_code == 404, (route, foreign.status_code, foreign.text)
    assert not client.app.state.confirm_registry[run_id].is_set()
    if route[1] == "/cross-wiki/query/stream":
        return  # the owner's own call would need a real provider; refusal is what is guarded here
    own = PROBES[route](client, heads["a"], session_id, run_id)
    assert own.status_code == 200, (route, own.status_code, own.text)
