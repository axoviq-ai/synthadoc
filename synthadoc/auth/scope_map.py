# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The whole authorization policy: which scope each route and MCP tool needs.

**Anything not listed here is refused**, to every role. A test keeps the table and the app
matched both ways. A scope does not imply another: a role simply holds several.
"""
from __future__ import annotations

from typing import Optional

from starlette.routing import Match, Mount

from synthadoc.auth.principal import Principal

_BY_SCOPE: dict[str, tuple[str, ...]] = {
    "read": (
        "GET /", "GET /status", "GET /config", "GET /epoch",
        "GET /query", "POST /query", "GET /query/stream", "POST /retrieve",
        "POST /cross-wiki/query", "GET /cross-wiki/query/stream",
        "POST /sessions", "GET /sessions", "GET /sessions/{session_id}/messages",
        "GET /hints", "GET /graph", "GET /lint/report",
        "GET /jobs", "GET /jobs/{job_id}",
        "GET /provenance/citations",
        "GET /lifecycle/pages", "GET /lifecycle/status", "GET /lifecycle/events",
        "GET /lifecycle/drafts",
        "GET /snapshots", "POST /context/build",
        # Every role holds read; none of these changes anything but the caller's own session.
        "GET /auth/me", "POST /auth/logout", "POST /auth/password",
    ),
    "write": (
        "POST /analyse", "POST /jobs/ingest", "POST /ingest",
        # Staged pages: whoever may ingest may read what is waiting, including pages nobody has
        # reviewed yet. Deciding on them stays ``operate``.
        "GET /candidates", "GET /candidates/{slug}",
    ),
    "operate": (
        "POST /jobs/lint", "POST /jobs/scaffold", "POST /jobs/{job_id}/retry",
        "DELETE /jobs/{job_id}", "POST /jobs/cancel-pending",
        "POST /action/confirm", "POST /action/confirm-scoped",
        "POST /candidates/{slug}/promote",
        "POST /candidates/{slug}/discard", "POST /candidates/promote-all",
        "POST /candidates/discard-all",
        # Returns old page text, including what retract or an edit has since removed.
        "GET /pages/{slug}/history",
        # The model's "reason" can quote a claim, and stale entries are still returned.
        "GET /audit/citations/faithfulness/cache",
        "POST /lifecycle/transition", "POST /pages/{slug}/rollback",
        "POST /pages/{slug}/snapshot", "POST /audit/citations/faithfulness", "POST /export",
        # Masks a page and everywhere its value was cached — same trust level as rollback.
        "POST /retract/apply",
    ),
    "admin": (
        "POST /shutdown", "GET /registry",
        "GET /audit/history", "GET /audit/costs", "GET /audit/queries", "GET /audit/events",
        "GET /staging/policy", "POST /staging/policy",
        "GET /routing/status", "POST /routing/init", "POST /routing/validate",
        "POST /routing/clean",
        "DELETE /jobs", "POST /lifecycle/events/purge", "DELETE /pages/{slug}/history",
        "GET /docs", "GET /docs/oauth2-redirect", "GET /redoc", "GET /openapi.json",
    ),
}


def _rows(by_scope: dict[str, tuple[str, ...]]) -> dict[tuple[str, str], str]:
    table: dict[tuple[str, str], str] = {}
    for scope, entries in by_scope.items():
        for entry in entries:
            method, path = entry.split(" ", 1)
            assert (method, path) not in table, f"{entry} is listed twice"
            table[(method, path)] = scope
    return table


ROUTE_SCOPES = _rows(_BY_SCOPE)

# A mounted app is not a route, so it is listed by exact sub-path. Each MCP tool call is
# checked again against TOOL_SCOPES.
MOUNT_SCOPES = _rows({"read": ("GET /mcp/sse", "POST /mcp/messages/")})

TOOL_SCOPES: dict[str, str] = {
    **dict.fromkeys((
        "synthadoc_search", "synthadoc_context", "synthadoc_status", "synthadoc_list_pages",
        "synthadoc_read_page", "synthadoc_lint_report", "synthadoc_jobs"), "read"),
    "synthadoc_ingest": "write",
    # Writes a page's text directly, like rollback, so it takes ``operate``, not ``write``.
    **dict.fromkeys(("synthadoc_write_page", "synthadoc_lint", "synthadoc_lifecycle",
                     "synthadoc_export"), "operate"),
}


# What chat may run. Each entry is no wider than the equivalent route; an action not listed
# here is refused to every role, so one added later stays closed until it is listed.
ACTION_SCOPES: dict[str, str] = {
    **dict.fromkeys(("lint_report", "wiki_status", "job_list", "job_status"), "read"),
    "ingest": "write",
    **dict.fromkeys((
        "lint", "scaffold", "orchestrate", "lifecycle_activate", "lifecycle_archive", "lifecycle_restore",
        "schedule_list", "schedule_history"), "operate"),
    "schedule_add": "admin",
}

# Workflows change pages. One with no entry needs ``operate``, so a new one fails closed.
WORKFLOW_SCOPES: dict[str, str] = dict.fromkeys((
    "ingest-lint", "contradiction-resolver", "orphan-resolver", "content-health",
    "broken-citation-resolver", "broken-wikilinks", "lint-report", "scaffold",
    "block-apply"), "operate")


# ``force`` on an ingest skips the duplicate check and publishes directly, so it takes the
# same scope as promoting a staged page. One wording for the route and for chat.
FORCE_NEEDS_OPERATE = ("Forcing an ingest needs the operate scope. Ingest without force, "
                       "or ask someone whose role includes operate. For a URL that changed, "
                       "use `synthadoc ingest <url> --refresh`.")


def action_scope(action: str) -> Optional[str]:
    """The scope a chat action needs, or ``None`` when it is not listed (refused)."""
    return ACTION_SCOPES.get(action)


def workflow_scope(name: str) -> str:
    return WORKFLOW_SCOPES.get(name, "operate")


def required_scope(scope, path: str) -> Optional[str]:
    """The scope this ASGI request needs, or ``None`` when it is not listed.

    The route is chosen the way Starlette chooses it, with the app's own routes, so the
    policy cannot disagree with what would run: the first full match wins; a partial
    match (right path, wrong method) is a refusal. *path* is the route path, for mounts.
    """
    app = scope.get("app")
    for route in getattr(app, "routes", ()):
        match, _ = route.matches(scope)
        if match != Match.FULL:
            continue
        if isinstance(route, Mount):
            return MOUNT_SCOPES.get((scope.get("method", ""), path))
        return ROUTE_SCOPES.get((scope.get("method", ""), route.path))
    return None


def is_allowed(scope, principal: Principal, path: Optional[str] = None) -> bool:
    needed = required_scope(scope, scope["path"] if path is None else path)
    return needed is not None and principal.has_scope(needed)
