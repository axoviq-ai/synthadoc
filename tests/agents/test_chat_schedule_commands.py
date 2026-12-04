# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Chat schedules routine maintenance only; anything else is added on the host with the CLI."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from synthadoc.agents.action_agent import ActionAgent, _ACTION_RE
from synthadoc.providers.base import CompletionResponse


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
    "ingest raw_sources/big.pdf --max-source-chars 128000",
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
    # --analyse-only never enqueues a job (it POSTs synchronously to /analyse) and is removed
    # from the allowlist entirely — step 7 made the allowlist and the in-process dispatcher
    # read the same parser, so a shape that can't be dispatched can't be allowed either.
    "ingest raw_sources/big.pdf --analyse-only",
    "ingest raw_sources/big.pdf --max-source-chars 128000 --analyse-only",
])
async def test_everything_else_is_not(agent, op):
    chat, root = agent
    if op == "lint":                       # the bare word is normalised before the check
        op = "lint everything"
    result = await _add(chat, op)
    assert "Not scheduled" in result.message, (op, result.message)
    assert "synthadoc schedule add" in result.message


# ── issue #612: a disallowed schedule request must reach schedule_add at all ─────
#
# The two tests above call _dispatch("schedule_add", ...) directly, which only
# exercises the already-correct code-level check in chat_schedule.py. The bug
# was upstream of that: a chat phrasing for a disallowed command often never
# reached schedule_add in the first place (routed to normal Q&A instead, which
# then answered — sometimes misleadingly — from the documentation). These tests
# go through the full agent.run() path, the same one the live chat uses, with a
# mocked LLM extraction response standing in for what a correctly-prompted model
# should return. They cannot verify the live model actually produces that JSON
# for every phrasing — that needs the live chat test the issue calls for — but
# they do verify the routing/dispatch machinery no longer discards a
# well-formed schedule_add for an op the model wasn't given a slot for before.


@pytest.mark.parametrize("question,op", [
    ("Can you schedule a backup of the database every night?", "backup the database"),
    ("Please schedule restarting the server daily at 2am", "restart the server"),
    ("Schedule a deploy every Friday", "deploy"),
    ("Can you set up a schedule to run key rotation weekly?", "key rotate"),
])
async def test_disallowed_schedule_request_not_scheduled_via_full_flow(agent, question, op):
    """A disallowed scheduling request must come back as NOT_SCHEDULED with no
    schedule created — not a hallucinated or off-topic answer (issue #612)."""
    chat, root = agent
    chat._provider.complete = AsyncMock(return_value=CompletionResponse(
        text=json.dumps({
            "action": "schedule_add",
            "params": {"op": op, "cron": "0 2 * * *", "schedule_description": question},
        }),
        input_tokens=10, output_tokens=10,
    ))
    result = await chat.run(question)
    assert result is not None, "extraction must not fall back to action='none' for a scheduling request"
    assert "Not scheduled" in result.message, (question, result.message)
    assert "synthadoc schedule add" in result.message
    assert _saved(root) == []


@pytest.mark.parametrize("question,op", [
    ("Schedule lint run every Sunday at 3am", "lint run"),
    ("Please schedule a scaffold run daily", "scaffold"),
])
async def test_allowed_schedule_request_still_works_via_full_flow(agent, question, op):
    """An allowed scheduling request must still succeed end-to-end after the
    _ACTION_RE/prompt widening (issue #612's explicit regression check)."""
    chat, root = agent
    chat._provider.complete = AsyncMock(return_value=CompletionResponse(
        text=json.dumps({
            "action": "schedule_add",
            "params": {"op": op, "cron": "0 3 * * 0", "schedule_description": question},
        }),
        input_tokens=10, output_tokens=10,
    ))
    result = await chat.run(question)
    assert result is not None
    assert "Scheduled" in result.message, (question, result.message)
    assert [e["op"] for e in _saved(root)] == [op]


@pytest.mark.parametrize("question", [
    "Can you schedule a backup of the database every night?",
    "Please schedule restarting the server daily at 2am",
    "Schedule a deploy every Friday",
    "What is my meeting schedule today?",
])
def test_action_re_matches_broader_schedule_phrasings(question):
    """_ACTION_RE must route any scheduling-shaped phrasing to the action agent
    (issue #612) — including an unrelated 'schedule' sense; a false positive is
    safe, since extraction returning action='none' falls through to normal Q&A."""
    assert _ACTION_RE.search(question), question


@pytest.mark.parametrize("question", [
    "schdule list",
    "please schdule a lint run",
    "can you schdule scaffold every day",
])
def test_action_re_tolerates_the_missing_e_schedule_typo(question):
    """A one-letter typo of 'schedule' must still route to the action agent.

    A live test found "schdule list" falling through to Q&A, which then
    fabricated a stale schedule table from conversation history (wrong dates,
    stale "last result") instead of answering from the live schedule list."""
    assert _ACTION_RE.search(question), question


@pytest.mark.parametrize("word", ["scholar", "school", "schnitzel", "scheme"])
def test_action_re_typo_tolerance_does_not_catch_unrelated_words(word):
    """The typo-tolerant schedule pattern must not fire on unrelated sch* words."""
    assert not _ACTION_RE.search(word), word
