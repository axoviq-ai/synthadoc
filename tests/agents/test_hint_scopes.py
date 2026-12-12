# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which suggestions a role may be offered (v1.6.0 step 11)."""
from __future__ import annotations

import json

import pytest

from synthadoc.agents import action_agent, hint_engine
from synthadoc.agents.hint_scopes import hint_scope, visible_hints

VIEWER = frozenset({"read"})
ADMIN = frozenset({"read", "write", "operate", "admin"})

# Suggestions anyone may be offered: questions, and chat actions that only need ``read``.
# A new suggestion goes here or gets a scope; the completeness test insists on one of the two.
OPEN_HINTS = {
    "How do I ingest my first document?", "What sources can Synthadoc ingest?",
    "How do I set up a scheduled ingest?", "Run Synthadoc status",
    "What are the stale pages in my wiki?", "What are these stale pages?",
    "What topics does this wiki cover?", "What are the key topics in this wiki?",
    "Show wiki status", "What pages are orphan pages?", "Show my lint report",
    "Which pages are marked stale?", "List contradicted pages",
    "Which pages have adversarial warnings?", "Which sources were truncated?",
    "Show me recently updated wiki pages", "Show me recently archived wiki pages",
    "How do I run a lint check?", "What changed in the wiki this week?",
    "What changed in the wiki this month?", "What pages were added this year?",
    "Export my wiki as llms.txt", "Show me job status", "List all jobs",
    "Show failed and skipped jobs", "How do I mark a page as active?",
    "Which pages need review?", "What file types can I ingest?", "How do I bulk ingest?",
    "How do I re-ingest with --force?", "Export as llms.txt for AI tools", "Export as GraphML",
    "Filter export by lifecycle state", "What is candidates staging?",
    "How do lifecycle states work?", "Show adversarial warnings", "List recent fixes",
    "Roll back a page", "What does scaffold generate?", "How do I review a flagged claim?",
    "Show pending jobs", "Check job status", "Show updated wiki status", "Show lint report",
    "What pages were added in the last 3 months?", "Which pages have the most citations?",
}


def _every_suggestion() -> set[str]:
    data = json.loads(hint_engine._BUNDLED_HINTS.read_text(encoding="utf-8"))
    found: set[str] = set()
    for hints in data["by_mode"].values():
        found.update(hints)
    for pattern in data["topic_patterns"]:
        found.update(pattern["hints"])
    for hints in hint_engine._FALLBACK_BY_MODE.values():
        found.update(hints)
    found.update(hint_engine.HEALTH_HINTS.values())
    found.update(w.RERUN_HINT for w in action_agent.ROUTED_WORKFLOWS if w.RERUN_HINT)
    found.update(action_agent.TOKEN_LIMIT_HINTS)
    return found


@pytest.mark.parametrize("hint", [
    "Re-ingest stale pages", "Run lint now",
    "Re-ingest the alan-turing page"])
def test_workflow_sentences_need_operate(hint):
    assert hint_scope(hint) == "operate"


@pytest.mark.parametrize("hint,scope", [
    ("Ingest a URL into my wiki", "write"), ("Ingest a new source into the wiki", "write"),
    ("Show my scheduled tasks", "operate"), ("Activate a draft page", "operate"),
    ("Restore an archived page to draft", "operate"), ("Archive a stale page", "operate"),
    ("Schedule a daily ingest at 6 AM", "admin"),
    ("Schedule scaffold every Sunday at 11 PM", "admin"),
    ("Schedule lint run every night at 9 PM", "admin")])
def test_model_routed_actions(hint, scope):
    assert hint_scope(hint) == scope


@pytest.mark.parametrize("hint", ["Show wiki status", "What topics does this wiki cover?",
                                  "What are the stale pages in my wiki?"])
def test_questions_need_nothing(hint):
    assert hint_scope(hint) is None


def test_every_suggestion_is_classified():
    unclassified = sorted(h for h in _every_suggestion()
                          if hint_scope(h) is None and h not in OPEN_HINTS)
    assert unclassified == []


def test_visible_hints_drops_and_refills():
    hints = ["Re-ingest stale pages", "Show wiki status", "Run orphan resolver"]
    shown = visible_hints(hints, VIEWER, "HEALTH_CHECK")
    assert len(shown) == 3 and shown[0] == "Show wiki status"
    assert len(set(shown)) == 3
    assert all(hint_scope(h) is None for h in shown)


def test_visible_hints_with_all_scopes_is_unchanged():
    hints = ["Re-ingest stale pages", "Show wiki status", "Schedule a daily ingest at 6 AM"]
    assert visible_hints(hints, ADMIN, "POWER_USER") == hints


def test_replacements_rotate_instead_of_repeating():
    """A reader would otherwise be offered the same replacement after every answer."""
    hints = ["Re-ingest stale pages", "Run lint now", "Run orphan resolver"]
    seen = {tuple(visible_hints(hints, VIEWER, "HEALTH_CHECK", start=start))
            for start in (0, 3, 6, 9)}
    assert len(seen) > 2
    assert all(len(set(shown)) == 3 and all(hint_scope(h) is None for h in shown) for shown in seen)
