# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""_dispatch_in_process: the scheduler's in-process dispatch (step 7b) — flag-by-flag
payload fidelity, --wait polling, QueueFull/batch handling, and scope enforcement."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from synthadoc.core.queue import JobStatus, QueueFull
from synthadoc.core.schedule_ops import parse_schedulable
from synthadoc.core.scheduler import _dispatch_in_process


def _mock_orch(job_ids=("job-001",), domain="General"):
    orch = MagicMock()
    orch._queue = MagicMock()
    if len(job_ids) == 1:
        orch._queue.enqueue = AsyncMock(return_value=job_ids[0])
    else:
        orch._queue.enqueue = AsyncMock(side_effect=list(job_ids))
    orch._cfg = MagicMock()
    orch._cfg.wiki.domain = domain
    return orch


# ------------------------------------------------------------------
# Flag-by-flag payload fidelity (the gap rev. 1 had)
# ------------------------------------------------------------------

async def test_lint_run_passes_every_flag_through(tmp_path):
    parsed = parse_schedulable("lint run --no-adversarial --no-lifecycle --check-urls --scope=orphans")
    orch = _mock_orch()
    status, _ = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "success"
    payload = orch._queue.enqueue.call_args.args[1]
    assert payload == {"scope": "orphans", "auto_resolve": False, "adversarial": False,
                       "lifecycle": False, "check_url_availability": True}


def test_lint_run_default_flags_payload():
    parsed = parse_schedulable("lint run")
    assert parsed is not None


async def test_lint_run_defaults_dispatch_payload(tmp_path):
    parsed = parse_schedulable("lint run")
    orch = _mock_orch()
    await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    payload = orch._queue.enqueue.call_args.args[1]
    assert payload == {"scope": "all", "auto_resolve": False, "adversarial": True,
                       "lifecycle": True}
    assert "check_url_availability" not in payload


async def test_ingest_force_and_max_options_dispatch_payload(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"x")
    parsed = parse_schedulable("ingest a.pdf --force --max-results 5 --max-source-chars 128000")
    orch = _mock_orch()
    await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    payload = orch._queue.enqueue.call_args.args[1]
    assert payload["force"] is True
    assert payload["max_results"] == 5
    assert payload["max_source_chars"] == 128000
    assert payload["source"] == str((tmp_path / "a.pdf").resolve())


async def test_ingest_vault_relative_source_resolved(tmp_path):
    (tmp_path / "raw_sources").mkdir()
    (tmp_path / "raw_sources" / "a.pdf").write_bytes(b"x")
    parsed = parse_schedulable("ingest raw_sources/a.pdf")
    orch = _mock_orch()
    await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    payload = orch._queue.enqueue.call_args.args[1]
    assert payload["source"] == str((tmp_path / "raw_sources" / "a.pdf").resolve())


async def test_scaffold_payload_uses_orch_cfg_domain(tmp_path):
    parsed = parse_schedulable("scaffold")
    orch = _mock_orch(domain="History of Computing")
    await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    orch._queue.enqueue.assert_awaited_once_with(
        "scaffold", {"domain": "History of Computing"}, submitter="schedule:x")


async def test_scaffold_blank_domain_fails_without_enqueueing(tmp_path):
    parsed = parse_schedulable("scaffold")
    orch = _mock_orch(domain="  ")
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "failed"
    assert "blank" in detail
    orch._queue.enqueue.assert_not_awaited()


# ------------------------------------------------------------------
# --batch fan-out
# ------------------------------------------------------------------

async def test_batch_enqueues_one_job_per_discovered_file(tmp_path):
    (tmp_path / "raw_sources").mkdir()
    (tmp_path / "raw_sources" / "a.pdf").write_bytes(b"x")
    (tmp_path / "raw_sources" / "b.txt").write_bytes(b"x")
    parsed = parse_schedulable("ingest --batch raw_sources/")
    orch = _mock_orch(job_ids=("job-1", "job-2"))
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "success"
    assert orch._queue.enqueue.await_count == 2
    assert "job-1" in detail and "job-2" in detail


