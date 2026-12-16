# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Unit tests for server-side sensitive-data helpers in http_server.py.

Covers _retract_touched_pages (post-ingest scan) and the incremental
mtime-filter logic inside _run_sensitive_scan_loop.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# _retract_touched_pages — post-ingest scan helper
# ---------------------------------------------------------------------------

def _build_mock_orch(security_enabled: bool, store_root: Path, queue_job):
    """Build a minimal Orchestrator mock sufficient for _retract_touched_pages."""
    from synthadoc.storage.wiki import WikiStorage

    orch = MagicMock()
    orch._cfg.security.sensitive_scan_enabled = security_enabled
    orch._root = store_root
    orch._store = WikiStorage(store_root)
    orch._queue.get_job = AsyncMock(return_value=queue_job)
    orch.wiki_changed = AsyncMock()
    return orch


def _build_mock_audit():
    """Audit DB mock whose retract-masking methods are awaitable."""
    return MagicMock(
        record_retract_event=AsyncMock(),
        mask_content_snapshots=AsyncMock(return_value=0),
        mask_claim_citations=AsyncMock(return_value=0),
    )


def _build_mock_job(status: str, pages_created=None, pages_updated=None):
    job = MagicMock()
    job.status = status
    job.result = {
        "pages_created": pages_created or [],
        "pages_updated": pages_updated or [],
    }
    return job


@pytest.mark.asyncio
async def test_retract_touched_pages_no_op_when_disabled(tmp_path):
    """No scanning when sensitive_scan_enabled is False."""
    from synthadoc.integration.http_server import _retract_touched_pages

    orch = _build_mock_orch(security_enabled=False, store_root=tmp_path, queue_job=None)
    audit_db = _build_mock_audit()

    await _retract_touched_pages("job-1", orch, audit_db)

    # get_job must not be called — scan is disabled
    orch._queue.get_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_retract_touched_pages_no_op_when_job_not_completed(tmp_path):
    """No scanning when job status is not 'completed'."""
    from synthadoc.integration.http_server import _retract_touched_pages

    job = _build_mock_job(status="failed")
    orch = _build_mock_orch(security_enabled=True, store_root=tmp_path, queue_job=job)
    audit_db = _build_mock_audit()

    await _retract_touched_pages("job-1", orch, audit_db)

    audit_db.record_retract_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_retract_touched_pages_no_op_when_no_touched_pages(tmp_path):
    """No scanning when both pages_created and pages_updated are empty."""
    from synthadoc.integration.http_server import _retract_touched_pages

    job = _build_mock_job(status="completed", pages_created=[], pages_updated=[])
    orch = _build_mock_orch(security_enabled=True, store_root=tmp_path, queue_job=job)
    audit_db = _build_mock_audit()

    await _retract_touched_pages("job-1", orch, audit_db)

    audit_db.record_retract_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_retract_touched_pages_redacts_sensitive_content(tmp_path):
    """Sensitive data in a newly ingested page is masked and an audit event recorded."""
    from synthadoc.integration.http_server import _retract_touched_pages
    from synthadoc.config import SecurityConfig

    # Write a page with sensitive content
    page_path = tmp_path / "my-page.md"
    page_path.write_text("# My Page\n\napi_key = sk-abcdefghijklmnopqrst\n", encoding="utf-8")

    job = _build_mock_job(status="completed", pages_created=["my-page"])
    orch = _build_mock_orch(security_enabled=True, store_root=tmp_path, queue_job=job)
    orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
    audit_db = _build_mock_audit()

    await _retract_touched_pages("job-1", orch, audit_db)

    content = page_path.read_text(encoding="utf-8")
    assert "sk-abcdefghijklmnopqrst" not in content
    assert "[REDACTED]" in content
    audit_db.record_retract_event.assert_awaited_once()
    call_kwargs = audit_db.record_retract_event.await_args.kwargs
    assert call_kwargs["slug"] == "my-page"
    assert call_kwargs["applied"] is True


