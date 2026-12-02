# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The scope each chat action and workflow needs is one table, matched to the code."""
from __future__ import annotations

import ast
import inspect
import textwrap

from synthadoc.agents.action_agent import ActionAgent
from synthadoc.agents.workflows._registry import ROUTED_WORKFLOWS
from synthadoc.auth.keys import SCOPES
from synthadoc.auth.scope_map import (
    ACTION_SCOPES, ROUTE_SCOPES, WORKFLOW_SCOPES, action_scope, workflow_scope,
)


def test_action_scopes_are_exactly_the_decided_table():
    assert ACTION_SCOPES == {
        "lint_report": "read", "wiki_status": "read", "job_list": "read", "job_status": "read",
        "ingest": "write",
        "lint": "operate", "scaffold": "operate", "lifecycle_activate": "operate",
        "lifecycle_archive": "operate", "lifecycle_restore": "operate",
        "schedule_list": "operate", "schedule_history": "operate",
        "schedule_add": "admin",
    }


def _performed_actions() -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(ActionAgent._perform)))
    names: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)
                and node.left.id == "action"):
            continue
        target = node.comparators[0]
        if isinstance(node.ops[0], ast.Eq) and isinstance(target, ast.Constant):
            names.add(target.value)
        elif isinstance(node.ops[0], ast.In) and isinstance(target, (ast.Tuple, ast.List, ast.Set)):
            names.update(e.value for e in target.elts if isinstance(e, ast.Constant))
    return names


def test_every_action_in_perform_has_a_scope_and_no_entry_is_stale():
    performed = _performed_actions() - {"orchestrate"}  # workflows are scoped separately
    assert performed == set(ACTION_SCOPES)


def test_unknown_action_has_no_scope():
    assert action_scope("an_action_added_later") is None
    assert action_scope("ingest") == "write"


def test_every_routed_workflow_is_listed_with_a_valid_scope():
    for wf in ROUTED_WORKFLOWS:
        assert wf.NAME in WORKFLOW_SCOPES, wf.NAME
    assert set(WORKFLOW_SCOPES.values()) <= set(SCOPES)


def test_an_unlisted_workflow_needs_operate():
    assert workflow_scope("a-workflow-added-later") == "operate"


def test_chat_never_exceeds_its_route():
    routes = {
        "ingest": "POST /jobs/ingest", "lint": "POST /jobs/lint", "scaffold": "POST /jobs/scaffold",
        "lint_report": "GET /lint/report", "wiki_status": "GET /status", "job_list": "GET /jobs",
    }
    for action, route in routes.items():
        method, path = route.split(" ", 1)
        assert ACTION_SCOPES[action] == ROUTE_SCOPES[(method, path)], action
