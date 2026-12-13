# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Tests for synthadoc.agents.workflows._tools (Task 2 — agentic workflow tools)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from synthadoc.agents.workflows._base import WorkflowContext
from synthadoc.agents.workflows._tools import (
    _apply_single_fix,
    _load_gate_threshold,
    _normalize_slug,
    _resolve_source_path,
    _resolve_stale_pages,
    tool_apply_link_fixes,
    tool_confirm,
    format_recent_fix_line,
    tool_find_broken_wikilinks,
    tool_find_page_source,
    tool_find_stale_pages,
    tool_get_lint_report,
    tool_get_page_states,
    tool_get_scaffold_preview,
    tool_ingest_source,
    tool_poll_job,
    tool_list_recent_fixes,
    tool_propose_and_apply,
    tool_rollback_last_fix,
    tool_run_lint,
    tool_run_scaffold,
)
from synthadoc.core.queue import JobStatus


# ---------------------------------------------------------------------------
# Fixture helper
# ---------------------------------------------------------------------------

def _make_ctx(audit_db=None, store=None, queue=None, bump_epoch=None, invalidate_search=None):
    events = []

    async def _send(e, d):
        events.append({"event": e, "data": d})

    return WorkflowContext(
        session_id="s1",
        wiki_root=Path("/wiki"),
        queue=queue,
        store=store,
        audit_db=audit_db,
        send_sse_event=_send,
        confirm_registry={},
        confirm_result_registry={},
        bump_epoch=bump_epoch,
        invalidate_search=invalidate_search,
    ), events


# ---------------------------------------------------------------------------
# Test 1: _resolve_stale_pages happy path
# ---------------------------------------------------------------------------

async def test_resolve_stale_pages_returns_slugs_and_paths(tmp_path):
    """Stale pages are returned; active pages are excluded."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[
            {"slug": "page-a", "state": "stale", "updated_at": "2026-01-01"},
            {"slug": "page-b", "state": "active", "updated_at": "2026-01-02"},
        ]
    )
    store = MagicMock()
    source = MagicMock()
    source_file = str(tmp_path / "raw" / "a.md")
    source.file = source_file
    page_a = MagicMock()
    page_a.sources = [source]
    store.read_page = MagicMock(return_value=page_a)
    store.page_exists = MagicMock(return_value=True)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await _resolve_stale_pages(ctx)

    assert len(result) == 1
    assert result[0]["slug"] == "page-a"
    # source is outside wiki_root (/wiki) → falls back to filename only
    assert result[0]["source_path"] == "a.md"
    assert "stale_since" in result[0]


# ---------------------------------------------------------------------------
# Test 1b: _resolve_stale_pages resolves relative source paths against wiki_root
# ---------------------------------------------------------------------------

async def test_resolve_stale_pages_resolves_relative_path(tmp_path):
    """Relative source paths: wiki_root/raw_file tried first, raw_sources/ fallback second."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "page-a", "state": "stale", "updated_at": "2026-01-01"}]
    )
    store = MagicMock()
    source = MagicMock()
    source.file = "raw/a.md"  # relative path — exists directly under wiki_root
    page_a = MagicMock()
    page_a.sources = [source]
    store.read_page = MagicMock(return_value=page_a)
    store.page_exists = MagicMock(return_value=True)

    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "a.md").write_text("hello")

    events: list = []

    async def _send(e, d):
        events.append({"event": e, "data": d})

    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=MagicMock(),
        store=store,
        audit_db=audit_db,
        send_sse_event=_send,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await _resolve_stale_pages(ctx)

    assert len(result) == 1
    # _resolve_stale_pages returns posix paths (forward slashes on all platforms)
    assert result[0]["source_path"] == "raw/a.md"


async def test_resolve_stale_pages_resolves_raw_sources_fallback(tmp_path):
    """Relative paths not found at wiki_root are retried under wiki_root/raw_sources/."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "page-a", "state": "stale", "updated_at": "2026-01-01"}]
    )
    store = MagicMock()
    source = MagicMock()
    source.file = "public-domain/a.txt"  # legacy format: relative to raw_sources/
    page_a = MagicMock()
    page_a.sources = [source]
    store.read_page = MagicMock(return_value=page_a)
    store.page_exists = MagicMock(return_value=True)

    # File exists only under raw_sources/
    (tmp_path / "raw_sources" / "public-domain").mkdir(parents=True)
    (tmp_path / "raw_sources" / "public-domain" / "a.txt").write_text("content")

    events: list = []

    async def _send(e, d):
        events.append({"event": e, "data": d})

    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=MagicMock(),
        store=store,
        audit_db=audit_db,
        send_sse_event=_send,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await _resolve_stale_pages(ctx)

    assert len(result) == 1
    # _resolve_stale_pages returns posix paths (forward slashes on all platforms)
    assert result[0]["source_path"] == "raw_sources/public-domain/a.txt"


# ---------------------------------------------------------------------------
# Test 2: _resolve_stale_pages skips missing source
# ---------------------------------------------------------------------------

async def test_resolve_stale_pages_skips_missing_source():
    """Page with no sources yields source_path=None."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "page-a", "state": "stale"}]
    )
    store = MagicMock()
    page_a = MagicMock()
    page_a.sources = []
    store.read_page = MagicMock(return_value=page_a)
    store.page_exists = MagicMock(return_value=True)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await _resolve_stale_pages(ctx)

    assert len(result) == 1
    assert result[0]["source_path"] is None


# ---------------------------------------------------------------------------
# Test 3: poll_job success
# ---------------------------------------------------------------------------

async def test_poll_job_returns_success_on_terminal():
    """COMPLETED job returns status=success."""
    queue = MagicMock()
    job = MagicMock()
    job.status = JobStatus.COMPLETED
    queue.get_job = AsyncMock(return_value=job)

    ctx, _ = _make_ctx(queue=queue)
    result = await tool_poll_job(ctx, "job-1")
    assert result["status"] == "success"


# ---------------------------------------------------------------------------
# Test 4: poll_job timeout
# ---------------------------------------------------------------------------

async def test_poll_job_returns_timeout():
    """Elapsed >= timeout_seconds → status=timeout returned immediately."""
    queue = MagicMock()
    job = MagicMock()
    job.status = JobStatus.IN_PROGRESS
    queue.get_job = AsyncMock(return_value=job)

    ctx, _ = _make_ctx(queue=queue)
    with patch("synthadoc.agents.workflows._tools.asyncio.sleep", AsyncMock()):
        result = await tool_poll_job(ctx, "job-1", timeout_seconds=0)
    assert result["status"] == "timeout"


# ---------------------------------------------------------------------------
# Test 5: poll_job backoff intervals
# ---------------------------------------------------------------------------

async def test_poll_job_backoff_intervals():
    """Backoff: attempt 0 → sleep(1), attempt 1 → sleep(2)."""
    queue = MagicMock()
    call_count = 0

    async def _get_job(job_id):
        nonlocal call_count
        call_count += 1
        job = MagicMock()
        job.status = JobStatus.IN_PROGRESS if call_count <= 2 else JobStatus.COMPLETED
        return job

    queue.get_job = _get_job
    sleep_calls: list[float] = []

    async def _sleep(delay):
        sleep_calls.append(delay)

    ctx, _ = _make_ctx(queue=queue)
    with patch("synthadoc.agents.workflows._tools.asyncio.sleep", _sleep):
        result = await tool_poll_job(ctx, "job-1", timeout_seconds=120)

    assert result["status"] == "success"
    assert sleep_calls[0] == 1
    assert sleep_calls[1] == 2


# ---------------------------------------------------------------------------
# Test 6: confirm blocks and unblocks
# ---------------------------------------------------------------------------

async def test_confirm_tool_blocks_until_response():
    """confirm_request SSE is sent; gate.set() unblocks and returns confirmed=True."""
    ctx, events = _make_ctx()

    async def _resolve():
        await asyncio.sleep(0.05)
        gate = ctx.confirm_registry.get(ctx.run_id)
        if gate:
            ctx.confirm_result_registry[ctx.run_id] = True
            gate.set()

    asyncio.create_task(_resolve())
    result = await tool_confirm(ctx, "Are you sure?")
    assert result["confirmed"] is True
    assert any(e["event"] == "confirm_request" for e in events)


async def test_confirm_tool_includes_diff_in_payload():
    """When diff is provided, it is included in the confirm_request SSE payload (line 787)."""
    ctx, events = _make_ctx()

    async def _resolve():
        await asyncio.sleep(0.05)
        gate = ctx.confirm_registry.get(ctx.run_id)
        if gate:
            ctx.confirm_result_registry[ctx.run_id] = True
            gate.set()

    asyncio.create_task(_resolve())
    result = await tool_confirm(ctx, "Apply fix?", diff="--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new")
    assert result["confirmed"] is True
    confirm_events = [e for e in events if e["event"] == "confirm_request"]
    assert confirm_events, "confirm_request SSE must be sent"
    assert "diff" in confirm_events[0]["data"], "diff must be in payload when provided"


# ---------------------------------------------------------------------------
# Test 7: _apply_single_fix — unit tests for the link replacement helper
# ---------------------------------------------------------------------------

def test_apply_single_fix_replaces_plain_link():
    content = "See [[typo-slug]] for details."
    new, n = _apply_single_fix(content, "typo-slug", "correct-slug")
    assert new == "See [[correct-slug]] for details."
    assert n == 1


def test_apply_single_fix_preserves_display_text():
    content = "See [[typo-slug|Display Name]] here."
    new, n = _apply_single_fix(content, "typo-slug", "correct-slug")
    assert new == "See [[correct-slug|Display Name]] here."
    assert n == 1


def test_apply_single_fix_removes_link_when_new_ref_is_none():
    content = "See [[dead-slug]] for details."
    new, n = _apply_single_fix(content, "dead-slug", None)
    assert "[[" not in new
    assert "dead-slug" in new  # display text preserved
    assert n == 1


def test_apply_single_fix_removes_link_keeps_display_text_when_none():
    content = "See [[dead-slug|Nice Name]] here."
    new, n = _apply_single_fix(content, "dead-slug", None)
    assert "[[" not in new
    assert "Nice Name" in new
    assert n == 1


def test_apply_single_fix_ignores_unrelated_links():
    content = "[[other-page]] and [[typo-slug]]"
    new, n = _apply_single_fix(content, "typo-slug", "fixed-slug")
    assert "[[other-page]]" in new
    assert "[[fixed-slug]]" in new
    assert n == 1


