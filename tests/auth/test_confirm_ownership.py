# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Only the principal that started a workflow run can confirm its steps; an administrator's
read of someone else's conversation is masked and recorded."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from synthadoc.agents.action_agent import ActionAgent
from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.core.orchestrator import Orchestrator
from synthadoc.integration.http_server import create_app

TOKEN = "sk-ant-api03-" + "A1b2C3d4E5" * 5


def _bearer(store, name, role):
    created = store.create_key(name, keys.scopes_for_role(role), role=role)
    return {"Authorization": "Bearer " + created.key}, f"api_key:{created.record.key_id}"


@pytest.fixture
def served(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    people = {n: _bearer(store, n, r) for n, r in
              (("a", "operator"), ("b", "operator"), ("root", "admin"))}
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        yield client, people


def _pending(client, run_id, owner):
    gate = asyncio.Event()
    client.app.state.confirm_registry[run_id] = gate
    client.app.state.confirm_result_registry[run_id] = False
    client.app.state.confirm_owner_registry[run_id] = owner
    return gate


@pytest.mark.parametrize("path,body", [
    ("/action/confirm", {"confirmed": True}),
    ("/action/confirm-scoped", {"confirmed": True, "mode": "full",
                                "included_block_ids": [], "page_body": None}),
])
def test_only_the_starting_principal_can_confirm(served, path, body):
    client, people = served
    (head_a, subject_a), (head_b, _), _ = people["a"], people["b"], people["root"]
    gate = _pending(client, "run-1", subject_a)
    # B holds the operate scope and even names A's session, but is not the owner.
    stranger = client.post(path, json={"session_id": "any", "run_id": "run-1", **body}, headers=head_b)
    unknown = client.post(path, json={"session_id": "any", "run_id": "nope", **body}, headers=head_b)
    assert stranger.status_code == unknown.status_code == 404
    assert stranger.json() == unknown.json()
    assert not gate.is_set()
    mine = client.post(path, json={"session_id": "any", "run_id": "run-1", **body}, headers=head_a)
    assert mine.status_code == 200 and gate.is_set()


def test_with_enforcement_off_a_run_owned_from_an_earlier_enforced_period_is_still_confirmable(tmp_wiki):
    """A pending run can be stamped with a real owner (e.g. "user:abc123") during a period
    when enforcement was briefly on. Turning enforcement back off must not strand it: the
    local caller is the only one who can possibly be confirming it, regardless of who owned
    it before."""
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        gate = asyncio.Event()
        client.app.state.confirm_registry["run-from-enforced-period"] = gate
        client.app.state.confirm_result_registry["run-from-enforced-period"] = False
        client.app.state.confirm_owner_registry["run-from-enforced-period"] = "user:107ed896ad71"
        response = client.post("/action/confirm", json={
            "session_id": "any", "run_id": "run-from-enforced-period", "confirmed": True,
        })
        assert response.status_code == 200 and gate.is_set()


def test_a_run_with_no_recorded_owner_is_not_confirmable_by_a_key(served):
    client, people = served
    head_a = people["a"][0]
    gate = asyncio.Event()
    client.app.state.confirm_registry["orphan"] = gate
    response = client.post("/action/confirm", headers=head_a,
                           json={"session_id": "s", "run_id": "orphan", "confirmed": True})
    assert response.status_code == 404 and not gate.is_set()


async def test_a_workflow_run_records_its_owner_and_forgets_it(tmp_path):
    from types import SimpleNamespace
    orch = SimpleNamespace(_confirm_owner_registry={}, _workflow_tasks={})
    agent = ActionAgent(MagicMock(), orch, tmp_path, scopes=frozenset({"operate"}),
                        owner="api_key:a")
    seen = []

    async def fake_loop(**kwargs):
        seen.append(dict(orch._confirm_owner_registry))
        return
        yield  # pragma: no cover

    with patch("synthadoc.agents.workflows._loop.run_tool_call_loop", new=fake_loop):
        _ = [e async for e in agent._run_orchestrate("fix stale pages")]
    assert seen and list(seen[0].values()) == ["api_key:a"]
    assert orch._confirm_owner_registry == {}


def test_the_owner_reaches_the_agent_that_runs_the_chat(served):
    client, people = served
    head_a, subject_a = people["a"]
    captured = {}

    async def fake_query(self, question, **kwargs):
        captured.update(kwargs)
        yield {"event": "done", "data": {"citations": [], "hints": [], "cacheable": False}}

    with patch.object(Orchestrator, "query_stream", new=fake_query):
        client.get("/query/stream", params={"q": "hi"}, headers=head_a)
    assert captured["owner"] == subject_a


def test_an_administrator_reads_a_masked_copy_and_the_read_is_recorded(served):
    client, people = served
    head_a, _ = people["a"]
    head_root, _ = people["root"]
    audit = client.app.state.orch._audit
    sid = client.post("/sessions", headers=head_a).json()["session_id"]
    asyncio.run(audit.append_message(sid, "user", f"my key is {TOKEN}"))
    with patch("synthadoc.integration.http_server.audit_admin_read") as recorded:
        admin_view = client.get(f"/sessions/{sid}/messages", headers=head_root).json()
        owner_view = client.get(f"/sessions/{sid}/messages", headers=head_a).json()
    assert TOKEN not in admin_view[0]["content"] and "[REDACTED]" in admin_view[0]["content"]
    assert TOKEN in owner_view[0]["content"]
    recorded.assert_called_once()
    assert recorded.call_args.args[1] == sid