@pytest.mark.asyncio
async def test_retract_touched_pages_skips_missing_page_file(tmp_path):
    """Pages listed in the job result but absent on disk are silently skipped."""
    from synthadoc.integration.http_server import _retract_touched_pages
    from synthadoc.config import SecurityConfig

    job = _build_mock_job(status="completed", pages_created=["ghost-page"])
    orch = _build_mock_orch(security_enabled=True, store_root=tmp_path, queue_job=job)
    orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
    audit_db = _build_mock_audit()

    await _retract_touched_pages("job-1", orch, audit_db)  # must not raise

    audit_db.record_retract_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_retract_touched_pages_clean_page_no_event(tmp_path):
    """A clean page (no sensitive data) must not trigger an audit event."""
    from synthadoc.integration.http_server import _retract_touched_pages
    from synthadoc.config import SecurityConfig

    page_path = tmp_path / "clean-page.md"
    page_path.write_text("# Clean\n\nNothing sensitive here.\n", encoding="utf-8")

    job = _build_mock_job(status="completed", pages_created=["clean-page"])
    orch = _build_mock_orch(security_enabled=True, store_root=tmp_path, queue_job=job)
    orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
    audit_db = _build_mock_audit()

    await _retract_touched_pages("job-1", orch, audit_db)

    audit_db.record_retract_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_retract_touched_pages_masks_snapshot_and_bumps_epoch(tmp_wiki):
    """The post-ingest hook must mask the page, its lifecycle snapshot taken during
    the same ingest, and bump the live cache epoch (via wiki_changed)."""
    from synthadoc.config import SecurityConfig
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.integration.http_server import _retract_touched_pages
    from synthadoc.storage.wiki import TriggerSource

    secret = "sk-abcdefghijklmnopqrst"
    (tmp_wiki / "wiki" / "leaky.md").write_text(
        f"# Leaky\n\napi_key = {secret}\n", encoding="utf-8"
    )

    job = _build_mock_job(status="completed", pages_created=["leaky"])
    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
        await orch._audit.record_lifecycle_event(
            "leaky", None, "draft", "ingest", TriggerSource.INGEST,
            content_snapshot=f"# Leaky\n\napi_key = {secret}\n", force=True,
        )
        epoch_before = orch._wiki_epoch

        with patch.object(orch._queue, "get_job", AsyncMock(return_value=job)):
            await _retract_touched_pages("job-1", orch, orch._audit)

        page_text = (tmp_wiki / "wiki" / "leaky.md").read_text(encoding="utf-8")
        snapshot = await orch._audit.get_snapshot_by_index("leaky", 1)
        epoch_after = orch._wiki_epoch

    assert secret not in page_text
    assert snapshot is not None
    assert secret not in snapshot["content_snapshot"]
    assert "[REDACTED]" in snapshot["content_snapshot"]
    assert epoch_after > epoch_before


# ---------------------------------------------------------------------------
# _run_sensitive_scan_loop — periodic background scan
# ---------------------------------------------------------------------------

def _fast_sleep_patch():
    """Replace asyncio.sleep inside http_server with a no-op.

    The real loop sleeps 60s on startup and 0.1s between pages; patched to
    an instant AsyncMock so a test can run exactly one cycle without
    actually waiting.
    """
    import synthadoc.integration.http_server as http_server_mod
    return patch.object(http_server_mod.asyncio, "sleep", AsyncMock())


@pytest.mark.asyncio
async def test_sensitive_scan_loop_masks_pages_and_bumps_epoch_once_per_cycle(tmp_wiki):
    """One scan cycle must mask every matching page (plus its lifecycle snapshot),
    and invalidate the live cache exactly once for the whole cycle — not once
    per masked page (Review Focus: per-cycle, not per-page, invalidation)."""
    from synthadoc.config import SecurityConfig
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.integration.http_server import _run_sensitive_scan_loop
    from synthadoc.storage.wiki import TriggerSource

    secret = "sk-abcdefghijklmnopqrst"
    (tmp_wiki / "wiki" / "leaky-one.md").write_text(
        f"# Leaky One\n\napi_key = {secret}\n", encoding="utf-8"
    )
    (tmp_wiki / "wiki" / "leaky-two.md").write_text(
        f"# Leaky Two\n\napi_key = {secret}\n", encoding="utf-8"
    )

    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
        await orch._audit.record_lifecycle_event(
            "leaky-one", None, "draft", "ingest", TriggerSource.INGEST,
            content_snapshot=f"# Leaky One\n\napi_key = {secret}\n", force=True,
        )
        epoch_before = orch._wiki_epoch

        # Stop the (otherwise infinite) loop right after the first cycle's
        # bookkeeping call, by having record_retract_cycle abort it via a
        # BaseException the loop's `except Exception:` cannot swallow.
        with (
            _fast_sleep_patch(),
            patch.object(
                orch._audit, "record_retract_cycle",
                AsyncMock(side_effect=asyncio.CancelledError()),
            ),
            patch.object(
                orch, "wiki_changed", AsyncMock(wraps=orch.wiki_changed),
            ) as mock_wiki_changed,
        ):
            with pytest.raises(asyncio.CancelledError):
                await _run_sensitive_scan_loop(
                    orch._cfg.security, tmp_wiki / "wiki", orch._queue, orch._audit, orch,
                )

        page_one_text = (tmp_wiki / "wiki" / "leaky-one.md").read_text(encoding="utf-8")
        page_two_text = (tmp_wiki / "wiki" / "leaky-two.md").read_text(encoding="utf-8")
        snapshot = await orch._audit.get_snapshot_by_index("leaky-one", 1)
        epoch_after = orch._wiki_epoch

    assert secret not in page_one_text
    assert secret not in page_two_text
    assert "[REDACTED]" in page_one_text
    assert "[REDACTED]" in page_two_text
    assert snapshot is not None
    assert secret not in snapshot["content_snapshot"]
    assert "[REDACTED]" in snapshot["content_snapshot"]
    assert epoch_after > epoch_before
    # Two pages were masked this cycle, but wiki_changed() must fire once.
    mock_wiki_changed.assert_awaited_once()