def test_apply_single_fix_case_insensitive():
    content = "See [[Typo Slug]] here."
    new, n = _apply_single_fix(content, "typo-slug", "correct-slug")
    assert "[[correct-slug]]" in new
    assert n == 1


# ---------------------------------------------------------------------------
# Test 8: tool_find_broken_wikilinks
# ---------------------------------------------------------------------------

def _make_page(content: str):
    page = MagicMock()
    page.content = content
    return page


async def test_find_broken_wikilinks_happy_path():
    """Broken link is detected; fuzzy suggestion provided when close match exists."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "page-a", "state": "active"}]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["alan-turing", "ada-lovelace"])
    store.read_page = MagicMock(return_value=_make_page("See [[alan-tunring]] for details."))
    store.page_exists = MagicMock(return_value=True)

    ctx, events = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx)

    assert result["total_broken"] == 1
    assert result["scanned"] == 1
    assert result["pages"][0]["slug"] == "page-a"
    broken = result["pages"][0]["broken_links"][0]
    assert broken["ref"] == "alan-tunring"
    assert broken["suggestion"] == "alan-turing"
    # Enforcement signal: loop uses this to force the LLM to call confirm next
    assert result.get("_mandatory_next_tool") == "confirm"


async def test_find_broken_wikilinks_no_broken_links():
    """All wikilinks resolve — returns empty pages list with no enforcement signal."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "page-a", "state": "active"}]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["alan-turing"])
    store.read_page = MagicMock(return_value=_make_page("See [[alan-turing]] here."))
    store.page_exists = MagicMock(return_value=True)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx)

    assert result["total_broken"] == 0
    assert result["pages"] == []
    # No enforcement signal when wiki is clean
    assert "_mandatory_next_tool" not in result


async def test_find_broken_wikilinks_no_suggestion_for_distant_slug():
    """No suggestion returned when the broken ref has no close fuzzy match;
    enforcement signal still present when total_broken > 0."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "page-a", "state": "active"}]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["completely-different"])
    store.read_page = MagicMock(return_value=_make_page("See [[xyz-nothing]] here."))
    store.page_exists = MagicMock(return_value=True)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx)

    assert result["total_broken"] == 1
    assert result["pages"][0]["broken_links"][0]["suggestion"] is None
    assert result.get("_mandatory_next_tool") == "confirm"


async def test_find_broken_wikilinks_skips_stale_pages():
    """Stale pages are not included in the scan."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[
            {"slug": "active-page", "state": "active"},
            {"slug": "stale-page",  "state": "stale"},
        ]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["real-slug"])

    def _read(slug):
        return _make_page(f"See [[broken-{slug}]] here.")

    store.read_page = MagicMock(side_effect=_read)
    store.page_exists = MagicMock(return_value=True)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx)

    scanned_slugs = [p["slug"] for p in result["pages"]]
    assert "stale-page" not in scanned_slugs
    assert result["scanned"] == 1


# ---------------------------------------------------------------------------
# Test 9: tool_apply_link_fixes
# ---------------------------------------------------------------------------

async def test_apply_link_fixes_happy_path():
    """Fixes are applied to page content and written back to the store."""
    page = _make_page("See [[typo-slug]] for details.")
    store = MagicMock()
    store.read_page = MagicMock(return_value=page)
    store.page_lock = MagicMock(return_value=MagicMock(__enter__=MagicMock(return_value=None), __exit__=MagicMock(return_value=False)))
    store.write_page = MagicMock()

    ctx, events = _make_ctx(store=store)
    result = await tool_apply_link_fixes(
        ctx, "page-a", [{"old_ref": "typo-slug", "new_ref": "correct-slug"}]
    )

    assert result["status"] == "success"
    assert result["changes"] == 1
    store.write_page.assert_called_once()
    assert any(e["event"] == "tool_progress" for e in events)


async def test_apply_link_fixes_page_not_found():
    """Returns error when the page slug does not exist."""
    store = MagicMock()
    store.read_page = MagicMock(return_value=None)

    ctx, _ = _make_ctx(store=store)
    result = await tool_apply_link_fixes(ctx, "missing", [{"old_ref": "x", "new_ref": "y"}])

    assert result["status"] == "error"
    assert "not found" in result["error"]


async def test_apply_link_fixes_no_changes():
    """Returns success with changes=0 when old_ref is not found in content."""
    store = MagicMock()
    store.read_page = MagicMock(return_value=_make_page("No wikilinks here."))
    store.page_lock = MagicMock(return_value=MagicMock(__enter__=MagicMock(return_value=None), __exit__=MagicMock(return_value=False)))

    ctx, _ = _make_ctx(store=store)
    result = await tool_apply_link_fixes(ctx, "page-a", [{"old_ref": "ghost", "new_ref": "target"}])

    assert result["status"] == "success"
    assert result["changes"] == 0
    store.write_page.assert_not_called() if hasattr(store, "write_page") else None


# ---------------------------------------------------------------------------
# Test 7: confirm timeout
# ---------------------------------------------------------------------------

async def test_confirm_tool_timeout():
    """asyncio.TimeoutError inside wait_for → confirmed=False."""
    ctx, _ = _make_ctx()

    async def _fake_wait_for(coro, timeout):
        coro.close()  # prevent "coroutine never awaited" warning
        raise asyncio.TimeoutError

    with patch("synthadoc.agents.workflows._tools.asyncio.wait_for", _fake_wait_for):
        result = await tool_confirm(ctx, "Are you sure?")
    assert result["confirmed"] is False


# ---------------------------------------------------------------------------
# Test 8: ingest_source outside wiki root
# ---------------------------------------------------------------------------

async def test_ingest_source_allows_paths_outside_wiki_root(tmp_path):
    """Paths outside wiki_root are allowed when the server is configured with
    allow_external_paths=true (a server-side deployment setting, not a per-request flag).
    A missing file still returns an error (file-not-found), not a path error.
    """
    wiki_root = tmp_path / "wiki"
    outside = tmp_path / "elsewhere" / "file.md"  # absolute but not under wiki_root (and missing)

    events: list = []

    async def _send(e, d):
        events.append({"event": e, "data": d})

    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=wiki_root,
        queue=MagicMock(),
        store=None,
        audit_db=None,
        send_sse_event=_send,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await tool_ingest_source(ctx, str(outside))
    # Must fail with "File not found", NOT "outside wiki root"
    assert "error" in result
    assert "outside wiki root" not in result["error"]
    assert "not found" in result["error"].lower() or "File not found" in result["error"]


# ---------------------------------------------------------------------------
# Test 9: ingest_source missing file
# ---------------------------------------------------------------------------

async def test_ingest_source_rejects_missing_file():
    """Non-existent source file → error key present."""
    queue = MagicMock()
    ctx, _ = _make_ctx(queue=queue)
    result = await tool_ingest_source(ctx, "/nonexistent_xyz_file_abc123.md")
    assert "error" in result


# ---------------------------------------------------------------------------
# Extra tests for coverage of tool_find_stale_pages, tool_run_lint,
# ingest happy path, and poll_job failed status.
# ---------------------------------------------------------------------------

async def test_tool_find_stale_pages_returns_wrapped_list():
    """tool_find_stale_pages wraps _resolve_stale_pages output in {"pages": [...]}."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(return_value=[])
    store = MagicMock()
    store.page_exists = MagicMock(return_value=True)
    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_stale_pages(ctx)
    assert "pages" in result
    assert result["pages"] == []


async def test_tool_find_stale_pages_returns_error_on_exception():
    """Exception inside _resolve_stale_pages → error key + empty pages list."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(side_effect=RuntimeError("db error"))
    store = MagicMock()
    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_stale_pages(ctx)
    assert "error" in result
    assert result["pages"] == []


async def test_tool_run_lint_enqueues_job():
    """tool_run_lint enqueues a lint job, polls it, and returns final status."""
    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="lint-001")
    completed_job = MagicMock()
    completed_job.status = JobStatus.COMPLETED
    queue.get_job = AsyncMock(return_value=completed_job)
    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_lint(ctx)
    assert result["status"] == "success"
    queue.enqueue.assert_called_once_with(
        "lint",
        {"scope": "all", "auto_resolve": False, "adversarial": False,
         "keep_warnings": True, "lifecycle": True},
        submitter=None,
    )


async def test_tool_run_lint_custom_scope():
    """tool_run_lint passes through a custom scope."""
    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="lint-002")
    completed_job = MagicMock()
    completed_job.status = JobStatus.COMPLETED
    queue.get_job = AsyncMock(return_value=completed_job)
    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_lint(ctx, scope="page-a")
    assert result["status"] == "success"
    queue.enqueue.assert_called_once_with(
        "lint",
        {"scope": "page-a", "auto_resolve": False, "adversarial": False,
         "keep_warnings": True, "lifecycle": True},
        submitter=None,
    )


async def test_ingest_source_enqueues_valid_file(tmp_path):
    """Valid in-root file → enqueued, polled, and success returned."""
    source_file = tmp_path / "raw" / "doc.md"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("hello")

    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="job-xyz")
    completed_job = MagicMock()
    completed_job.status = JobStatus.COMPLETED
    queue.get_job = AsyncMock(return_value=completed_job)

    events: list = []

    async def _send(e, d):
        events.append({"event": e, "data": d})

    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=queue,
        store=None,
        audit_db=None,
        send_sse_event=_send,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await tool_ingest_source(ctx, str(source_file))
    assert result["status"] == "success"
    assert result["job_id"] == "job-xyz"
    queue.enqueue.assert_called_once_with(
        "ingest", {"source": str(source_file), "force": True, "bust_cache": False},
        submitter=None,
    )
    queue.get_job.assert_called_once_with("job-xyz")


async def test_poll_job_returns_failed_for_dead_status():
    """DEAD terminal status → status=failed."""
    queue = MagicMock()
    job = MagicMock()
    job.status = JobStatus.DEAD
    queue.get_job = AsyncMock(return_value=job)

    ctx, _ = _make_ctx(queue=queue)
    result = await tool_poll_job(ctx, "job-dead")
    assert result["status"] == "failed"


async def test_poll_job_handles_none_job():
    """get_job returns None then COMPLETED → keeps polling."""
    queue = MagicMock()
    call_count = 0

    async def _get_job(job_id):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return None
        job = MagicMock()
        job.status = JobStatus.COMPLETED
        return job

    queue.get_job = _get_job
    sleep_calls: list = []

    async def _sleep(delay):
        sleep_calls.append(delay)

    ctx, _ = _make_ctx(queue=queue)
    with patch("synthadoc.agents.workflows._tools.asyncio.sleep", _sleep):
        result = await tool_poll_job(ctx, "job-none", timeout_seconds=120)

    assert result["status"] == "success"
    assert len(sleep_calls) == 1


