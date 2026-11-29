# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Asking in chat must not do what the caller's key could not do directly."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from synthadoc.agents.action_agent import READ_ONLY_ACTIONS, ActionAgent
from synthadoc.agents.query_agent import QueryAgent
from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.core.orchestrator import Orchestrator
from synthadoc.integration.http_server import create_app

CHANGING = ["lint", "ingest", "scaffold", "schedule_add", "schedule_list", "schedule_history",
            "lifecycle_activate", "lifecycle_archive", "lifecycle_restore", "orchestrate",
            "an_action_added_later"]


def _agent(tmp_path, **kwargs):
    orch = MagicMock()
    orch.lint = AsyncMock(return_value="job-1")
    orch.ingest = AsyncMock(return_value="job-2")
    orch.queue.list_jobs = AsyncMock(return_value=[])
    orch._queue.enqueue = AsyncMock(return_value="job-3")
    return ActionAgent(MagicMock(), orch, tmp_path, **kwargs), orch


def _untouched(orch):
    orch.lint.assert_not_called()
    orch.ingest.assert_not_called()
    orch._queue.enqueue.assert_not_called()


def test_the_read_only_list_is_exactly_the_decided_four():
    assert READ_ONLY_ACTIONS == {"lint_report", "wiki_status", "job_list", "job_status"}


@pytest.mark.parametrize("action", CHANGING)
async def test_an_agent_not_told_otherwise_runs_nothing(tmp_path, action):
    agent, orch = _agent(tmp_path)
    with patch.object(ActionAgent, "_perform", new=AsyncMock()) as perform:
        result = await agent._dispatch(action, {"source": "x"})
    perform.assert_not_called()
    assert "not permitted" in result.message.lower()
    _untouched(orch)


@pytest.mark.parametrize("action", sorted(READ_ONLY_ACTIONS))
async def test_read_only_actions_need_no_permission(tmp_path, action):
    agent, _ = _agent(tmp_path)
    with patch.object(ActionAgent, "_perform", new=AsyncMock()) as perform:
        perform.return_value = MagicMock(message="ok")
        await agent._dispatch(action, {})
    perform.assert_awaited_once()


@pytest.mark.parametrize("question", [
    "Re-ingest the alan-turing page", "re-ingest stale pages", "fix my stale pages",
    "run the contradiction resolver", "resolve the contradictions",
])
async def test_streaming_and_fast_paths_run_nothing(tmp_path, question):
    agent, orch = _agent(tmp_path)
    with patch.object(ActionAgent, "_extract",
                      new=AsyncMock(return_value={"action": "orchestrate", "params": {}})), \
         patch("synthadoc.agents.workflows._loop.run_tool_call_loop") as loop:
        events = [e async for e in agent.run_gen(question)]
    loop.assert_not_called()
    _untouched(orch)
    text = " ".join(str(e["data"].get("text", "")) for e in events)
    assert "not permitted" in text.lower()
    assert events[-1]["event"] == "done" and events[-1]["data"]["gap"] is False


async def test_job_output_hides_server_paths_unless_allowed(tmp_path):
    path = str(tmp_path / "raw_sources" / "a.txt")
    for shows, expected in [(False, "raw_sources/a.txt"), (True, path)]:
        agent, _ = _agent(tmp_path, show_server_paths=shows)
        with patch.object(ActionAgent, "_perform", new=AsyncMock()) as perform:
            perform.return_value = MagicMock(message=f"| error | missing {path} |")
            result = await agent._dispatch("job_list", {})
        assert expected in result.message
        assert shows or str(tmp_path) not in result.message


def test_query_agent_and_orchestrator_default_to_no_actions():
    import inspect
    for fn in (ActionAgent.__init__, QueryAgent.__init__, Orchestrator.query,
               Orchestrator.query_stream):
        params = inspect.signature(fn).parameters
        assert params["allow_actions"].default is False, fn.__qualname__
        assert params["show_server_paths"].default is False, fn.__qualname__


# ------------------------------------------------------------------- over HTTP

@pytest.fixture
def served(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    made = {r: {"Authorization": "Bearer " + store.create_key(
        r, keys.scopes_for_role(r), role=r).key} for r in ("viewer", "operator")}
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         patch.object(ActionAgent, "_extract",
                      new=AsyncMock(return_value={"action": "lint", "params": {}})), \
         patch.object(Orchestrator, "lint", new=AsyncMock(return_value="job-9")) as lint, \
         TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        yield client, made, lint


def _ask(client, how, headers, question="run lint"):
    if how == "get":
        return client.get("/query", params={"q": question}, headers=headers)
    if how == "post":
        return client.post("/query", json={"question": question}, headers=headers)
    return client.get("/query/stream", params={"q": question}, headers=headers)


@pytest.mark.parametrize("how", ["get", "post", "stream"])
@pytest.mark.parametrize("question", ["run lint", "please run a full lint check",
                                      "can you run lint with auto-resolve"])
def test_a_viewer_cannot_act_by_asking_and_an_operator_can(served, how, question):
    client, made, lint = served
    refused = _ask(client, how, made["viewer"], question)
    assert refused.status_code == 200 and "not permitted" in refused.text.lower()
    lint.assert_not_called()
    done = _ask(client, how, made["operator"], question)
    assert done.status_code == 200 and "not permitted" not in done.text.lower()
    if how == "stream":
        # The stream takes a fast path into the lint-report workflow instead of `lint`.
        assert "tool_progress" in done.text or "workflow" in done.text.lower()
    else:
        lint.assert_awaited()


def test_every_action_method_is_reachable_only_through_the_gate():
    """A new action called from anywhere but ``_perform`` would skip the permission check."""
    import ast

    package = Path(__file__).resolve().parents[2] / "synthadoc"
    callers: dict[str, set[str]] = {}
    for source in package.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                # any mention, not only calls: passing a method on would skip the gate too
                if isinstance(node, ast.Attribute) and (
                        node.attr.startswith("_do_") or node.attr == "_perform"):
                    callers.setdefault(node.attr, set()).add(f"{source.name}:{function.name}")
    methods = {name for name in vars(ActionAgent) if name.startswith("_do_")}
    assert methods and methods <= set(callers), "an action method nothing calls"
    for name in methods:
        assert callers[name] == {"action_agent.py:_perform"}, name
    assert callers["_perform"] == {"action_agent.py:_dispatch"}
