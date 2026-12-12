# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Audit rows say who caused them."""
from __future__ import annotations

import sqlite3

import pytest

from synthadoc.core.queue import JobQueue
from synthadoc.storage.log import AuditDB

OLD_TABLE = """CREATE TABLE audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, event TEXT NOT NULL,
    timestamp TEXT NOT NULL, metadata TEXT)"""


@pytest.fixture
def dirs(tmp_path):
    sd = tmp_path / ".synthadoc"
    sd.mkdir()
    return sd


async def test_an_old_table_gains_a_nullable_actor_column(dirs):
    with sqlite3.connect(dirs / "audit.db") as db:
        db.execute(OLD_TABLE)
        db.execute("INSERT INTO audit_events (job_id,event,timestamp,metadata) "
                   "VALUES ('j','old','2026-01-01T00:00:00+00:00','{}')")
    audit = AuditDB(dirs / "audit.db")
    await audit.init()
    await audit.init()                                   # idempotent
    events, total = await audit.list_events()
    assert total == 1 and events[0]["event"] == "old" and events[0]["actor"] is None


async def test_an_explicit_actor_is_stored_and_listed(dirs):
    audit = AuditDB(dirs / "audit.db")
    await audit.init()
    await audit.record_audit_event("", "session_admin_read", {"session": "s"}, actor="user:9")
    events, _ = await audit.list_events()
    assert events[0]["actor"] == "user:9"


async def test_a_job_event_takes_the_jobs_submitter(dirs):
    queue = JobQueue(dirs / "jobs.db")
    await queue.init()
    mine = await queue.enqueue("ingest", {"source": "a"}, submitter="key:abc")
    audit = AuditDB(dirs / "audit.db")
    await audit.init()
    await audit.record_audit_event(mine, "cost_gate_exceeded", {})
    await audit.write_event("ingest_failed", job_id=mine)
    events, _ = await audit.list_events()
    assert [e["actor"] for e in events] == ["key:abc", "key:abc"]


async def test_no_submitter_system_or_unknown_job_leaves_the_actor_null(dirs):
    queue = JobQueue(dirs / "jobs.db")
    await queue.init()
    audit = AuditDB(dirs / "audit.db")
    await audit.init()
    await audit.record_audit_event("system", "domain_auto_blocked", {})
    await audit.record_audit_event("no-such-job", "x", {})
    await audit.write_event("y")                         # no job at all
    events, _ = await audit.list_events()
    assert [e["actor"] for e in events] == [None, None, None]


async def test_an_explicit_actor_wins_over_the_jobs_submitter(dirs):
    queue = JobQueue(dirs / "jobs.db")
    await queue.init()
    job = await queue.enqueue("ingest", {"source": "a"}, submitter="key:abc")
    audit = AuditDB(dirs / "audit.db")
    await audit.init()
    await audit.record_audit_event(job, "job_deleted", {}, actor="user:7")
    events, _ = await audit.list_events()
    assert events[0]["actor"] == "user:7"


async def test_a_missing_jobs_database_is_not_an_error(dirs):
    audit = AuditDB(dirs / "audit.db")
    await audit.init()
    await audit.record_audit_event("some-job", "x", {})
    events, _ = await audit.list_events()
    assert events[0]["actor"] is None


async def test_a_job_with_no_submitter_is_looked_up_once(dirs, monkeypatch):
    import aiosqlite
    queue = JobQueue(dirs / "jobs.db")
    await queue.init()
    audit = AuditDB(dirs / "audit.db")
    await audit.init()
    opened = []
    real = aiosqlite.connect

    def counting(path, *a, **k):
        if str(path).endswith("jobs.db"):
            opened.append(path)
        return real(path, *a, **k)

    monkeypatch.setattr("synthadoc.storage.log.aiosqlite.connect", counting)
    for _ in range(5):
        await audit.record_audit_event("not-a-job-yet", "x", {})
    assert len(opened) == 1