async def test_ingest_source_rejects_nonexistent_relative_path():
    """Relative path that doesn't exist under wiki_root → 'File not found' error."""
    ctx, _ = _make_ctx()
    result = await tool_ingest_source(ctx, "relative/path/file.md")
    assert "error" in result
    assert "not found" in result["error"].lower()


async def test_poll_job_returns_failed_on_queue_error():
    """Queue.get_job raising → status=failed with error message."""
    queue = MagicMock()
    queue.get_job = AsyncMock(side_effect=RuntimeError("db unavailable"))
    ctx, _ = _make_ctx(queue=queue)
    result = await tool_poll_job(ctx, "job-err", timeout_seconds=120)
    assert result["status"] == "failed"
    assert "db unavailable" in result["message"]


async def test_confirm_returns_false_when_send_sse_raises():
    """send_sse_event raising → confirmed=False, registry cleaned up."""
    async def _bad_send(e, d):
        raise RuntimeError("stream closed")

    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=Path("/wiki"),
        queue=None, store=None, audit_db=None,
        send_sse_event=_bad_send,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await tool_confirm(ctx, "Proceed?")
    assert result["confirmed"] is False
    assert "s1" not in ctx.confirm_registry


async def test_confirm_cleanup_on_timeout():
    """Registry entries are cleaned up even on TimeoutError."""
    ctx, _ = _make_ctx()

    async def _fake_wait_for(coro, timeout):
        coro.close()  # prevent "coroutine never awaited" warning
        raise asyncio.TimeoutError

    with patch("synthadoc.agents.workflows._tools.asyncio.wait_for", _fake_wait_for):
        await tool_confirm(ctx, "OK?")
    assert "s1" not in ctx.confirm_registry
    assert "s1" not in ctx.confirm_result_registry


# ---------------------------------------------------------------------------
# _resolve_source_path helper
# ---------------------------------------------------------------------------

def test_resolve_source_path_absolute(tmp_path):
    """Absolute paths are returned unchanged."""
    p = str(tmp_path / "file.md")
    assert _resolve_source_path(tmp_path, p) == p


def test_resolve_source_path_relative_direct(tmp_path):
    """Relative path found directly under wiki_root → wiki_root / raw_file."""
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "a.md").write_text("x")
    result = _resolve_source_path(tmp_path, "raw/a.md")
    assert result == str(tmp_path / "raw" / "a.md")


def test_resolve_source_path_relative_raw_sources_fallback(tmp_path):
    """Relative path not found at wiki_root → retried under wiki_root/raw_sources/."""
    (tmp_path / "raw_sources" / "sub").mkdir(parents=True)
    (tmp_path / "raw_sources" / "sub" / "b.txt").write_text("x")
    result = _resolve_source_path(tmp_path, "sub/b.txt")
    assert result == str(tmp_path / "raw_sources" / "sub" / "b.txt")


# ---------------------------------------------------------------------------
# tool_find_page_source
# ---------------------------------------------------------------------------

async def test_find_page_source_happy_path(tmp_path):
    """Known slug with an absolute source path → slug and source_path returned."""
    src = tmp_path / "doc.md"
    src.write_text("content")

    store = MagicMock()
    source = MagicMock()
    source.file = str(src)
    page = MagicMock()
    page.sources = [source]
    store.read_page = MagicMock(return_value=page)

    ctx, events = _make_ctx(store=store)
    result = await tool_find_page_source(ctx, "my-slug")

    # source is outside wiki_root (/wiki) → falls back to filename only
    assert result == {"slug": "my-slug", "source_path": "doc.md"}
    assert any(e["event"] == "tool_progress" for e in events)


async def test_find_page_source_unknown_slug():
    """Unknown slug → error dict."""
    store = MagicMock()
    store.read_page = MagicMock(return_value=None)
    ctx, _ = _make_ctx(store=store)
    result = await tool_find_page_source(ctx, "no-such-page")
    assert "error" in result
    assert "no-such-page" in result["error"]


async def test_find_page_source_no_sources_returns_candidates_when_raw_sources_exist(tmp_path):
    """Template-scaffolded page (empty sources) with raw_sources/ files → candidates list returned."""
    raw_dir = tmp_path / "raw_sources" / "brand"
    raw_dir.mkdir(parents=True)
    (raw_dir / "template-brand-brief.md").write_text("brand content")
    (tmp_path / "raw_sources" / "content").mkdir()
    (tmp_path / "raw_sources" / "content" / "template-content-calendar.md").write_text("content")

    store = MagicMock()
    page = MagicMock()
    page.sources = []
    store.read_page = MagicMock(return_value=page)

    ctx, _ = _make_ctx(store=store)
    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=None,
        store=store,
        audit_db=None,
        send_sse_event=ctx.send_sse_event,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await tool_find_page_source(ctx, "messaging")

    assert "error" in result
    assert "candidates" in result
    assert len(result["candidates"]) == 2
    assert all("raw_sources" in c for c in result["candidates"])


async def test_find_page_source_no_sources_slug_match_sorts_first(tmp_path):
    """When a candidate's stem contains the slug, it sorts first."""
    raw_dir = tmp_path / "raw_sources"
    (raw_dir / "brand").mkdir(parents=True)
    (raw_dir / "brand" / "template-brand-brief.md").write_text("brand")
    (raw_dir / "messaging").mkdir()
    (raw_dir / "messaging" / "messaging-guide.md").write_text("messaging")

    store = MagicMock()
    page = MagicMock()
    page.sources = []
    store.read_page = MagicMock(return_value=page)

    ctx_base, _ = _make_ctx(store=store)
    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=None,
        store=store,
        audit_db=None,
        send_sse_event=ctx_base.send_sse_event,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await tool_find_page_source(ctx, "messaging")

    assert "candidates" in result
    first = result["candidates"][0]
    assert "messaging-guide" in first


async def test_find_page_source_no_sources_no_raw_dir_returns_plain_error(tmp_path):
    """Empty sources with no raw_sources/ dir → plain error with no candidates key."""
    store = MagicMock()
    page = MagicMock()
    page.sources = []
    store.read_page = MagicMock(return_value=page)

    ctx_base, _ = _make_ctx(store=store)
    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=None,
        store=store,
        audit_db=None,
        send_sse_event=ctx_base.send_sse_event,
        confirm_registry={},
        confirm_result_registry={},
    )
    result = await tool_find_page_source(ctx, "messaging")

    assert "error" in result
    assert "candidates" not in result


async def test_get_page_states_returns_state_for_each_slug():
    """tool_get_page_states maps each slug to its current lifecycle state."""
    audit_db = MagicMock()
    audit_db.get_page_state = AsyncMock(side_effect=lambda slug: {
        "slug": slug, "state": "active" if slug == "page-a" else "stale",
        "updated_at": "2026-01-01", "triggered_by": "lint",
    })
    ctx, events = _make_ctx(audit_db=audit_db)
    result = await tool_get_page_states(ctx, ["page-a", "page-b"])
    assert result == {"pages": [{"slug": "page-a", "state": "active"}, {"slug": "page-b", "state": "stale"}]}
    assert any(e["event"] == "tool_progress" for e in events)


async def test_get_page_states_returns_unknown_when_no_db_row():
    """Slug with no page_states row → state='unknown'."""
    audit_db = MagicMock()
    audit_db.get_page_state = AsyncMock(return_value=None)
    ctx, _ = _make_ctx(audit_db=audit_db)
    result = await tool_get_page_states(ctx, ["ghost-page"])
    assert result == {"pages": [{"slug": "ghost-page", "state": "unknown"}]}


async def test_get_page_states_handles_db_exception_gracefully():
    """DB error for a slug → state='unknown', no exception raised."""
    audit_db = MagicMock()
    audit_db.get_page_state = AsyncMock(side_effect=RuntimeError("db error"))
    ctx, _ = _make_ctx(audit_db=audit_db)
    result = await tool_get_page_states(ctx, ["some-page"])
    assert result == {"pages": [{"slug": "some-page", "state": "unknown"}]}


async def test_get_page_states_empty_slugs_list():
    """Empty slug list → empty pages list."""
    ctx, _ = _make_ctx()
    result = await tool_get_page_states(ctx, [])
    assert result == {"pages": []}


async def test_find_page_source_no_sources():
    """Page with empty sources list → error dict."""
    store = MagicMock()
    page = MagicMock()
    page.sources = []
    store.read_page = MagicMock(return_value=page)
    ctx, _ = _make_ctx(store=store)
    result = await tool_find_page_source(ctx, "no-source-page")
    assert "error" in result


# ---------------------------------------------------------------------------
# _resolve_source_path — URL passthrough (line 47)
# ---------------------------------------------------------------------------

def test_resolve_source_path_url_is_returned_unchanged():
    """HTTP and HTTPS URLs are returned as-is without any path manipulation."""
    url = "https://example.com/article"
    assert _resolve_source_path(Path("/wiki"), url) == url

    http_url = "http://example.com/page"
    assert _resolve_source_path(Path("/wiki"), http_url) == http_url


# ---------------------------------------------------------------------------
# tool_ingest_source — URL enqueue path (line 136) and failure branches
# ---------------------------------------------------------------------------

async def test_ingest_source_url_enqueues_and_succeeds():
    """URL source_path → label=URL, enqueue called, returns success on COMPLETED job."""
    url = "https://example.com/doc"
    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="job-url-1")
    completed_job = MagicMock()
    completed_job.status = JobStatus.COMPLETED
    queue.get_job = AsyncMock(return_value=completed_job)

    ctx, _ = _make_ctx(queue=queue)
    result = await tool_ingest_source(ctx, url)
    assert result["status"] == "success"
    call_kwargs = queue.enqueue.call_args[0]
    assert call_kwargs[1]["source"] == url


async def test_ingest_source_all_retries_fail_returns_error(tmp_path):
    """All enqueue attempts raise → error key returned; sleep is called for non-zero delays."""
    source_file = tmp_path / "doc.md"
    source_file.write_text("content")

    queue = MagicMock()
    queue.enqueue = AsyncMock(side_effect=RuntimeError("queue down"))

    ctx, _ = _make_ctx(queue=queue)
    with patch("synthadoc.agents.workflows._tools.asyncio.sleep", AsyncMock()):
        result = await tool_ingest_source(ctx, str(source_file))

    assert "error" in result
    assert "queue down" in result["error"]


