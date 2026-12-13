# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which suggestions a caller may be offered.

A suggestion is a sentence the person sends back to chat, so it needs whatever chat would
require for that sentence. Sentences that route to a workflow are recognised by chat's own
matcher; the rest of the bundled action sentences are routed by the model, and are listed
here. A test enumerates every source of suggestions so a new one cannot go unclassified.

This only decides what is offered. Chat refuses what the caller's scopes do not cover.
"""
from __future__ import annotations

from typing import Optional

from synthadoc.agents.action_agent import routed_workflow_name
from synthadoc.agents.hint_engine import HintEngine
from synthadoc.auth.scope_map import action_scope, workflow_scope

_MODEL_ROUTED: dict[str, str] = {
    "Ingest a URL into my wiki": "ingest",
    "Ingest a new source into the wiki": "ingest",
    "Show my scheduled tasks": "schedule_list",
    "Activate a draft page": "lifecycle_activate",
    "Archive a stale page": "lifecycle_archive",
    "Restore an archived page to draft": "lifecycle_restore",
    "Schedule a daily ingest at 6 AM": "schedule_add",
    "Schedule scaffold every Sunday at 11 PM": "schedule_add",
    "Schedule lint run every night at 9 PM": "schedule_add",
}


def hint_scope(hint: str) -> Optional[str]:
    """The scope chat would require for *hint*, or ``None`` when anyone may be offered it."""
    workflow = routed_workflow_name(hint)
    if workflow is not None:
        return workflow_scope(workflow)
    action = _MODEL_ROUTED.get(hint)
    return action_scope(action) if action else None


def _allowed(hint: str, scopes: frozenset[str]) -> bool:
    needed = hint_scope(hint)
    return needed is None or needed in scopes


def visible_hints(hints: list[str], scopes: frozenset[str], mode: str, start: int = 0) -> list[str]:
    """*hints* without those *scopes* do not cover, refilled from the mode's pool so the
    caller still sees as many as before. *start* is where in the pool refilling begins: the
    conversation's rotation cursor, so the replacements change as the other chips do."""
    shown = [h for h in hints if _allowed(h, scopes)]
    if len(shown) == len(hints):
        return shown
    pool = HintEngine.build_pool(mode)
    first = start % len(pool) if pool else 0
    for candidate in pool[first:] + pool[:first]:
        if len(shown) == len(hints):
            break
        if candidate not in shown and _allowed(candidate, scopes):
            shown.append(candidate)
    return shown
