# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import pytest
import aiosqlite
from synthadoc.core.queue import JobQueue, JobStatus


@pytest.mark.asyncio
async def test_enqueue_dequeue(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "paper.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    assert job.id == job_id
    assert job.operation == "ingest"
    assert job.status == JobStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_complete_job(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.complete(job.id)
    jobs = await q.list_jobs(status=JobStatus.COMPLETED)
    assert any(j.id == job_id for j in jobs)


@pytest.mark.asyncio
async def test_fail_retries_then_dies(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=2, backoff_base_seconds=0)
    await q.init()
    await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.fail(job.id, "timeout")
    job = await q.dequeue()
    assert job is not None
    await q.fail(job.id, "timeout")
    dead = await q.list_jobs(status=JobStatus.DEAD)
    assert len(dead) == 1


@pytest.mark.asyncio
async def test_delete_job_atomic(tmp_wiki):
    from synthadoc.storage.log import AuditDB
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    audit = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    await audit.init()
    job_id = await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.complete(job.id)
    await q.delete(job_id, audit_db=audit)
    all_jobs = await q.list_jobs()
    assert not any(j.id == job_id for j in all_jobs)


@pytest.mark.asyncio
async def test_queue_handles_overflow(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    for i in range(10):
        await q.enqueue("ingest", {"source": f"file{i}.pdf"}, submitter="test:queue")
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert len(pending) == 10


# ── Corner cases ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_fail_exactly_at_max_retries_becomes_dead(tmp_wiki):
    """Job must become dead on the Nth failure where N == max_retries."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=3, backoff_base_seconds=0)
    await q.init()
    await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    for _ in range(3):
        job = await q.dequeue()
        assert job is not None
        await q.fail(job.id, "error")
    dead = await q.list_jobs(status=JobStatus.DEAD)
    assert len(dead) == 1


@pytest.mark.asyncio
async def test_fail_before_max_retries_stays_pending(tmp_wiki):
    """Job must return to PENDING after a failure when retries remain."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=3)
    await q.init()
    await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.fail(job.id, "transient error")
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert any(j.id == job.id for j in pending)


@pytest.mark.asyncio
async def test_get_job_returns_job_by_id(tmp_wiki):
    """get_job returns the correct job when the ID exists."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "paper.pdf"}, submitter="test:queue")
    job = await q.get_job(job_id)
    assert job is not None
    assert job.id == job_id
    assert job.operation == "ingest"
    assert job.status == JobStatus.PENDING


@pytest.mark.asyncio
async def test_get_job_returns_none_for_missing_id(tmp_wiki):
    """get_job returns None when no job with the given ID exists."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    result = await q.get_job("deadbeef")
    assert result is None


@pytest.mark.asyncio
async def test_skip_does_not_retry(tmp_wiki):
    """Skipped jobs must not reappear in the pending queue."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "blocked.com"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.skip(job.id, "domain blocked")
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert not any(j.id == job_id for j in pending)
    skipped = await q.list_jobs(status=JobStatus.SKIPPED)
    assert any(j.id == job_id for j in skipped)


@pytest.mark.asyncio
async def test_fail_permanent_goes_to_dead(tmp_wiki):
    """fail_permanent must set status=dead — permanently non-retryable."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=3)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "stub.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.fail_permanent(job.id, "NotImplementedError: skill stub")
    dead = await q.list_jobs(status=JobStatus.DEAD)
    assert any(j.id == job_id for j in dead)
    failed = await q.list_jobs(status=JobStatus.FAILED)
    assert not any(j.id == job_id for j in failed)


@pytest.mark.asyncio
async def test_dequeue_empty_queue_returns_none(tmp_wiki):
    """Dequeueing from an empty queue must return None, not raise."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    result = await q.dequeue()
    assert result is None


@pytest.mark.asyncio
async def test_dequeue_fifo_order(tmp_wiki):
    """Jobs must be dequeued in the order they were enqueued (FIFO)."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    ids = []
    for i in range(3):
        ids.append(await q.enqueue("ingest", {"source": f"file{i}.pdf"}, submitter="test:queue"))
    for expected_id in ids:
        job = await q.dequeue()
        assert job is not None
        assert job.id == expected_id
        await q.complete(job.id)


# ---- round-robin dequeue by submitter (v1.6.0 step 8, 4.5) ------------------

@pytest.mark.asyncio
async def test_dequeue_round_robin_alternates_two_submitters(tmp_wiki):
    """One busy submitter must not drain its whole queue before the other gets a turn."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    a_ids = [await q.enqueue("ingest", {"source": f"a{i}"}, submitter="api_key:a") for i in range(3)]
    b_ids = [await q.enqueue("ingest", {"source": f"b{i}"}, submitter="api_key:b") for i in range(3)]

    order = []
    for _ in range(6):
        job = await q.dequeue()
        assert job is not None
        order.append(job.submitter)

    assert order == ["api_key:a", "api_key:b", "api_key:a", "api_key:b", "api_key:a", "api_key:b"]
    # Each submitter's own jobs still come out oldest-first within their turn.
    a_dequeued = [j for j in order if j == "api_key:a"]
    assert len(a_dequeued) == len(a_ids)


@pytest.mark.asyncio
async def test_dequeue_round_robin_three_submitters(tmp_wiki):
    """Three submitters with multiple pending jobs each must rotate, not drain in order."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    for i in range(2):
        await q.enqueue("ingest", {"source": f"a{i}"}, submitter="api_key:a")
        await q.enqueue("ingest", {"source": f"b{i}"}, submitter="api_key:b")
        await q.enqueue("ingest", {"source": f"c{i}"}, submitter="api_key:c")

    order = []
    for _ in range(6):
        job = await q.dequeue()
        assert job is not None
        order.append(job.submitter)

    assert order == ["api_key:a", "api_key:b", "api_key:c"] * 2


@pytest.mark.asyncio
async def test_dequeue_round_robin_not_yet_due_skipped_without_blocking_others(tmp_wiki):
    """A submitter's not-yet-due retry_after row must not block another submitter's turn."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    a_id = await q.enqueue("ingest", {"source": "a"}, submitter="api_key:a")
    b_id = await q.enqueue("ingest", {"source": "b"}, submitter="api_key:b")
    async with aiosqlite.connect(tmp_wiki / ".synthadoc" / "jobs.db") as db:
        await db.execute(
            "UPDATE jobs SET retry_after=datetime('now', '+1 hour') WHERE id=?", (b_id,))
        await db.commit()

    job = await q.dequeue()
    assert job is not None
    assert job.id == a_id, "b's not-yet-due job must not block a's eligible one"

    result = await q.dequeue()
    assert result is None, "b's job is still not due, so nothing else is eligible"


@pytest.mark.asyncio
async def test_dequeue_round_robin_retry_rejoins_rotation_when_due(tmp_wiki):
    """A row that becomes due again competes under the normal rule — it neither
    jumps the queue nor is penalised for having been in backoff."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    a1_id = await q.enqueue("ingest", {"source": "a1"}, submitter="api_key:a")
    b_id = await q.enqueue("ingest", {"source": "b"}, submitter="api_key:b")
    async with aiosqlite.connect(tmp_wiki / ".synthadoc" / "jobs.db") as db:
        # b's job starts not due — only a is eligible.
        await db.execute(
            "UPDATE jobs SET retry_after=datetime('now', '+1 hour') WHERE id=?", (b_id,))
        await db.commit()

    first = await q.dequeue()
    assert first is not None and first.id == a1_id  # a served; a's last-served time is now set
    await q.complete(a1_id)

    a2_id = await q.enqueue("ingest", {"source": "a2"}, submitter="api_key:a")

    async with aiosqlite.connect(tmp_wiki / ".synthadoc" / "jobs.db") as db:
        # b's job becomes due now, same as any other pending row.
        await db.execute("UPDATE jobs SET retry_after=NULL WHERE id=?", (b_id,))
        await db.commit()

    # b was never served (longest wait, by the "never served" rule); a was just
    # served. b's now-due row must win over a's newer row — not be stuck behind it.
    second = await q.dequeue()
    assert second is not None
    assert second.id == b_id

    third = await q.dequeue()
    assert third is not None
    assert third.id == a2_id


@pytest.mark.asyncio
async def test_enqueue_many_all_pending(tmp_wiki):
    """enqueue_many must insert all jobs as PENDING in a single transaction."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    payloads = [{"source": f"https://example.com/page-{i}"} for i in range(20)]
    ids = await q.enqueue_many("ingest", payloads, submitter="test:queue")
    assert len(ids) == 20
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert len(pending) == 20


@pytest.mark.asyncio
async def test_retry_resets_retries_counter(tmp_wiki):
    """retry() must reset the retries counter to 0 so the job gets a full retry budget."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=2, backoff_base_seconds=0)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    # Exhaust retries → dead
    for _ in range(2):
        job = await q.dequeue()
        assert job is not None
        await q.fail(job.id, "error")
    dead = await q.list_jobs(status=JobStatus.DEAD)
    assert any(j.id == job_id for j in dead)
    # Manually retry → should reset retries and return to pending
    await q.retry(job_id)
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert any(j.id == job_id for j in pending)
    job = next(j for j in pending if j.id == job_id)
    assert job.retries == 0


@pytest.mark.asyncio
async def test_purge_removes_old_completed_and_dead(tmp_wiki):
    """purge() must remove completed and dead jobs older than the threshold."""
    import aiosqlite
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "old.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.complete(job.id)
    # Backdate the job so it appears old
    async with aiosqlite.connect(q._path) as db:
        await db.execute(
            "UPDATE jobs SET created_at=datetime('now','-10 days') WHERE id=?", (job_id,)
        )
        await db.commit()
    removed = await q.purge(older_than_days=7)
    assert removed == 1
    all_jobs = await q.list_jobs()
    assert not any(j.id == job_id for j in all_jobs)


@pytest.mark.asyncio
async def test_purge_keeps_recent_jobs(tmp_wiki):
    """purge() must not remove jobs newer than the threshold."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "recent.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.complete(job.id)
    removed = await q.purge(older_than_days=7)
    assert removed == 0
    all_jobs = await q.list_jobs()
    assert any(j.id == job_id for j in all_jobs)


@pytest.mark.asyncio
async def test_update_progress_persists(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "search for: housing"}, submitter="test:queue")
    await q.update_progress(job_id, {"phase": "searching"})
    jobs = await q.list_jobs()
    job = next(j for j in jobs if j.id == job_id)
    assert job.progress == {"phase": "searching"}

@pytest.mark.asyncio
async def test_update_progress_overwrites(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "search for: housing"}, submitter="test:queue")
    await q.update_progress(job_id, {"phase": "searching"})
    await q.update_progress(job_id, {"phase": "found_urls", "total": 5})
    jobs = await q.list_jobs()
    job = next(j for j in jobs if j.id == job_id)
    assert job.progress is not None
    assert job.progress["phase"] == "found_urls"
    assert job.progress["total"] == 5

@pytest.mark.asyncio
async def test_progress_is_none_for_new_jobs(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "file.pdf"}, submitter="test:queue")
    jobs = await q.list_jobs()
    job = next(j for j in jobs if j.id == job_id)
    assert job.progress is None

@pytest.mark.asyncio
async def test_progress_migration_adds_column_to_existing_db(tmp_wiki):
    """Simulates a v0.1.0 DB that lacks the progress column."""
    import aiosqlite
    db_path = tmp_wiki / ".synthadoc" / "jobs.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(db_path) as db:
        await db.execute("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                operation TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                retries INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                result TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await db.execute(
            "INSERT INTO jobs (id, operation, payload) VALUES ('old1', 'ingest', '{}')"
        )
        await db.commit()
    q = JobQueue(db_path)
    await q.init()
    jobs = await q.list_jobs()
    assert any(j.id == "old1" for j in jobs)
    job = next(j for j in jobs if j.id == "old1")
    assert job.progress is None

@pytest.mark.asyncio
async def test_dequeued_job_has_progress_field(tmp_wiki):
    """Dequeued Job object must expose progress field."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "file.pdf"}, submitter="test:queue")
    await q.update_progress(job_id, {"phase": "searching"})
    job = await q.dequeue()
    assert job is not None
    assert job.progress == {"phase": "searching"}


@pytest.mark.asyncio
async def test_init_resets_in_progress_to_failed_on_restart(tmp_wiki):
    """Jobs left in_progress from a crashed session must be reset to failed on init().

    Resetting to failed (not pending) prevents the worker from re-running a job
    that was likely hung when the server crashed.
    """
    import aiosqlite
    db_path = tmp_wiki / ".synthadoc" / "jobs.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(db_path) as db:
        await db.execute("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                operation TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                retries INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                result TEXT,
                progress TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await db.execute(
            "INSERT INTO jobs (id, operation, payload, status) VALUES ('stuck1', 'ingest', '{}', 'in_progress')"
        )
        await db.commit()
    q = JobQueue(db_path)
    await q.init()
    jobs = await q.list_jobs()
    stuck = next(j for j in jobs if j.id == "stuck1")
    assert stuck.status.value == "failed"
    assert stuck.error == "server restarted while job was running"


@pytest.mark.asyncio
async def test_init_cancels_stale_pending_jobs_on_restart(tmp_wiki):
    """Pending jobs older than stale_pending_seconds must be cancelled on init().

    This prevents zombie jobs (e.g. from a week-old test run) from blocking fresh
    work after a server restart.  Recent pending jobs must survive unchanged.
    """
    import aiosqlite
    db_path = tmp_wiki / ".synthadoc" / "jobs.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(db_path) as db:
        await db.execute("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                operation TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                retries INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                result TEXT,
                progress TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        # Old zombie job — submitted 2 hours ago
        await db.execute(
            "INSERT INTO jobs (id, operation, payload, status, created_at) "
            "VALUES ('zombie1', 'lint', '{}', 'pending', datetime('now', '-7200 seconds'))"
        )
        # Fresh job — submitted 30 seconds ago (within the 60-second threshold)
        await db.execute(
            "INSERT INTO jobs (id, operation, payload, status, created_at) "
            "VALUES ('fresh1', 'ingest', '{}', 'pending', datetime('now', '-30 seconds'))"
        )
        await db.commit()
    q = JobQueue(db_path)
    await q.init(stale_pending_seconds=60)
    jobs = {j.id: j for j in await q.list_jobs()}
    assert jobs["zombie1"].status.value == "cancelled"
    assert "expired" in (jobs["zombie1"].error or "")
    assert jobs["fresh1"].status.value == "pending"


@pytest.mark.asyncio
async def test_requeue_resets_to_pending_without_incrementing_retries(tmp_wiki):
    """requeue() must reset status to pending and leave retry counter unchanged."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "https://example.com"}, submitter="test:queue")
    await q.dequeue()
    await q.requeue(job_id, "rate_limit: too many requests")
    jobs = await q.list_jobs()
    job = next(j for j in jobs if j.id == job_id)
    assert job.status.value == "pending"
    assert job.retries == 0


@pytest.mark.asyncio
async def test_requeue_does_not_count_toward_max_retries(tmp_wiki):
    """Multiple requeue() calls must not exhaust the retry budget."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=2)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "https://example.com"}, submitter="test:queue")
    for _ in range(5):
        await q.dequeue()
        await q.requeue(job_id, "rate_limit")
    jobs = await q.list_jobs()
    job = next(j for j in jobs if j.id == job_id)
    assert job.status.value == "pending"
    assert job.retries == 0


@pytest.mark.asyncio
async def test_cancel_pending_marks_all_pending_as_cancelled(tmp_wiki):
    """cancel_pending() must mark all pending jobs as cancelled and return the count."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    ids = [await q.enqueue("ingest", {"source": f"url{i}.com"}, submitter="test:queue") for i in range(4)]
    # Complete one so it should not be cancelled
    job = await q.dequeue()
    assert job is not None
    await q.complete(job.id)
    count = await q.cancel_pending()
    assert count == 3
    jobs = {j.id: j for j in await q.list_jobs()}
    for jid in ids:
        if jid == job.id:
            assert jobs[jid].status.value == "completed"
        else:
            assert jobs[jid].status.value == "cancelled"


@pytest.mark.asyncio
async def test_cancel_pending_returns_zero_when_nothing_pending(tmp_wiki):
    """cancel_pending() on an empty queue must return 0 without error."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    count = await q.cancel_pending()
    assert count == 0


@pytest.mark.asyncio
async def test_list_jobs_sort_by_operation_asc(tmp_wiki):
    """list_jobs(sort_by='operation', order='asc') must return jobs in alphabetical operation order."""
    import asyncio
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    await q.enqueue("lint", {"source": "a.md"}, submitter="test:queue")
    await asyncio.sleep(0.01)
    await q.enqueue("ingest", {"source": "b.pdf"}, submitter="test:queue")
    jobs = await q.list_jobs(sort_by="operation", order="asc")
    ops = [j.operation for j in jobs]
    assert ops == sorted(ops)


@pytest.mark.asyncio
async def test_list_jobs_sort_order_desc(tmp_wiki):
    """list_jobs(order='desc') must return newest jobs first."""
    import aiosqlite, json, uuid
    db_path = tmp_wiki / ".synthadoc" / "jobs.db"
    q = JobQueue(db_path)
    await q.init()
    # Insert with distinct created_at so sort order is deterministic
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "INSERT INTO jobs (id,operation,payload,status,created_at) VALUES (?,?,?,'pending',?)",
            (uuid.uuid4().hex, "ingest", json.dumps({"source": "first.pdf"}), "2026-01-01 00:00:00"),
        )
        await db.execute(
            "INSERT INTO jobs (id,operation,payload,status,created_at) VALUES (?,?,?,'pending',?)",
            (uuid.uuid4().hex, "ingest", json.dumps({"source": "second.pdf"}), "2026-01-02 00:00:00"),
        )
        await db.commit()
    jobs = await q.list_jobs(sort_by="created_at", order="desc")
    assert jobs[0].payload["source"] == "second.pdf"
    assert jobs[1].payload["source"] == "first.pdf"


@pytest.mark.asyncio
async def test_list_jobs_invalid_sort_column_falls_back_to_created_at(tmp_wiki):
    """An unrecognised sort_by value must not raise and must fall back to created_at."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    jobs = await q.list_jobs(sort_by="__injected__; DROP TABLE jobs--", order="asc")
    assert len(jobs) == 1


# ── Exponential backoff ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_fail_sets_retry_after_backoff(tmp_wiki):
    """fail() on a retryable job must set retry_after to a future timestamp."""
    import aiosqlite
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=3, backoff_base_seconds=30)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.fail(job_id, "transient error")
    async with aiosqlite.connect(q._path) as db:
        async with db.execute("SELECT retry_after FROM jobs WHERE id=?", (job_id,)) as cur:
            row = await cur.fetchone()
    assert row is not None
    assert row[0] is not None, "retry_after must be set after a transient failure"


@pytest.mark.asyncio
async def test_dequeue_skips_jobs_in_backoff(tmp_wiki):
    """dequeue() must not return a job whose retry_after is in the future."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=3, backoff_base_seconds=30)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.fail(job_id, "transient error")
    # retry_after is ~30 s in the future — dequeue must not return the job yet
    result = await q.dequeue()
    assert result is None, "dequeue must skip jobs still in backoff"


@pytest.mark.asyncio
async def test_fail_dead_clears_retry_after(tmp_wiki):
    """The final failure (status=dead) must not leave retry_after set."""
    import aiosqlite
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=1, backoff_base_seconds=30)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.fail(job_id, "fatal error")
    async with aiosqlite.connect(q._path) as db:
        async with db.execute("SELECT status, retry_after FROM jobs WHERE id=?", (job_id,)) as cur:
            row = await cur.fetchone()
    assert row[0] == "dead" # type: ignore
    assert row[1] is None, "dead jobs must not have retry_after set" # type: ignore


@pytest.mark.asyncio
async def test_retry_clears_retry_after(tmp_wiki):
    """Manual retry() must clear retry_after so the job is immediately dequeued."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=3, backoff_base_seconds=30)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x.pdf"}, submitter="test:queue")
    job = await q.dequeue()
    assert job is not None
    await q.fail(job_id, "transient error")
    # retry_after is set — manual retry must clear it
    await q.retry(job_id)
    result = await q.dequeue()
    assert result is not None, "after retry(), job must be immediately dequeued"
    assert result.id == job_id


@pytest.mark.asyncio
async def test_has_pending_jobs_empty(tmp_wiki):
    """Empty queue → has_pending_jobs returns False."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    assert await q.has_pending_jobs() is False


@pytest.mark.asyncio
async def test_has_pending_jobs_with_pending(tmp_wiki):
    """Queue with a PENDING job → has_pending_jobs returns True."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    await q.enqueue("ingest", {"source": "test.pdf"}, submitter="test:queue")
    assert await q.has_pending_jobs() is True


@pytest.mark.asyncio
async def test_job_queue_uses_wal_journal_mode(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    async with aiosqlite.connect(tmp_wiki / ".synthadoc" / "jobs.db") as conn:
        async with conn.execute("PRAGMA journal_mode") as cur:
            row = await cur.fetchone()
    assert row[0] == "wal"


# ---- error redaction at the write boundary (v1.5.4) ------------------------

_LEAKY = "upstream said: Authorization: Bearer abcdefgh12345678 and token=hunter2value"


async def _fresh_job(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x"}, submitter="test:queue")
    await q.dequeue()
    return q, job_id


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["fail", "fail_permanent", "skip", "requeue"])
async def test_stored_job_error_never_contains_secrets(tmp_wiki, method):
    q, job_id = await _fresh_job(tmp_wiki)
    await getattr(q, method)(job_id, _LEAKY)
    stored = (await q.get_job(job_id)).error
    assert stored and "abcdefgh12345678" not in stored and "hunter2value" not in stored
    assert "upstream said" in stored            # the useful part survives


@pytest.mark.asyncio
async def test_fail_keeps_a_clean_error_unchanged(tmp_wiki):
    q, job_id = await _fresh_job(tmp_wiki)
    await q.fail_permanent(job_id, "Source not found: /bad/path")
    assert (await q.get_job(job_id)).error == "Source not found: /bad/path"


# ---- submitter column and signature (v1.6.0 step 8) ------------------------

@pytest.mark.asyncio
async def test_enqueue_records_submitter(tmp_wiki):
    """enqueue() must record the given submitter, surfaced through list_jobs."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "file.pdf"}, submitter="api_key:abc123")
    jobs = await q.list_jobs()
    job = next(j for j in jobs if j.id == job_id)
    assert job.submitter == "api_key:abc123"


@pytest.mark.asyncio
async def test_get_job_surfaces_submitter(tmp_wiki):
    """get_job() must read back the submitter enqueue() recorded."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "file.pdf"}, submitter="api_key:abc123")
    job = await q.get_job(job_id)
    assert job is not None
    assert job.submitter == "api_key:abc123"


@pytest.mark.asyncio
async def test_dequeued_job_has_submitter_field(tmp_wiki):
    """Dequeued Job object must expose the submitter enqueue() recorded."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    await q.enqueue("ingest", {"source": "file.pdf"}, submitter="user:42")
    job = await q.dequeue()
    assert job is not None
    assert job.submitter == "user:42"


@pytest.mark.asyncio
async def test_enqueue_many_records_submitter(tmp_wiki):
    """enqueue_many() must record the given submitter on every child job."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    ids = await q.enqueue_many(
        "ingest", [{"source": "a"}, {"source": "b"}], submitter="api_key:parent",
    )
    jobs = {j.id: j for j in await q.list_jobs()}
    assert all(jobs[i].submitter == "api_key:parent" for i in ids)


@pytest.mark.asyncio
async def test_submitter_migration_adds_column_to_existing_db(tmp_wiki):
    """Simulates a pre-step-8 DB that lacks the submitter column."""
    db_path = tmp_wiki / ".synthadoc" / "jobs.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(db_path) as db:
        await db.execute("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                operation TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                retries INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                result TEXT,
                progress TEXT,
                retry_after TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await db.execute(
            "INSERT INTO jobs (id, operation, payload) VALUES ('old1', 'ingest', '{}')"
        )
        await db.commit()
    q = JobQueue(db_path)
    await q.init()  # must not raise — ALTER TABLE ADD COLUMN is idempotent
    jobs = await q.list_jobs()
    assert any(j.id == "old1" for j in jobs)
    job = next(j for j in jobs if j.id == "old1")
    assert job.submitter is None
    # init() again on the now-migrated DB must still be a no-op, not an error.
    await q.init()
    jobs_again = await q.list_jobs()
    assert any(j.id == "old1" for j in jobs_again)


# ---- enqueue()/enqueue_many() require submitter (4.2) -----------------------

@pytest.mark.asyncio
async def test_enqueue_missing_submitter_raises_type_error(tmp_wiki):
    """A call site that forgets submitter entirely must fail loudly (missing kwarg)."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    with pytest.raises(TypeError):
        await q.enqueue("ingest", {"source": "x"})  # type: ignore[call-arg]


@pytest.mark.asyncio
async def test_enqueue_none_submitter_raises_type_error(tmp_wiki):
    """A call site that passes submitter=None must not silently insert an untracked row."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    with pytest.raises(TypeError):
        await q.enqueue("ingest", {"source": "x"}, submitter=None)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_enqueue_empty_string_submitter_raises_type_error(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    with pytest.raises(TypeError):
        await q.enqueue("ingest", {"source": "x"}, submitter="")


@pytest.mark.asyncio
async def test_enqueue_non_string_submitter_raises_type_error(tmp_wiki):
    """A truthy non-str value (e.g. 5) must be rejected, not just a falsy one."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    with pytest.raises(TypeError):
        await q.enqueue("ingest", {"source": "x"}, submitter=5)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_enqueue_many_missing_submitter_raises_type_error(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    with pytest.raises(TypeError):
        await q.enqueue_many("ingest", [{"source": "x"}])  # type: ignore[call-arg]


@pytest.mark.asyncio
async def test_enqueue_many_non_string_submitter_raises_type_error(tmp_wiki):
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    with pytest.raises(TypeError):
        await q.enqueue_many("ingest", [{"source": "x"}], submitter=5)  # type: ignore[arg-type]


# ---- the pending-job cap and QueueFull (4.4) --------------------------------

async def _seed_pending(q, submitter: str, count: int = 200) -> list[str]:
    """*count* pending jobs for *submitter* in one transaction. The cap tests need a full
    queue, not 200 separate enqueue calls: each call opens its own SQLite connection (and,
    in WAL mode, creates and deletes the -wal/-shm files), which on a slow Windows runner
    took long enough to hit the 60 s test timeout. enqueue_many is never checked against the
    cap, and the cap counts rows, so the queue ends up in the same state."""
    return await q.enqueue_many(
        "ingest", [{"source": f"f{i}"} for i in range(count)], submitter=submitter)

@pytest.mark.asyncio
async def test_cap_not_enforced_by_default(tmp_wiki):
    """With enforce=False (the default), the cap must never fire."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
    await q.init()
    await _seed_pending(q, "api_key:busy", 204)
    await q.enqueue("ingest", {"source": "f204"}, submitter="api_key:busy")  # the checked path
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert len(pending) == 205


@pytest.mark.asyncio
async def test_cap_refuses_the_201st_pending_job_when_enforced(tmp_wiki):
    from synthadoc.core.queue import QueueFull
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", enforce=True)
    await q.init()
    await _seed_pending(q, "api_key:busy")
    with pytest.raises(QueueFull) as exc_info:
        await q.enqueue("ingest", {"source": "f200"}, submitter="api_key:busy")
    assert exc_info.value.submitter == "api_key:busy"
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert len(pending) == 200  # the 201st was rejected, not silently inserted


@pytest.mark.asyncio
async def test_cap_is_per_submitter(tmp_wiki):
    """A different submitter must not be blocked by another submitter's full queue."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", enforce=True)
    await q.init()
    await _seed_pending(q, "api_key:busy")
    job_id = await q.enqueue("ingest", {"source": "other"}, submitter="api_key:other")
    assert job_id is not None


@pytest.mark.asyncio
async def test_cap_applies_to_local_submitter_too(tmp_wiki):
    """The cap has no per-submitter exemption — local:local is a normal submitter."""
    from synthadoc.core.queue import QueueFull
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", enforce=True)
    await q.init()
    await _seed_pending(q, "local:local")
    with pytest.raises(QueueFull):
        await q.enqueue("ingest", {"source": "f200"}, submitter="local:local")


@pytest.mark.asyncio
async def test_enqueue_many_never_refused_by_cap(tmp_wiki):
    """Child jobs from enqueue_many are exempt from the cap even over the limit."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", enforce=True)
    await q.init()
    await _seed_pending(q, "api_key:busy")
    ids = await q.enqueue_many(
        "ingest", [{"source": "child1"}, {"source": "child2"}], submitter="api_key:busy",
    )
    assert len(ids) == 2
    pending = await q.list_jobs(status=JobStatus.PENDING)
    assert len(pending) == 202


@pytest.mark.asyncio
async def test_cap_counts_only_pending_not_completed(tmp_wiki):
    """A submitter's completed jobs must not count against their pending cap."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", enforce=True)
    await q.init()
    ids = await _seed_pending(q, "api_key:busy")
    async with aiosqlite.connect(tmp_wiki / ".synthadoc" / "jobs.db") as db:
        await db.executemany("UPDATE jobs SET status='completed' WHERE id=?", [(i,) for i in ids])
        await db.commit()
    # All 200 are completed, not pending, so the submitter is nowhere near the cap.
    job_id = await q.enqueue("ingest", {"source": "f200"}, submitter="api_key:busy")
    assert job_id is not None


# ---- resume()/retry() keep submitter (7c-5) ---------------------------------

@pytest.mark.asyncio
async def test_resume_keeps_submitter(tmp_wiki):
    """resume()-style re-pending (via retry()) must not touch submitter."""
    q = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db", max_retries=1, backoff_base_seconds=0)
    await q.init()
    job_id = await q.enqueue("ingest", {"source": "x"}, submitter="api_key:resumer")
    await q.dequeue()
    await q.fail(job_id, "transient")  # → dead, since max_retries=1
    dead = next(j for j in await q.list_jobs() if j.id == job_id)
    assert dead.status == JobStatus.DEAD
    await q.retry(job_id)
    resumed = next(j for j in await q.list_jobs() if j.id == job_id)
    assert resumed.status == JobStatus.PENDING
    assert resumed.submitter == "api_key:resumer"