async def test_ingest_source_queue_full_returns_error(tmp_path):
    """QueueFull from the cap (step 8, 4.4) fails immediately with a clear message,
    not retried like a transient error (review: William) — retrying within one tool
    call won't help, since the cap won't clear in the few seconds of retry delay."""
    from synthadoc.core.queue import QueueFull
    source_file = tmp_path / "doc.md"
    source_file.write_text("content")

    queue = MagicMock()
    queue.enqueue = AsyncMock(side_effect=QueueFull("api_key:busy"))

    ctx, _ = _make_ctx(queue=queue)
    with patch("synthadoc.agents.workflows._tools.asyncio.sleep", AsyncMock()) as mock_sleep:
        result = await tool_ingest_source(ctx, str(source_file))

    assert "error" in result
    assert "pending-job limit" in result["error"]
    queue.enqueue.assert_awaited_once()  # no retry — QueueFull fails fast
    mock_sleep.assert_not_awaited()


async def test_ingest_source_failed_poll_returns_failed_status(tmp_path):
    """Enqueue succeeds but job ends with DEAD status → failure SSE progress and failed result."""
    source_file = tmp_path / "doc.md"
    source_file.write_text("content")

    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="job-fail-1")
    dead_job = MagicMock()
    dead_job.status = JobStatus.DEAD
    queue.get_job = AsyncMock(return_value=dead_job)

    ctx, events = _make_ctx(queue=queue)
    result = await tool_ingest_source(ctx, str(source_file))

    assert result["status"] == "failed"
    progress_msgs = [e["data"]["message"] for e in events if e["event"] == "tool_progress"
                     and e["data"].get("tool") == "ingest_source"]
    assert any("✗" in m or "failed" in m.lower() for m in progress_msgs)


async def test_ingest_source_timeout_poll_emits_timed_out_message(tmp_path):
    """Poll times out → status=timeout and SSE progress message says 'timed out'."""
    source_file = tmp_path / "doc.md"
    source_file.write_text("content")

    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="job-timeout-1")

    ctx, events = _make_ctx(queue=queue)
    timeout_result = {"status": "timeout", "message": "Job job-timeout-1 timed out after 300s"}
    with patch("synthadoc.agents.workflows._tools.tool_poll_job", AsyncMock(return_value=timeout_result)):
        result = await tool_ingest_source(ctx, str(source_file))

    assert result["status"] == "timeout"
    progress_msgs = [e["data"]["message"] for e in events if e["event"] == "tool_progress"
                     and e["data"].get("tool") == "ingest_source"]
    assert any("timed out" in m for m in progress_msgs)


# ---------------------------------------------------------------------------
# tool_run_lint — enqueue failure branch (lines 255-256)
# ---------------------------------------------------------------------------

async def test_tool_run_lint_returns_error_when_enqueue_fails():
    """Queue.enqueue raising → error key returned."""
    queue = MagicMock()
    queue.enqueue = AsyncMock(side_effect=RuntimeError("queue unavailable"))
    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_lint(ctx)
    assert "error" in result
    assert "queue unavailable" in result["error"]


async def test_tool_run_lint_queue_full_returns_error(tmp_path):
    """QueueFull (step 8, 4.4) surfaces through the same error path as any other
    enqueue failure."""
    from synthadoc.core.queue import QueueFull
    queue = MagicMock()
    queue.enqueue = AsyncMock(side_effect=QueueFull("api_key:busy"))
    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_lint(ctx)
    assert "error" in result
    assert "pending-job limit" in result["error"]


# ---------------------------------------------------------------------------
# tool_get_lint_report (lines 276-301)
# ---------------------------------------------------------------------------

async def test_tool_get_lint_report_returns_full_structure():
    """Returns last_run, contradicted_pages, adversarial_warnings, orphan_slugs."""
    audit_db = MagicMock()
    audit_db.get_last_lint_summary = AsyncMock(return_value={
        "timestamp": "2026-07-01T10:00:00",
        "dangling_removed": 2,
        "orphans": 1,
        "contradictions_resolved": 0,
        "contradictions_flagged": 1,
    })
    audit_db.get_live_page_states = AsyncMock(return_value=[
        {"slug": "page-c", "state": "contradicted", "updated_at": "2026-07-01T09:00:00"},
        {"slug": "page-a", "state": "active", "updated_at": "2026-07-01"},
    ])

    store = MagicMock()
    store.page_exists = MagicMock(return_value=True)
    store.list_pages = MagicMock(return_value=["page-a", "page-c"])

    warned_page = MagicMock()
    warned_page.lint_warnings = ["adversarial content detected"]
    warned_page.orphan = False
    warned_page.content = "Clean content, no citations."
    warned_page.sources = []
    warned_page.status = "active"

    orphan_page = MagicMock()
    orphan_page.lint_warnings = []
    orphan_page.orphan = True
    orphan_page.content = "Another clean page."
    orphan_page.sources = []
    orphan_page.status = "contradicted"
    orphan_page.contradiction_note = None

    def _read(slug):
        return warned_page if slug == "page-a" else orphan_page

    store.read_page = MagicMock(side_effect=_read)

    ctx, events = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_get_lint_report(ctx)

    assert "last_run" in result
    assert result["last_run"]["dangling_removed"] == 2
    assert any(p["slug"] == "page-c" for p in result["contradicted_pages"])
    assert any(p["slug"] == "page-a" for p in result["adversarial_warnings"])
    assert "page-c" in result["orphan_slugs"]
    assert any(e["event"] == "tool_progress" for e in events)


async def test_tool_get_lint_report_surfaces_unresolved_note():
    """contradicted_pages must include unresolved_note so the chat report can
    explain WHY a page is still contradicted (issue #584) instead of just
    that it is."""
    audit_db = MagicMock()
    audit_db.get_last_lint_summary = AsyncMock(return_value={})
    audit_db.get_live_page_states = AsyncMock(return_value=[
        {"slug": "spacing-effect", "state": "contradicted", "updated_at": "2026-07-01T09:00:00"},
    ])

    store = MagicMock()
    store.page_exists = MagicMock(return_value=True)
    store.list_pages = MagicMock(return_value=["spacing-effect"])

    page = MagicMock()
    page.lint_warnings = ["claim 1", "claim 2", "claim 3"]
    page.orphan = False
    page.content_health_issues = []
    page.content = "Disputed content."
    page.sources = []
    page.status = "contradicted"
    page.contradiction_note = "A newer source disagrees."   # a source conflict, not a hold
    page.unresolved_note = (
        "Auto-resolve skipped: the adversarial check flagged 3 claim(s) on "
        "this page (threshold 2). Fix them, then run lint again."
    )
    store.read_page = MagicMock(return_value=page)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_get_lint_report(ctx)

    entry = next(p for p in result["contradicted_pages"] if p["slug"] == "spacing-effect")
    assert entry["unresolved_note"] == page.unresolved_note


async def test_tool_get_lint_report_with_no_audit_db():
    """When audit_db is None, returns empty last_run and empty lists."""
    store = MagicMock()
    store.list_pages = MagicMock(return_value=[])

    ctx, _ = _make_ctx(store=store)
    result = await tool_get_lint_report(ctx)

    assert result["last_run"] == {}
    assert result["contradicted_pages"] == []
    assert result["adversarial_warnings"] == []
    assert result["orphan_slugs"] == []


async def test_tool_get_lint_report_lists_short_sections_per_page():
    """thin_section issues are returned per page with their descriptions;
    other content-health issue types are left out."""
    store = MagicMock()
    store.list_pages = MagicMock(return_value=["thin-page", "clean-page"])

    thin_page = MagicMock()
    thin_page.lint_warnings = []
    thin_page.orphan = False
    thin_page.content = "Short page."
    thin_page.sources = []
    thin_page.content_health_issues = [
        {"type": "thin_section", "location": "Origins",
         "description": "Section '## Origins' has only 12 words (min 50)"},
        {"type": "duplicate_section", "location": "History",
         "description": "Section 'History' appears 2 times"},
        {"type": "thin_section", "location": "Legacy",
         "description": "Section '## Legacy' has only 30 words (min 50)"},
    ]
    clean_page = MagicMock()
    clean_page.lint_warnings = []
    clean_page.orphan = False
    clean_page.content = "Clean page."
    clean_page.sources = []
    clean_page.content_health_issues = []
    store.read_page = MagicMock(side_effect=lambda s: thin_page if s == "thin-page" else clean_page)

    ctx, _ = _make_ctx(store=store)
    result = await tool_get_lint_report(ctx)

    assert result["thin_section_pages"] == [{
        "slug": "thin-page",
        "count": 2,
        "sections": [
            "Section '## Origins' has only 12 words (min 50)",
            "Section '## Legacy' has only 30 words (min 50)",
        ],
    }]


# ---------------------------------------------------------------------------
# tool_find_broken_wikilinks — page with no content branch (line 403)
# ---------------------------------------------------------------------------

async def test_find_broken_wikilinks_skips_page_with_none_content():
    """Active page whose read_page returns None is skipped silently."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "null-page", "state": "active"}]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["real-slug"])
    store.read_page = MagicMock(return_value=None)
    store.page_exists = MagicMock(return_value=True)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx)

    assert result["total_broken"] == 0
    assert result["pages"] == []


async def test_find_broken_wikilinks_skips_page_with_empty_content():
    """Active page with empty content string is skipped silently."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "empty-page", "state": "active"}]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["real-slug"])
    empty_page = MagicMock()
    empty_page.content = ""
    store.read_page = MagicMock(return_value=empty_page)
    store.page_exists = MagicMock(return_value=True)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx)

    assert result["total_broken"] == 0


# ---------------------------------------------------------------------------
# tool_find_broken_wikilinks — single-page mode (lines 433-434, 454, 483)
# ---------------------------------------------------------------------------

