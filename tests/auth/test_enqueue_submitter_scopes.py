# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Every ``JobQueue.enqueue``/``enqueue_many`` call site passes ``submitter=`` as a
literal keyword argument (step 8, 4.2/4.3) — mirroring step 4's route-enumeration guard
test (``tests/auth/test_action_scopes.py``) and this step's own read-side guard
(``test_job_read_scopes.py``).

``enqueue``/``enqueue_many`` already raise at runtime when ``submitter`` is missing or
not a non-empty ``str`` (``core/queue.py``'s own ``_check_submitter``) — but only for a
call site that actually executes under some test. A branch nothing exercises (an
``except Exception`` that swallows the resulting ``TypeError`` and returns it as a
generic ``{"error": ...}``, a rarely-hit code path, a bad merge that silently drops the
keyword) would otherwise go unnoticed. Scanning statically, independent of whether
anything calls the code, closes that gap — and forces a new call site, correct or not,
to be added to the sets below by a human, not just picked up implicitly.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

_SYNTHADOC_ROOT = Path(__file__).resolve().parents[2] / "synthadoc"
_TARGETS = {"enqueue", "enqueue_many"}


def _find_calls() -> list[tuple[str, str, int, bool]]:
    """Every ``.enqueue(...)``/``.enqueue_many(...)`` call anywhere under
    ``synthadoc/``, excluding ``core/queue.py`` itself (where they're defined, not
    called): (relative file path, enclosing function name, line, has submitter kwarg).
    """
    found: list[tuple[str, str, int, bool]] = []
    for path in sorted(_SYNTHADOC_ROOT.rglob("*.py")):
        if path.name == "queue.py" and path.parent.name == "core":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(_SYNTHADOC_ROOT.parent).as_posix()
        stack: list[str] = []

        def visit(node: ast.AST) -> None:
            is_func = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_func:
                stack.append(node.name)
            for child in ast.iter_child_nodes(node):
                if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                        and child.func.attr in _TARGETS):
                    has_submitter = any(kw.arg == "submitter" for kw in child.keywords)
                    found.append((rel, stack[-1] if stack else "<module>", child.lineno,
                                  has_submitter))
                visit(child)
            if is_func:
                stack.pop()

        visit(tree)
    return found


# Every known enqueue/enqueue_many call site (step 8, 4.3), as (relative path,
# enclosing function). _run_ingest has two enqueue_many calls (the manifest-expansion
# and web-search-fan-out branches) and so appears once here but twice in _find_calls().
# _dispatch_in_process (step 7b) has three enqueue calls — one per dispatchable command
# (ingest/lint/scaffold) — and so also appears once here but three times in _find_calls().
KNOWN = {
    ("synthadoc/agents/action_agent.py", "_do_scaffold"),
    ("synthadoc/agents/workflows/_tools.py", "tool_ingest_source"),
    ("synthadoc/agents/workflows/_tools.py", "tool_run_lint"),
    ("synthadoc/agents/workflows/_tools.py", "tool_run_scaffold"),
    ("synthadoc/agents/workflows/_tools.py", "tool_run_scoped_lint"),
    ("synthadoc/core/orchestrator.py", "ingest"),
    ("synthadoc/core/orchestrator.py", "_run_ingest"),
    ("synthadoc/core/orchestrator.py", "lint"),
    ("synthadoc/core/scheduler.py", "_dispatch_in_process"),
    ("synthadoc/integration/http_server.py", "enqueue_ingest"),
    ("synthadoc/integration/http_server.py", "enqueue_lint"),
    ("synthadoc/integration/http_server.py", "agent_ingest"),
    ("synthadoc/integration/http_server.py", "enqueue_scaffold"),
    ("synthadoc/integration/http_server.py", "audit_citations_faithfulness"),
}


def test_every_enqueue_caller_is_known():
    found = {(rel, fn) for rel, fn, _lineno, _has in _find_calls()}
    unknown = found - KNOWN
    assert not unknown, (
        f"new enqueue()/enqueue_many() caller(s) not reviewed: {unknown}. Add it to "
        "KNOWN in this test (and make sure it passes submitter=) or explain why it "
        "doesn't need to."
    )
    missing = KNOWN - found
    assert not missing, (
        f"expected caller(s) no longer found — update this test if they were removed "
        f"or renamed: {missing}"
    )


def test_every_enqueue_call_passes_submitter():
    """Every individual call (not just every function — _run_ingest has two) must
    pass submitter= as a literal keyword, so a bad merge that drops just one of two
    calls in the same function is still caught."""
    missing_submitter = [(rel, fn, lineno) for rel, fn, lineno, has in _find_calls()
                         if not has]
    assert not missing_submitter, (
        f"call site(s) missing the submitter= keyword: {missing_submitter}"
    )


def test_known_call_sites_count_matches_the_design():
    """17 calls total (15 enqueue, 2 enqueue_many, both inside _run_ingest) — a
    sanity check that this test's own bookkeeping hasn't drifted from the design doc."""
    calls = _find_calls()
    assert len(calls) == 17
    assert len(KNOWN) == 14  # _run_ingest's two enqueue_many calls share one entry;
                             # _dispatch_in_process's three enqueue calls share another