@pytest.mark.skipif(__import__("os").name == "nt", reason="symlinks need elevated privileges on Windows")
async def test_batch_directory_outside_wiki_fails_cleanly(tmp_path):
    """A textually in-wiki batch directory (so it passes the allowlist's _inside_wiki
    check) that is actually a symlink pointing outside must still be refused at dispatch,
    by expand_batch_sources's realpath containment check."""
    # tmp_path.parent is pytest's whole-session tmp root, shared by every test — anchor
    # the name to this test's own (pytest-guaranteed-unique) tmp_path.name to avoid
    # colliding with some unrelated test's own directory of the same bare name.
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir(exist_ok=True)
    (tmp_path / "raw_sources").symlink_to(outside, target_is_directory=True)
    parsed = parse_schedulable("ingest --batch raw_sources")
    orch = _mock_orch()
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "failed"
    assert "outside" in detail.lower()
    orch._queue.enqueue.assert_not_awaited()


async def test_nonexistent_batch_directory_fails_cleanly(tmp_path):
    """A --batch directory that doesn't exist must record a clear failure, not "0 of 0
    enqueued, success" (Peter's review)."""
    parsed = parse_schedulable("ingest --batch raw_sources_typo")
    orch = _mock_orch()
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "failed"
    assert "not found" in detail.lower()
    orch._queue.enqueue.assert_not_awaited()


# ------------------------------------------------------------------
# QueueFull mid-batch — caught and recorded with a partial count, not all-or-nothing
# ------------------------------------------------------------------

async def test_queue_full_midway_through_batch_records_partial_count(tmp_path):
    (tmp_path / "raw_sources").mkdir()
    for i in range(3):
        (tmp_path / "raw_sources" / f"f{i}.pdf").write_bytes(b"x")
    parsed = parse_schedulable("ingest --batch raw_sources/")
    orch = _mock_orch()
    orch._queue.enqueue = AsyncMock(side_effect=["job-1", QueueFull("schedule:x")])
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "failed"
    assert "1 of 3 enqueued" in detail


async def test_queue_full_on_lint_recorded_as_failed(tmp_path):
    parsed = parse_schedulable("lint run")
    orch = _mock_orch()
    orch._queue.enqueue = AsyncMock(side_effect=QueueFull("schedule:x"))
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "failed"
    assert "queue is full" in detail.lower()


# ------------------------------------------------------------------
# --wait: polls until terminal, success only if every job completed
# ------------------------------------------------------------------

async def test_wait_polls_until_completed(tmp_path, monkeypatch):
    import synthadoc.core.scheduler as scheduler_mod
    monkeypatch.setattr(scheduler_mod.asyncio, "sleep", AsyncMock())
    parsed = parse_schedulable("lint run --wait")
    orch = _mock_orch(job_ids=("job-1",))
    job = MagicMock()
    job.status = JobStatus.COMPLETED
    orch._queue.get_job = AsyncMock(return_value=job)
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "success"
    assert "job-1" in detail


async def test_wait_records_failed_when_job_does_not_complete(tmp_path, monkeypatch):
    import synthadoc.core.scheduler as scheduler_mod
    monkeypatch.setattr(scheduler_mod.asyncio, "sleep", AsyncMock())
    parsed = parse_schedulable("lint run --wait")
    orch = _mock_orch(job_ids=("job-1",))
    job = MagicMock()
    job.status = JobStatus.FAILED
    orch._queue.get_job = AsyncMock(return_value=job)
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "failed"
    assert "job-1" in detail


async def test_wait_times_out_if_job_never_terminates(tmp_path, monkeypatch):
    import synthadoc.core.scheduler as scheduler_mod
    monkeypatch.setattr(scheduler_mod.asyncio, "sleep", AsyncMock())
    parsed = parse_schedulable("lint run --wait")
    orch = _mock_orch(job_ids=("job-1",))
    job = MagicMock()
    job.status = JobStatus.PENDING
    orch._queue.get_job = AsyncMock(return_value=job)
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 0)
    assert status == "failed"
    assert "timed out" in detail


async def test_without_wait_records_success_immediately_without_polling(tmp_path):
    parsed = parse_schedulable("lint run")
    orch = _mock_orch(job_ids=("job-1",))
    orch._queue.get_job = AsyncMock()
    status, detail = await _dispatch_in_process(parsed, orch, tmp_path, "schedule:x", 30)
    assert status == "success"
    orch._queue.get_job.assert_not_awaited()