async def test_find_broken_wikilinks_single_page_mode_active():
    """Single-page mode returns results scoped to the requested active slug."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[
            {"slug": "target-page", "state": "active"},
            {"slug": "other-page",  "state": "active"},
        ]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["target-page", "other-page"])
    store.page_exists = MagicMock(return_value=True)

    target = MagicMock()
    target.content = "Link to [[totally-nonexistent-slug]] here."
    target.title = "Target Title"
    store.read_page = MagicMock(return_value=target)

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx, page_slug="target-page")

    # Single-page mode must include a page_title in the result
    assert "page_title" in result
    assert result["page_title"] == "Target Title"
    # Only the target was scanned
    assert result["scanned"] == 1
    assert result["total_broken"] == 1


async def test_find_broken_wikilinks_single_page_mode_inactive_returns_empty():
    """Single-page mode returns empty result when the requested slug is inactive."""
    audit_db = MagicMock()
    audit_db.get_live_page_states = AsyncMock(
        return_value=[{"slug": "inactive-page", "state": "stale"}]
    )
    store = MagicMock()
    store.all_slugs = MagicMock(return_value=["inactive-page"])
    store.page_exists = MagicMock(return_value=True)
    store.read_page = MagicMock()

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    result = await tool_find_broken_wikilinks(ctx, page_slug="inactive-page")

    assert result["total_broken"] == 0
    assert result["pages"] == []
    assert result["scanned"] == 0


# ---------------------------------------------------------------------------
# tool_apply_link_fixes — empty old_ref skip branch (line 458)
# ---------------------------------------------------------------------------

async def test_apply_link_fixes_skips_fix_with_empty_old_ref():
    """Fixes whose old_ref is empty string are silently skipped (no changes)."""
    page = _make_page("See [[valid-link]] here.")
    store = MagicMock()
    store.read_page = MagicMock(return_value=page)

    ctx, _ = _make_ctx(store=store)
    result = await tool_apply_link_fixes(
        ctx, "page-a", [{"old_ref": "", "new_ref": "something"}]
    )

    assert result["status"] == "success"
    assert result["changes"] == 0


# ---------------------------------------------------------------------------
# tool_get_scaffold_preview (lines 489-506)
# ---------------------------------------------------------------------------

async def test_tool_get_scaffold_preview_returns_domain_and_standard_files(tmp_path):
    """Returns domain from ctx and lists the five standard scaffold files."""
    wiki_sub = tmp_path / "wiki"
    wiki_sub.mkdir()

    ctx, events = _make_ctx()
    # Rebuild ctx with real tmp_path and domain
    events2: list = []

    async def _send(e, d):
        events2.append({"event": e, "data": d})

    from synthadoc.agents.workflows._base import WorkflowContext
    ctx2 = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=None, store=None, audit_db=None,
        send_sse_event=_send,
        confirm_registry={}, confirm_result_registry={},
        domain="History",
    )

    result = await tool_get_scaffold_preview(ctx2)

    assert result["domain"] == "History"
    files = result["files_to_overwrite"]
    assert any("index.md" in f for f in files)
    assert any("purpose.md" in f for f in files)
    assert any("AGENTS.md" in f for f in files)
    assert any(e["event"] == "tool_progress" for e in events2)


async def test_tool_get_scaffold_preview_includes_routing_when_present(tmp_path):
    """ROUTING.md is appended to files_to_overwrite only when it already exists."""
    routing = tmp_path / "ROUTING.md"
    routing.write_text("# Routing")

    events: list = []

    async def _send(e, d):
        events.append({"event": e, "data": d})

    from synthadoc.agents.workflows._base import WorkflowContext
    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=None, store=None, audit_db=None,
        send_sse_event=_send,
        confirm_registry={}, confirm_result_registry={},
        domain="Science",
    )

    result = await tool_get_scaffold_preview(ctx)

    assert any("ROUTING.md" in f for f in result["files_to_overwrite"])


async def test_tool_get_scaffold_preview_defaults_domain_when_empty(tmp_path):
    """When ctx.domain is empty string, 'General' is used as the domain."""
    events: list = []

    async def _send(e, d):
        events.append({"event": e, "data": d})

    from synthadoc.agents.workflows._base import WorkflowContext
    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=tmp_path,
        queue=None, store=None, audit_db=None,
        send_sse_event=_send,
        confirm_registry={}, confirm_result_registry={},
        domain="",
    )

    result = await tool_get_scaffold_preview(ctx)
    assert result["domain"] == "General"


# ---------------------------------------------------------------------------
# tool_run_scaffold (lines 519-547)
# ---------------------------------------------------------------------------

@patch("synthadoc.agents.workflows._tools.scaffold_output_paths",
       return_value=[Path("/wiki/index.md"), Path("/wiki/purpose.md")])
@patch("synthadoc.agents.workflows._tools.tool_confirm",
       new_callable=AsyncMock, return_value={"confirmed": True})
async def test_tool_run_scaffold_success(mock_confirm, mock_paths):
    """Confirmed by user, enqueue succeeds, job completes → success with job result."""
    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="scaffold-job-1")

    completed_job = MagicMock()
    completed_job.status = JobStatus.COMPLETED
    completed_job.result = {"categories_updated": 5, "routing_regenerated": True}
    queue.get_job = AsyncMock(return_value=completed_job)

    ctx, events = _make_ctx(queue=queue)
    result = await tool_run_scaffold(ctx, "Computing")

    assert result["status"] == "success"
    assert result["domain"] == "Computing"
    assert result["categories_updated"] == 5
    assert result["routing_regenerated"] is True
    assert any(e["event"] == "tool_progress" for e in events)
    mock_confirm.assert_awaited_once()


@patch("synthadoc.agents.workflows._tools.scaffold_output_paths",
       return_value=[Path("/wiki/index.md")])
@patch("synthadoc.agents.workflows._tools.tool_confirm",
       new_callable=AsyncMock, return_value={"confirmed": False})
async def test_tool_run_scaffold_cancelled_when_user_declines(mock_confirm, mock_paths):
    """User declines the confirmation dialog → cancelled status, enqueue never called."""
    queue = MagicMock()
    queue.enqueue = AsyncMock()

    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_scaffold(ctx, "Computing")

    assert result["status"] == "cancelled"
    assert "cancelled" in result.get("message", "").lower()
    queue.enqueue.assert_not_awaited()


@patch("synthadoc.agents.workflows._tools.scaffold_output_paths",
       return_value=[Path("/wiki/index.md")])
@patch("synthadoc.agents.workflows._tools.tool_confirm",
       new_callable=AsyncMock, return_value={"confirmed": True})
async def test_tool_run_scaffold_returns_error_when_enqueue_fails(mock_confirm, mock_paths):
    """Confirmed, but queue.enqueue raising → error key returned immediately."""
    queue = MagicMock()
    queue.enqueue = AsyncMock(side_effect=RuntimeError("scaffold queue full"))

    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_scaffold(ctx, "Science")

    assert "error" in result
    assert "scaffold queue full" in result["error"]


@patch("synthadoc.agents.workflows._tools.scaffold_output_paths",
       return_value=[Path("/wiki/index.md")])
@patch("synthadoc.agents.workflows._tools.tool_confirm",
       new_callable=AsyncMock, return_value={"confirmed": True})
async def test_tool_run_scaffold_queue_full_returns_error(mock_confirm, mock_paths):
    """QueueFull (step 8, 4.4) surfaces through the same error path as any other
    enqueue failure."""
    from synthadoc.core.queue import QueueFull
    queue = MagicMock()
    queue.enqueue = AsyncMock(side_effect=QueueFull("api_key:busy"))

    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_scaffold(ctx, "Science")

    assert "error" in result
    assert "pending-job limit" in result["error"]


@patch("synthadoc.agents.workflows._tools.scaffold_output_paths",
       return_value=[Path("/wiki/index.md")])
@patch("synthadoc.agents.workflows._tools.tool_confirm",
       new_callable=AsyncMock, return_value={"confirmed": True})
async def test_tool_run_scaffold_returns_poll_result_when_job_fails(mock_confirm, mock_paths):
    """Confirmed, job ends with DEAD status → poll_result returned without scaffold result."""
    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="scaffold-dead-1")

    dead_job = MagicMock()
    dead_job.status = JobStatus.DEAD
    queue.get_job = AsyncMock(return_value=dead_job)

    ctx, _ = _make_ctx(queue=queue)
    result = await tool_run_scaffold(ctx, "History")

    assert result.get("status") == "failed"


@patch("synthadoc.agents.workflows._tools.scaffold_output_paths",
       return_value=[Path("/wiki/index.md")])
@patch("synthadoc.agents.workflows._tools.tool_confirm",
       new_callable=AsyncMock, return_value={"confirmed": True})
async def test_tool_run_scaffold_handles_get_job_exception_after_poll(mock_confirm, mock_paths):
    """Confirmed, second get_job call raises → exception swallowed, defaults returned."""
    queue = MagicMock()
    queue.enqueue = AsyncMock(return_value="scaffold-exc-1")

    call_count = 0

    async def _get_job(job_id):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            job = MagicMock()
            job.status = JobStatus.COMPLETED
            return job
        raise RuntimeError("db gone after poll")

    queue.get_job = _get_job

    ctx, events = _make_ctx(queue=queue)
    result = await tool_run_scaffold(ctx, "Art")

    assert result["status"] == "success"
    assert result["categories_updated"] == 0
    assert result["routing_regenerated"] is False


# ---------------------------------------------------------------------------
# _load_gate_threshold — config file paths (lines 843-847)
# ---------------------------------------------------------------------------

def test_load_gate_threshold_returns_value_from_config(tmp_path):
    """_load_gate_threshold reads adversarial_gate_threshold from a valid config.toml."""
    cfg_dir = tmp_path / ".synthadoc"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text(
        "[lint]\nadversarial_gate_threshold = 5\nadversarial_max_per_page = 5\n",
        encoding="utf-8",
    )
    result = _load_gate_threshold(tmp_path)
    assert result == 5


def test_load_gate_threshold_returns_none_for_malformed_config(tmp_path):
    """_load_gate_threshold returns None when the config file is unparseable (lines 846-847)."""
    cfg_dir = tmp_path / ".synthadoc"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text("not toml = {{{", encoding="utf-8")
    result = _load_gate_threshold(tmp_path)
    assert result is None


def test_load_gate_threshold_returns_none_when_no_config(tmp_path):
    """_load_gate_threshold returns None when config.toml does not exist."""
    result = _load_gate_threshold(tmp_path)
    assert result is None


# ---------------------------------------------------------------------------
# tool_transition_lifecycle — audit_db exception is swallowed (lines 1034-1035)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_transition_lifecycle_set_page_state_exception_is_swallowed(tmp_path):
    """set_page_state DB failure does not abort tool_transition_lifecycle (lines 1034-1035)."""
    from synthadoc.agents.workflows._tools import tool_transition_lifecycle_state as tool_transition_lifecycle
    from synthadoc.storage.wiki import WikiPage, WikiStorage

    store = WikiStorage(tmp_path)
    page = WikiPage(
        title="P", tags=[], content="Body.", status="active",
        confidence="high", sources=[],
    )
    store.write_page("my-page", page)

    audit_db = MagicMock()
    audit_db.set_page_state = AsyncMock(side_effect=RuntimeError("DB down"))
    audit_db.record_lifecycle_event = AsyncMock()

    ctx, _ = _make_ctx(audit_db=audit_db, store=store)
    ctx.wiki_root = tmp_path

    result = await tool_transition_lifecycle(
        ctx,
        slug="my-page",
        to_state="stale",
        reason="test forced stale",
    )
    assert result["success"] is True
    # set_page_state raised but the result is still success
    audit_db.set_page_state.assert_awaited_once()


# ---------------------------------------------------------------------------
# WorkflowContext.cost_label
# ---------------------------------------------------------------------------

def test_cost_label_api_provider_formats_dollars():
    ctx, _ = _make_ctx()
    # Default: is_cli_provider=False → dollar amount
    assert ctx.cost_label(0.06) == "~$0.06"
    assert ctx.cost_label(1.23456) == "~$1.23"


def test_cost_label_cli_provider_returns_subscription_note():
    ctx, _ = _make_ctx()
    ctx.is_cli_provider = True
    assert ctx.cost_label(0.06) == "Covered by coding tool subscription"
    assert ctx.cost_label(0.0) == "Covered by coding tool subscription"


# ── _format_cr_summary / tool_format_summary ──────────────────────────────────

from synthadoc.agents.workflows.tools.contradiction_resolver_tools import (  # noqa: E402
    _format_cr_summary,
    tool_format_summary,
)


def test_format_cr_summary_per_item_newlines():
    """Each fixed/unresolved/skipped item must appear on its own line, not inline."""
    fixed = [
        {"slug": "alan-turing", "note": "Stale metadata; lint passed"},
        {"slug": "grace-hopper", "note": "Strategy 1 applied; lint passed"},
    ]
    unresolved = [{"slug": "bad-page", "reason": "lint still failing (2 warnings)"}]
    skipped = ["skipped-page"]
    wiki_status = {"active": 3, "contradicted": 0}

    text = _format_cr_summary(fixed, unresolved, skipped, wiki_status)

    # Each slug must appear on its own line (not all on one line separated by •)
    lines = text.splitlines()
    alan_lines = [l for l in lines if "alan-turing" in l]
    grace_lines = [l for l in lines if "grace-hopper" in l]
    bad_lines   = [l for l in lines if "bad-page" in l]
    skip_lines  = [l for l in lines if "skipped-page" in l]

    assert len(alan_lines) == 1,  "alan-turing must appear on exactly one line"
    assert len(grace_lines) == 1, "grace-hopper must appear on exactly one line"
    assert len(bad_lines) == 1,   "bad-page must appear on exactly one line"
    assert len(skip_lines) == 1,  "skipped-page must appear on exactly one line"

    # Counts in headers
    assert "✅ Fixed (2):" in text
    assert "⚠ Unresolved (1):" in text
    assert "⏭ Skipped (1):" in text

    # Wiki status line
    assert "Wiki status (live):" in text
    assert "active: 3" in text


def test_format_cr_summary_empty_sections_show_none():
    """Empty fixed/unresolved/skipped sections render '(none)' on their own line."""
    text = _format_cr_summary([], [], [], {"active": 5})
    assert "✅ Fixed (0):" in text
    assert "⚠ Unresolved (0):" in text
    assert "⏭ Skipped (0):" in text
    assert text.count("- (none)") == 3


def test_format_cr_summary_filters_tool_message_keys():
    """'tool' and 'message' keys from wiki_status are excluded from the status line."""
    wiki_status = {"tool": "get_wiki_status", "message": "ok", "active": 2, "stale": 0}
    text = _format_cr_summary([], [], [], wiki_status)
    assert "tool:" not in text
    assert "message:" not in text
    assert "active: 2" in text


@pytest.mark.asyncio
async def test_tool_format_summary_emits_sse_events():
    """tool_format_summary fetches wiki status, emits token+final_text, returns dict."""
    ctx = MagicMock(spec=WorkflowContext)
    ctx.send_sse_event = AsyncMock()

    fixed = [{"slug": "page-a", "note": "Strategy 1 applied"}]
    unresolved: list = []
    skipped: list = []

    with patch(
        "synthadoc.agents.workflows._tools.tool_get_wiki_status",
        new=AsyncMock(return_value={"active": 1, "contradicted": 0}),
    ):
        result = await tool_format_summary(ctx, fixed, unresolved, skipped)

    assert result["status"] == "success"
    assert "page-a" in result["summary"]

    # Must have emitted token and final_text via ctx.send_sse_event
    calls = {call.args[0] for call in ctx.send_sse_event.call_args_list}
    assert "token" in calls, "Expected a 'token' SSE event"
    assert "final_text" in calls, "Expected a 'final_text' SSE event"


# ---------------------------------------------------------------------------
# tool_propose_and_apply — heading/text-loss invariant checks (Task 4)
# ---------------------------------------------------------------------------

def _confirming_store(content: str):
    page = MagicMock()
    page.content = content
    page.contradiction_note = None
    page.last_fix_record = None  # explicit — a bare MagicMock attribute is truthy by default
    store = MagicMock()
    store.read_page = MagicMock(return_value=page)
    store.write_page = MagicMock()
    store.page_lock = MagicMock()
    store.page_lock.return_value.__enter__ = MagicMock(return_value=None)
    store.page_lock.return_value.__exit__ = MagicMock(return_value=None)
    return store, page


async def _auto_confirm(ctx, confirmed=True):
    await asyncio.sleep(0.05)
    gate = ctx.confirm_registry.get(ctx.run_id)
    if gate:
        ctx.confirm_result_registry[ctx.run_id] = confirmed
        gate.set()


class TestProposeAndApplyChecks:
    async def test_applies_corrected_sentence_rewrite(self):
        """Contradiction fixes CHANGE sentences — sentence loss must not be rejected."""
        store, page = _confirming_store(
            "# Title\n\n## History\n\nThe telephone was invented by Edison in 1901.\n"
        )
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 7}]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        new = "# Title\n\n## History\n\nThe telephone was invented by Bell in 1876.\n"
        result = await tool_propose_and_apply(
            ctx, slug="s", new_content=new,
            strategy_name="Strategy 1", rationale="correct the claim",
        )
        assert result["applied"] is True
        assert "error" not in result
        assert page.content == new
        store.write_page.assert_called_once()

    async def test_applied_write_invalidates_cache_and_search(self):
        """tool_propose_and_apply must bust both the query cache and the
        search index on its own — callers like orphan_resolver never call
        tool_transition_lifecycle_state afterward (no status change needed),
        so if this function doesn't invalidate search itself, a newly
        inserted wikilink stays unsearchable until an unrelated reindex."""
        store, page = _confirming_store(
            "# Title\n\n## History\n\nThe telephone was invented by Edison in 1901.\n"
        )
        bump_epoch = MagicMock()
        invalidate_search = MagicMock()
        ctx, _events = _make_ctx(
            store=store,
            audit_db=MagicMock(
                snapshot_if_changed=AsyncMock(return_value=True),
                list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 7}]),
            ),
            bump_epoch=bump_epoch,
            invalidate_search=invalidate_search,
        )
        asyncio.create_task(_auto_confirm(ctx))
        new = "# Title\n\n## History\n\nThe telephone was invented by Bell in 1876.\n"
        result = await tool_propose_and_apply(
            ctx, slug="s", new_content=new,
            strategy_name="Strategy 1", rationale="correct the claim",
        )
        assert result["applied"] is True
        bump_epoch.assert_called_once()
        invalidate_search.assert_called_once()

    async def test_target_slug_stored_as_resolves_slug(self):
        """orphan_resolver passes target_slug=<orphan_slug> so last_fix_record
        can say which orphan this host-page edit actually resolved — the host
        page's own slug (e.g. computing-history-timeline) is never the orphan
        (e.g. microprocessor). Issue #521."""
        store, page = _confirming_store(
            "# Title\n\n## Body\n\nAlan Turing studied computable numbers deeply.\n"
        )
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 7}]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        result = await tool_propose_and_apply(
            ctx, slug="computing-history-timeline",
            new_content="# Title\n\n## Body\n\n[[microprocessor]] studied computable numbers deeply.\n",
            strategy_name="Insert wikilink", rationale="link orphan",
            target_slug="microprocessor",
        )
        assert result["applied"] is True
        assert page.last_fix_record["resolves_slug"] == "microprocessor"

    async def test_target_slug_defaults_to_none(self):
        """contradiction_resolver never passes target_slug — its fixes must
        not claim to resolve an orphan."""
        store, page = _confirming_store(
            "# Title\n\n## History\n\nThe telephone was invented by Edison in 1901.\n"
        )
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 7}]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## History\n\nThe telephone was invented by Bell in 1876.\n",
            strategy_name="Strategy 1", rationale="correct the claim",
        )
        assert page.last_fix_record["resolves_slug"] is None

    async def test_rejected_write_does_not_invalidate_search(self):
        store, page = _confirming_store(
            "# Title\n\n## Keep\n\nreal body text with enough words here.\n"
        )
        invalidate_search = MagicMock()
        ctx, _events = _make_ctx(store=store, invalidate_search=invalidate_search)
        result = await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Changed\n\nreal body text with enough words here.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        assert result["applied"] is False
        invalidate_search.assert_not_called()

    async def test_applies_inline_wikilink_insertion(self):
        """Orphan-resolver rewrites a sentence to carry a wikilink — must apply."""
        store, page = _confirming_store(
            "# Title\n\n## Body\n\nAlan Turing studied computable numbers deeply.\n"
        )
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        result = await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Body\n\n[[alan-turing|Alan Turing]] studied computable numbers deeply.\n",
            strategy_name="Insert wikilink", rationale="link orphan",
        )
        assert result["applied"] is True

    async def test_heading_rejection_message_is_neutral(self):
        store, page = _confirming_store(
            "# Title\n\n## Keep\n\nreal body text with enough words here.\n"
        )
        ctx, _events = _make_ctx(store=store)
        result = await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Changed\n\nreal body text with enough words here.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        assert result["applied"] is False
        assert "heading" in result["error"]
        assert "dismiss_content_health_issues" not in result["error"]
        assert "Do not retry" not in result["error"]
        assert "do not retry" not in result["error"].lower()

    async def test_rejects_heading_change_before_confirm(self):
        store, page = _confirming_store(
            "# Title\n\n## Keep\n\nreal body text with enough words here.\n"
        )
        ctx, _events = _make_ctx(store=store)
        asyncio.create_task(_auto_confirm(ctx))
        result = await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Changed\n\nreal body text with enough words here.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        assert result["applied"] is False
        assert "error" in result
        store.write_page.assert_not_called()

    async def test_applies_heading_preserving_rewrite_normally(self):
        store, page = _confirming_store(
            "# Title\n\n## Keep\n\nold body text with enough words here.\n"
        )
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        result = await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Keep\n\nold body text with enough words here. Plus more.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        assert result["applied"] is True

    async def test_successful_apply_writes_last_fix_record(self):
        store, page = _confirming_store(
            "# Title\n\n## Keep\n\nold body text with enough words here.\n"
        )
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 42}]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        result = await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Keep\n\nold body text with enough words here. Plus more.\n",
            strategy_name="Strategy 1 — Content rewrite", rationale="test",
        )
        assert result["applied"] is True
        assert page.last_fix_record is not None
        assert page.last_fix_record["strategy_name"] == "Strategy 1 — Content rewrite"
        assert page.last_fix_record["snapshot_id"] == 42

    async def test_rejected_apply_does_not_write_last_fix_record(self):
        store, page = _confirming_store(
            "# Title\n\n## Keep\n\nreal body text with enough words here.\n"
        )
        ctx, _events = _make_ctx(store=store)
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Changed\n\nreal body text with enough words here.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        assert page.last_fix_record is None


