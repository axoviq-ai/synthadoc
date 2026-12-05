# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Every ``JobQueue.list_jobs``/``get_job`` caller is either filtered through
``may_see_job``/``visible_jobs`` (step 8, 4.6) or a named, reviewed exemption — mirroring
step 4's route-enumeration guard test (``tests/auth/test_action_scopes.py``). A new call
site, filtered or not, must fail here until a human adds it to one of the two sets below:
that is the point, not a bug in the test.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

_SYNTHADOC_ROOT = Path(__file__).resolve().parents[2] / "synthadoc"
_TARGETS = {"list_jobs", "get_job"}


def _find_callers() -> set[tuple[str, str]]:
    """Every (relative file path, enclosing function name) that calls
    ``.list_jobs(...)`` or ``.get_job(...)`` anywhere under ``synthadoc/``, excluding
    ``core/queue.py`` itself (where they're defined, not called)."""
    found: set[tuple[str, str]] = set()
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
                    found.add((rel, stack[-1] if stack else "<module>"))
                visit(child)
            if is_func:
                stack.pop()

        visit(tree)
    return found


# Reads a job it itself just enqueued or is currently processing, by job_id — not
# browsing another principal's jobs, so no ownership check applies.
_OWN_JOB_EXEMPT = {
    ("synthadoc/agents/workflows/_tools.py", "tool_poll_job"),
    ("synthadoc/agents/workflows/_tools.py", "tool_run_scaffold"),
    ("synthadoc/core/orchestrator.py", "_run_ingest"),
    ("synthadoc/core/scheduler.py", "_wait_for_jobs"),  # polls --wait's own enqueued job ids
    ("synthadoc/integration/http_server.py", "_retract_touched_pages"),
}

# A startup maintenance sweep over every job, not a request-driven read.
_MAINTENANCE_EXEMPT = {
    ("synthadoc/core/orchestrator.py", "resume"),
}

# A raw existence check with no opinion on ownership — callers that need ownership
# (the GET /jobs/{job_id} route) apply it themselves after calling this; callers that
# don't (the operate-gated retry/delete/cancel-pending routes) don't need to.
_RAW_LOOKUP_EXEMPT = {
    ("synthadoc/integration/http_server.py", "_get_job_or_404"),
}

EXEMPT = _OWN_JOB_EXEMPT | _MAINTENANCE_EXEMPT | _RAW_LOOKUP_EXEMPT

# Every path from 4.6 that filters by submitter/scopes before returning job data.
FILTERED = {
    ("synthadoc/agents/action_agent.py", "_fetch_jobs"),           # chat job_status
    ("synthadoc/agents/action_agent.py", "_do_job_list"),           # chat job_list
    ("synthadoc/agents/query_agent.py", "_collect_live_wiki_data"),  # LLM job context (both branches)
    ("synthadoc/integration/http_server.py", "status"),             # GET /status
    ("synthadoc/integration/http_server.py", "list_jobs"),          # GET /jobs
    ("synthadoc/integration/mcp_server.py", "synthadoc_status"),
    ("synthadoc/integration/mcp_server.py", "synthadoc_jobs"),
}

KNOWN = EXEMPT | FILTERED


def test_every_list_jobs_or_get_job_caller_is_known():
    found = _find_callers()
    unknown = found - KNOWN
    assert not unknown, (
        f"new list_jobs()/get_job() caller(s) not reviewed for job-read ownership: {unknown}. "
        "Add it to FILTERED (and apply may_see_job/visible_jobs) or to one of the EXEMPT "
        "sets in this test, with a reason."
    )
    missing = KNOWN - found
    assert not missing, (
        f"expected caller(s) no longer found — update this test if they were removed "
        f"or renamed: {missing}"
    )


@pytest.mark.parametrize("rel_path,func_name", sorted(FILTERED))
def test_every_filtered_caller_applies_the_visibility_filter(rel_path, func_name):
    """Each FILTERED function's source must actually call the ownership filter — this
    catches someone deleting the filter call while leaving the list_jobs()/get_job()
    call (and this test entry) in place."""
    module_path = Path(__file__).resolve().parents[2] / rel_path
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            source = ast.get_source_segment(module_path.read_text(encoding="utf-8"), node) or ""
            assert "visible_jobs" in source or "may_see_job" in source, (
                f"{rel_path}:{func_name} is listed as filtered but calls neither "
                "visible_jobs() nor may_see_job()"
            )
            return
    pytest.fail(f"function {func_name!r} not found in {rel_path}")