@pytest.mark.asyncio
async def test_sensitive_scan_loop_no_matches_leaves_epoch_unchanged(tmp_wiki):
    """A cycle that finds nothing sensitive must not invalidate the live cache
    (Review Focus: don't invalidate on an empty cycle)."""
    from synthadoc.config import SecurityConfig
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.integration.http_server import _run_sensitive_scan_loop

    (tmp_wiki / "wiki" / "clean-page.md").write_text(
        "# Clean\n\nNothing sensitive here.\n", encoding="utf-8"
    )

    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
        epoch_before = orch._wiki_epoch

        with (
            _fast_sleep_patch(),
            patch.object(
                orch._audit, "record_retract_cycle",
                AsyncMock(side_effect=asyncio.CancelledError()),
            ),
            patch.object(
                orch, "wiki_changed", AsyncMock(wraps=orch.wiki_changed),
            ) as mock_wiki_changed,
        ):
            with pytest.raises(asyncio.CancelledError):
                await _run_sensitive_scan_loop(
                    orch._cfg.security, tmp_wiki / "wiki", orch._queue, orch._audit, orch,
                )

        page_text = (tmp_wiki / "wiki" / "clean-page.md").read_text(encoding="utf-8")
        epoch_after = orch._wiki_epoch

    assert page_text == "# Clean\n\nNothing sensitive here.\n"
    assert epoch_after == epoch_before
    mock_wiki_changed.assert_not_awaited()


@pytest.mark.asyncio
async def test_sensitive_scan_loop_uses_orchestrator_store(tmp_wiki):
    """The scan loop must mask through orch._store (sharing its per-slug lock
    registry with every other writer), not a separate WikiStorage instance."""
    import synthadoc.core.retract as retract_mod
    from synthadoc.config import SecurityConfig
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.integration.http_server import _run_sensitive_scan_loop

    (tmp_wiki / "wiki" / "leaky.md").write_text(
        "# Leaky\n\napi_key = sk-abcdefghijklmnopqrst\n", encoding="utf-8"
    )

    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
        stores_seen = []
        real_apply = retract_mod.apply_retract

        async def _spy(store, *args, **kwargs):
            stores_seen.append(store)
            return await real_apply(store, *args, **kwargs)

        with (
            _fast_sleep_patch(),
            patch.object(retract_mod, "apply_retract", _spy),
            patch.object(
                orch._audit, "record_retract_cycle",
                AsyncMock(side_effect=asyncio.CancelledError()),
            ),
        ):
            with pytest.raises(asyncio.CancelledError):
                await _run_sensitive_scan_loop(
                    orch._cfg.security, tmp_wiki / "wiki", orch._queue, orch._audit, orch,
                )

    assert stores_seen
    assert all(s is orch._store for s in stores_seen)


@pytest.mark.asyncio
async def test_retract_touched_pages_masks_staged_candidate(tmp_path):
    """A page staged to wiki/candidates/ is scanned by the post-ingest pass too."""
    from synthadoc.integration.http_server import _retract_touched_pages
    from synthadoc.config import SecurityConfig

    cand = tmp_path / "wiki" / "candidates"
    cand.mkdir(parents=True)
    (cand / "staged.md").write_text(
        "# Staged\n\napi_key = sk-abcdefghijklmnopqrst\n", encoding="utf-8")

    job = _build_mock_job(status="completed", pages_created=["staged"])
    orch = _build_mock_orch(security_enabled=True, store_root=tmp_path / "wiki", queue_job=job)
    orch._root = tmp_path
    orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
    audit_db = _build_mock_audit()

    await _retract_touched_pages("job-1", orch, audit_db)

    assert "sk-abcdefghijklmnopqrst" not in (cand / "staged.md").read_text(encoding="utf-8")
    orch.wiki_changed.assert_awaited()


@pytest.mark.asyncio
async def test_sensitive_scan_loop_masks_staged_candidates(tmp_wiki):
    """The periodic scan also covers wiki/candidates/."""
    from synthadoc.config import SecurityConfig
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.integration.http_server import _run_sensitive_scan_loop

    secret = "sk-abcdefghijklmnopqrst"
    cand = tmp_wiki / "wiki" / "candidates"
    cand.mkdir(parents=True, exist_ok=True)
    (cand / "staged.md").write_text(f"# Staged\n\napi_key = {secret}\n", encoding="utf-8")

    async with Orchestrator(wiki_root=tmp_wiki) as orch:
        orch._cfg.security = SecurityConfig(sensitive_scan_enabled=True)
        with (
            _fast_sleep_patch(),
            patch.object(orch._audit, "record_retract_cycle",
                         AsyncMock(side_effect=asyncio.CancelledError())),
        ):
            with pytest.raises(asyncio.CancelledError):
                await _run_sensitive_scan_loop(
                    orch._cfg.security, tmp_wiki / "wiki", orch._queue, orch._audit, orch,
                )
        text = (cand / "staged.md").read_text(encoding="utf-8")

    assert secret not in text