# ---------------------------------------------------------------------------
# tool_rollback_last_fix / tool_list_recent_fixes (Task 10)
# ---------------------------------------------------------------------------

class TestRollbackLastFix:
    async def test_restores_content_and_clears_record(self):
        current = "# Title\n\n## Keep\n\noriginal body text with enough words here.\n"
        store, page = _confirming_store(current)
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 42}]),
            get_snapshot_by_index=AsyncMock(return_value={
                "index": 1, "id": 42, "content_snapshot": current,
            }),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Keep\n\noriginal body text with enough words here. More.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        result = await tool_rollback_last_fix(ctx, "s")
        assert result["status"] == "success"
        assert page.content == current
        assert page.last_fix_record is None

    async def test_invalidates_search_even_when_status_is_not_restored(self):
        """Content-health and orphan-resolver rollbacks never change page.status
        (contradiction_resolver's is the only one that does) — this must still
        invalidate search, since restore_page_snapshot changed page.content
        regardless of whether status changed too. The status-restored branch
        is NOT the thing that should gate search invalidation."""
        current = "# Title\n\n## Keep\n\noriginal body text with enough words here.\n"
        store, page = _confirming_store(current)
        invalidate_search = MagicMock()
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 42}]),
            get_snapshot_by_index=AsyncMock(return_value={
                "index": 1, "id": 42, "content_snapshot": current,
            }),
        ), invalidate_search=invalidate_search)
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Keep\n\noriginal body text with enough words here. More.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        invalidate_search.reset_mock()  # only interested in the rollback's own call
        result = await tool_rollback_last_fix(ctx, "s")
        assert result["status"] == "success"
        invalidate_search.assert_called_once()

    async def test_errors_cleanly_with_no_prior_fix(self):
        store, page = _confirming_store("# Title\n\nbody.\n")
        ctx, _events = _make_ctx(store=store)
        result = await tool_rollback_last_fix(ctx, "untouched-page")
        assert result["status"] == "error"

    async def test_second_rollback_errors_cleanly(self):
        current = "# Title\n\n## Keep\n\noriginal body text with enough words here.\n"
        store, page = _confirming_store(current)
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 42}]),
            get_snapshot_by_index=AsyncMock(return_value={
                "index": 1, "id": 42, "content_snapshot": current,
            }),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Keep\n\noriginal body text with enough words here. More.\n",
            strategy_name="Strategy 1", rationale="test",
        )
        await tool_rollback_last_fix(ctx, "s")
        second = await tool_rollback_last_fix(ctx, "s")
        assert second["status"] == "error"


