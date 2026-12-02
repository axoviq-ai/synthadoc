# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Chat schedules routine maintenance only; anything else is added on the host with the CLI."""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from synthadoc.agents.action_agent import ActionAgent


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki-root"
    (root / ".synthadoc").mkdir(parents=True)
    return ActionAgent(MagicMock(), MagicMock(), root, scopes=frozenset({"read", "write", "operate", "admin"})), root


def _saved(root):
    file = root / ".synthadoc" / "schedules.json"
    return json.loads(file.read_text()) if file.exists() else []


async def _add(agent, op):
    return await agent._dispatch("schedule_add", {"op": op, "cron": "0 6 * * *"})


@pytest.mark.parametrize("op", [
    "lint", "lint run", "lint run --scope stale", "lint run --scope=orphans --auto-resolve",
    "lint run --no-adversarial --no-lifecycle --check-urls --wait",
    "scaffold",
    "ingest --batch raw_sources/", "ingest raw_sources/a.pdf --force",
    "ingest https://example.com/page?x=1", "ingest 'search for: Alan Turing' -n 5",
    "ingest raw_sources/big.pdf --max-source-chars 128000 --analyse-only",
])
async def test_routine_commands_are_scheduled(agent, op):
    chat, root = agent
    result = await _add(chat, op)
    assert "Scheduled" in result.message, result.message
    assert [e["op"] for e in _saved(root)] == ["lint run" if op == "lint" else op]


@pytest.mark.parametrize("op", [
    # other commands
    "key create --name x --role admin", "key revoke x", "wiki rebind", "uninstall w --yes",
    "serve", "export --format okf", "backup", "schedule add --op x --cron x", "lint",
    "lint report", "query hello", "retract scan --apply",
    # another wiki, or options placed to change the command
    "lint run -w other", "lint run --wiki other", "lint run --wiki=other", "lint run -wother",
    "scaffold -w other", "ingest raw_sources -w other", "-w other lint run",
    "ingest raw_sources/a.txt --", "ingest -- raw_sources/a.txt",
    # sources outside the wiki, or read through a manifest
    "ingest --file raw_sources/list.txt", "ingest /etc/passwd", "ingest C:/Users/x/a.txt",
    "ingest 'C:\\Users\\x\\a.txt'", "ingest ~/a.txt", "ingest ../other/a.txt",
    "ingest raw_sources/../../a.txt", "ingest --batch /home", "ingest a.txt b.txt",
    # malformed
    "lint run --scope", "lint run --unknown", "scaffold extra", "ingest", "lint run 'open",
])
async def test_everything_else_is_not(agent, op):
    chat, root = agent
    if op == "lint":                       # the bare word is normalised before the check
        op = "lint everything"
    result = await _add(chat, op)
    assert "Not scheduled" in result.message, (op, result.message)
    assert "synthadoc schedule add" in result.message
    assert _saved(root) == []