class TestListRecentFixes:
    async def test_lists_only_pages_with_a_fix_record(self):
        current = "# Title\n\n## Keep\n\nbody text here with enough words to count.\n"
        store, page = _confirming_store(current)
        store.list_pages = MagicMock(return_value=["s"])
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 42}]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="s",
            new_content="# Title\n\n## Keep\n\nbody text here with enough words to count. Extra.\n",
            strategy_name="Strategy 1 — Content rewrite", rationale="test",
        )
        result = await tool_list_recent_fixes(ctx)
        slugs = [f["slug"] for f in result["fixes"]]
        assert "s" in slugs
        entry = next(f for f in result["fixes"] if f["slug"] == "s")
        assert entry["strategy_name"] == "Strategy 1 — Content rewrite"
        assert entry["resolves_slug"] is None

    async def test_excludes_pages_without_a_fix_record(self):
        store, page = _confirming_store("# Title\n\nbody.\n")
        store.list_pages = MagicMock(return_value=["untouched"])
        ctx, _events = _make_ctx(store=store)
        result = await tool_list_recent_fixes(ctx)
        assert result["fixes"] == []

    async def test_includes_resolves_slug_for_orphan_fixes(self):
        """An orphan-resolver fix's entry must name the orphan it resolved,
        not just the host page's own slug. Issue #521."""
        store, page = _confirming_store(
            "# Title\n\n## Body\n\nAlan Turing studied computable numbers deeply.\n"
        )
        store.list_pages = MagicMock(return_value=["computing-history-timeline"])
        ctx, _events = _make_ctx(store=store, audit_db=MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 7}]),
        ))
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="computing-history-timeline",
            new_content="# Title\n\n## Body\n\n[[microprocessor]] studied computable numbers deeply.\n",
            strategy_name="Insert wikilink", rationale="link orphan",
            target_slug="microprocessor",
        )
        result = await tool_list_recent_fixes(ctx)
        entry = next(f for f in result["fixes"] if f["slug"] == "computing-history-timeline")
        assert entry["resolves_slug"] == "microprocessor"


class TestFormatRecentFixLine:
    """format_recent_fix_line — shared CLI-path display line, used by both
    orphan_resolver and contradiction_resolver's "list recent fixes" text. #521"""

    def test_plain_fix_shows_just_the_slug(self):
        fix = {"slug": "phone", "strategy_name": "Strategy 1", "fixed_at": "t1",
               "resolves_slug": None}
        assert format_recent_fix_line(fix) == "- phone: Strategy 1 (t1)"

    def test_orphan_fix_names_the_resolved_orphan(self):
        fix = {"slug": "computing-history-timeline", "strategy_name": "Strategy 1 — title_bm25",
               "fixed_at": "t1", "resolves_slug": "microprocessor"}
        assert format_recent_fix_line(fix) == (
            "- computing-history-timeline (resolves orphan 'microprocessor'): "
            "Strategy 1 — title_bm25 (t1)"
        )


class TestRollbackRestoresLifecycleFlags:
    """Rolling back a contradiction fix must re-surface the dispute (Finding I4)."""

    _ORIGINAL = "# Phone\n\n## History\n\nThe telephone was invented by Edison in 1901.\n"
    _FIXED = "# Phone\n\n## History\n\nThe telephone was invented by Bell in 1876.\n"

    def _wiki(self, tmp_path):
        from synthadoc.storage.wiki import WikiPage, WikiStorage
        store = WikiStorage(tmp_path / "wiki")
        store.write_page("phone", WikiPage(
            title="Phone", tags=[], content=self._ORIGINAL, status="contradicted",
            confidence="", sources=[], contradiction_note="Sources disagree on the inventor.",
        ))
        audit_db = MagicMock(
            snapshot_if_changed=AsyncMock(return_value=True),
            list_page_snapshots=AsyncMock(return_value=[{"index": 1, "id": 42}]),
            get_snapshot_by_index=AsyncMock(return_value={
                "index": 1, "id": 42, "content_snapshot": self._ORIGINAL,
            }),
            set_page_state=AsyncMock(),
            record_lifecycle_event=AsyncMock(),
        )
        ctx, _events = _make_ctx(store=store, audit_db=audit_db)
        return store, audit_db, ctx

    async def test_record_captures_pre_fix_status_and_note(self, tmp_path):
        store, _audit, ctx = self._wiki(tmp_path)
        asyncio.create_task(_auto_confirm(ctx))
        result = await tool_propose_and_apply(
            ctx, slug="phone", new_content=self._FIXED,
            strategy_name="Strategy 1", rationale="correct the claim",
        )
        assert result["applied"] is True
        page = store.read_page("phone")
        assert page.contradiction_note is None
        assert page.last_fix_record["pre_fix_status"] == "contradicted"
        assert page.last_fix_record["pre_fix_contradiction_note"] == \
            "Sources disagree on the inventor."

    async def test_rollback_restores_content_status_and_note(self, tmp_path):
        from synthadoc.agents.workflows._tools import tool_transition_lifecycle_state
        store, audit_db, ctx = self._wiki(tmp_path)
        asyncio.create_task(_auto_confirm(ctx))
        await tool_propose_and_apply(
            ctx, slug="phone", new_content=self._FIXED,
            strategy_name="Strategy 1", rationale="correct the claim",
        )
        transition = await tool_transition_lifecycle_state(
            ctx, slug="phone", to_state="active", reason="lint passed",
        )
        assert transition["success"] is True
        assert store.read_page("phone").status == "active"

        result = await tool_rollback_last_fix(ctx, "phone")

        assert result["status"] == "success"
        page = store.read_page("phone")
        assert page.content.strip() == self._ORIGINAL.strip()
        assert page.status == "contradicted"
        assert page.contradiction_note == "Sources disagree on the inventor."
        assert page.last_fix_record is None
        audit_db.set_page_state.assert_awaited_with("phone", "contradicted", "workflow")

    async def test_legacy_record_without_pre_fix_keys_leaves_flags_alone(self, tmp_path):
        store, _audit, ctx = self._wiki(tmp_path)
        page = store.read_page("phone")
        page.content = self._FIXED
        page.status = "active"
        page.contradiction_note = None
        page.last_fix_record = {"slug": "phone", "snapshot_id": 42,
                                "snapshot_index_before": 1,
                                "timestamp": "2026-10-01T00:00:00+00:00",
                                "strategy_name": "Strategy 1"}
        store.write_page("phone", page)

        result = await tool_rollback_last_fix(ctx, "phone")

        assert result["status"] == "success"
        page = store.read_page("phone")
        assert page.content.strip() == self._ORIGINAL.strip()
        assert page.status == "active"
        assert page.contradiction_note is None

    async def test_rollback_restores_lint_warnings_for_gate_demoted_pages(self, tmp_path):
        """Gate-demoted pages carry lint_warnings, not contradiction_note.

        contradiction_resolver's step 4f runs tool_run_scoped_lint right after
        tool_propose_and_apply to verify the fix — that re-lint overwrites
        page.lint_warnings with the fresh (now-passing) result, entirely
        outside tool_propose_and_apply's own write. Rollback must still
        restore the ORIGINAL warnings that justified the gate demotion, not
        leave the page with the fix's now-empty list.
        """
        from synthadoc.storage.log import AuditDB
        from synthadoc.storage.wiki import WikiPage, WikiStorage

        original_warnings = [{"claim": "The sky is green.", "concern": "factually wrong"}]
        store = WikiStorage(tmp_path / "wiki")
        store.write_page("gate-page", WikiPage(
            title="Gate Page", tags=[], content=self._ORIGINAL, status="contradicted",
            confidence="", sources=[], lint_warnings=original_warnings,
        ))
        audit_db = AuditDB(tmp_path / "audit.db")
        await audit_db.init()
        ctx, _events = _make_ctx(store=store, audit_db=audit_db)

        asyncio.create_task(_auto_confirm(ctx))
        result = await tool_propose_and_apply(
            ctx, slug="gate-page", new_content=self._FIXED,
            strategy_name="Strategy 1", rationale="correct the claim",
        )
        assert result["applied"] is True

        # Simulate step 4f's verify-lint call: it runs a real re-lint and
        # overwrites lint_warnings with the fresh, now-passing result —
        # entirely outside tool_propose_and_apply.
        page = store.read_page("gate-page")
        page.lint_warnings = []
        store.write_page("gate-page", page)

        from synthadoc.agents.workflows._tools import tool_transition_lifecycle_state
        transition = await tool_transition_lifecycle_state(
            ctx, slug="gate-page", to_state="active",
            reason="resolved by contradiction-resolver — strategy: Strategy 1, attempt 1",
        )
        assert transition["success"] is True

        result = await tool_rollback_last_fix(ctx, "gate-page")

        assert result["status"] == "success"
        page = store.read_page("gate-page")
        assert page.content.strip() == self._ORIGINAL.strip()
        assert page.status == "contradicted"
        assert page.lint_warnings == original_warnings

    async def test_rollback_after_retry_restores_true_original_not_intermediate_attempt(
        self, tmp_path,
    ):
        """contradiction_resolver's step 4h retries tool_propose_and_apply again
        (new strategy) when scoped lint fails after an applied attempt. A second
        call must chain onto the FIRST attempt's pre-fix snapshot/status/note,
        not re-snapshot the already-rewritten (intermediate) content — otherwise
        rollback undoes only the last attempt, landing on a still-wrong
        intermediate rewrite instead of the true pre-contradiction original.

        Uses the real AuditDB (not a mock) because the bug lives in the
        interaction between snapshot_if_changed's dedup and list_page_snapshots'
        id-ordering across more than one write — a fixed-response mock cannot
        exercise that.
        """
        from synthadoc.storage.log import AuditDB
        from synthadoc.storage.wiki import WikiPage, WikiStorage

        store = WikiStorage(tmp_path / "wiki")
        store.write_page("phone", WikiPage(
            title="Phone", tags=[], content=self._ORIGINAL, status="contradicted",
            confidence="", sources=[], contradiction_note="Sources disagree on the inventor.",
        ))
        audit_db = AuditDB(tmp_path / "audit.db")
        await audit_db.init()
        ctx, _events = _make_ctx(store=store, audit_db=audit_db)

        attempt_1_content = (
            "# Phone\n\n## History\n\nThe telephone was invented by Bell in 1876, "
            "per Source A.\n"
        )

        asyncio.create_task(_auto_confirm(ctx))
        attempt_1 = await tool_propose_and_apply(
            ctx, slug="phone", new_content=attempt_1_content,
            strategy_name="Strategy 1", rationale="correct the claim (attempt 1)",
        )
        assert attempt_1["applied"] is True

        asyncio.create_task(_auto_confirm(ctx))
        attempt_2 = await tool_propose_and_apply(
            ctx, slug="phone", new_content=self._FIXED,
            strategy_name="Strategy 2", rationale="correct the claim (attempt 2)",
        )
        assert attempt_2["applied"] is True

        from synthadoc.agents.workflows._tools import tool_transition_lifecycle_state
        transition = await tool_transition_lifecycle_state(
            ctx, slug="phone", to_state="active",
            reason="resolved by contradiction-resolver — strategy: Strategy 2, attempt 2",
        )
        assert transition["success"] is True

        result = await tool_rollback_last_fix(ctx, "phone")

        assert result["status"] == "success"
        page = store.read_page("phone")
        assert page.content.strip() == self._ORIGINAL.strip(), (
            f"Expected the true pre-contradiction original, got: {page.content!r}"
        )
        assert page.status == "contradicted"
        assert page.contradiction_note == "Sources disagree on the inventor."
        assert page.last_fix_record is None


# ---------------------------------------------------------------------------
# tool_deduplicate_page
# ---------------------------------------------------------------------------

_DUP_CONTENT = """\
# My Page

## Background

First background paragraph.

## History

History paragraph one.

## Background

Second background paragraph — different wording.

## Conclusion

Final notes.
"""

_NO_DUP_CONTENT = """\
# My Page

## Background

Only background paragraph.

## History

Only history paragraph.
"""


@pytest.mark.asyncio
async def test_deduplicate_page_merges_duplicate_headings(tmp_path):
    """tool_deduplicate_page must collapse repeated headings and write the result."""
    from synthadoc.agents.workflows._tools import tool_deduplicate_page
    from synthadoc.storage.wiki import WikiPage, WikiStorage

    store = WikiStorage(tmp_path / "wiki")
    store.write_page("test-page", WikiPage(
        title="My Page", tags=[], content=_DUP_CONTENT, status="contradicted",
        confidence="", sources=[], contradiction_note=None,
    ))
    ctx, events = _make_ctx(store=store)

    result = await tool_deduplicate_page(ctx, slug="test-page")

    assert result["status"] == "deduplicated"
    assert "Background" in " ".join(result["sections_merged"])

    page = store.read_page("test-page")
    headings = [line for line in page.content.splitlines() if line.startswith("## ")]
    heading_names = [h.lstrip("# ") for h in headings]
    assert heading_names.count("Background") == 1, (
        "Duplicate Background heading must be collapsed to one"
    )
    assert "Second background paragraph" in page.content, (
        "Non-duplicate body from the later copy must be preserved"
    )


@pytest.mark.asyncio
async def test_deduplicate_page_reports_no_duplicates_when_clean(tmp_path):
    """tool_deduplicate_page returns no_duplicates when all headings are unique."""
    from synthadoc.agents.workflows._tools import tool_deduplicate_page
    from synthadoc.storage.wiki import WikiPage, WikiStorage

    store = WikiStorage(tmp_path / "wiki")
    store.write_page("clean-page", WikiPage(
        title="My Page", tags=[], content=_NO_DUP_CONTENT, status="contradicted",
        confidence="", sources=[], contradiction_note=None,
    ))
    ctx, events = _make_ctx(store=store)

    result = await tool_deduplicate_page(ctx, slug="clean-page")

    assert result["status"] == "no_duplicates"
    # Page content must be unchanged
    page = store.read_page("clean-page")
    assert page.content == _NO_DUP_CONTENT


@pytest.mark.asyncio
async def test_deduplicate_page_saves_snapshot_before_write(tmp_path):
    """tool_deduplicate_page must save a pre-dedup snapshot so the change is rollback-safe."""
    from synthadoc.agents.workflows._tools import tool_deduplicate_page
    from synthadoc.storage.log import AuditDB
    from synthadoc.storage.wiki import WikiPage, WikiStorage

    store = WikiStorage(tmp_path / "wiki")
    store.write_page("snap-page", WikiPage(
        title="My Page", tags=[], content=_DUP_CONTENT, status="contradicted",
        confidence="", sources=[], contradiction_note=None,
    ))
    audit_db = AuditDB(tmp_path / "audit.db")
    await audit_db.init()
    ctx, _events = _make_ctx(store=store, audit_db=audit_db)

    await tool_deduplicate_page(ctx, slug="snap-page")

    snapshots = await audit_db.list_page_snapshots("snap-page")
    assert snapshots, "A snapshot must be saved before deduplication writes the page"


@pytest.mark.asyncio
async def test_deduplicate_page_missing_slug_returns_error(tmp_path):
    """tool_deduplicate_page returns an error dict when the page does not exist."""
    from synthadoc.agents.workflows._tools import tool_deduplicate_page
    from synthadoc.storage.wiki import WikiStorage

    store = WikiStorage(tmp_path / "wiki")
    ctx, _events = _make_ctx(store=store)

    result = await tool_deduplicate_page(ctx, slug="no-such-page")

    assert "error" in result


# ── tool_ingest_source: blocked-domain guard ──────────────────────────────────

@pytest.mark.asyncio
async def test_ingest_source_skips_blocked_domain(tmp_path):
    """tool_ingest_source returns status=skipped when the URL's domain is blocked."""
    from synthadoc.agents.workflows._tools import tool_ingest_source

    wiki_root = tmp_path / "wiki"
    wiki_root.mkdir()
    # Write .synthadoc/blocked_domains.json that blocks wikipedia.org
    synthadoc_dir = wiki_root / ".synthadoc"
    synthadoc_dir.mkdir()
    (synthadoc_dir / "blocked_domains.json").write_text('["wikipedia.org"]', encoding="utf-8")

    sse_events: list[tuple[str, dict]] = []

    async def _send(event, data):
        sse_events.append((event, data))

    ctx = WorkflowContext(
        session_id="s1",
        wiki_root=wiki_root,
        queue=None,
        store=None,
        audit_db=None,
        send_sse_event=_send,
        confirm_registry={},
        confirm_result_registry={},
    )

    result = await tool_ingest_source(ctx, source_path="https://en.wikipedia.org/wiki/AI_winter")

    assert result["status"] == "skipped"
    assert "blocked" in result["message"].lower()
    # SSE progress event must carry "blocked" in the message
    blocked_events = [
        (ev, d) for ev, d in sse_events
        if ev == "tool_progress" and "blocked" in d.get("message", "").lower()
    ]
    assert blocked_events, "Expected a 'domain blocked' SSE tool_progress event"
