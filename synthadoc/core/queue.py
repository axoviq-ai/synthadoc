# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations
import asyncio
import json
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional
import aiosqlite

from synthadoc.security.redact import redact_text


class JobStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"
    SKIPPED = "skipped"       # deliberately not retried (e.g. domain auto-blocked)
    CANCELLED = "cancelled"   # pending job cancelled by user

    @property
    def is_terminal(self) -> bool:
        """True when the job has reached a final state and will not progress further.

        Defined by exclusion: every status is terminal except PENDING and
        IN_PROGRESS.  Adding a new status to this enum makes it terminal
        automatically unless it is explicitly added here.
        """
        return self not in (JobStatus.PENDING, JobStatus.IN_PROGRESS)


@dataclass
class Job:
    id: str
    operation: str
    payload: dict
    status: JobStatus
    retries: int
    error: Optional[str]
    created_at: Optional[str] = None
    result: Optional[dict] = None
    progress: Optional[dict] = None
    retry_after: Optional[str] = None
    submitter: Optional[str] = None


_MAX_BACKOFF_SECONDS: int = 300
_MAX_PENDING_PER_SUBMITTER: int = 200


class QueueFull(Exception):
    """Raised by ``enqueue`` when *submitter* already has too many pending jobs.

    Not raised by ``enqueue_many``: those are child jobs a worker spawns mid-run, and
    refusing one would strand a job already accepted (see the pending-job cap docs).
    """

    def __init__(self, submitter: str) -> None:
        super().__init__(f"submitter {submitter!r} has reached the pending-job limit")
        self.submitter = submitter


class JobQueue:
    def __init__(self, db_path: Path, max_retries: int = 3,
                 backoff_base_seconds: int = 5, enforce: bool = False) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._enforce = enforce
        self._lock = asyncio.Lock()
        # Round-robin dequeue state (step 8, 4.5): submitter -> the sequence number it
        # was last dequeued at. An increasing integer, not time.monotonic(): two
        # dequeues close enough together could land on the same clock tick (~15ms
        # resolution on some platforms) and tie, letting the same submitter win twice
        # in a row — a plain counter under the same lock never ties (William, review).
        # In-memory only, resets on restart — every submitter starts equal, which
        # collapses to plain FIFO-by-creation for the first round after a restart. One
        # entry per submitter ever served, never evicted (accepted for today's
        # population; a constraint for step 7b if schedules get their own submitter).
        self._last_dequeued: dict[Optional[str], int] = {}
        self._dequeue_seq: int = 0

    def _backoff_delay(self, new_retries: int) -> int:
        """Exponential backoff delay in seconds for the given retry count.

        Returns 0 when backoff_base_seconds is 0 (disabled, used in tests).
        """
        if self._backoff_base_seconds <= 0:
            return 0
        return min(self._backoff_base_seconds * (2 ** (new_retries - 1)),
                   _MAX_BACKOFF_SECONDS)

    _DEFAULT_JOB_TIMEOUT_SECONDS: int = 600  # matches [server] job_timeout_seconds default

    async def init(self, stale_pending_seconds: int | None = None) -> None:
        if stale_pending_seconds is None:
            stale_pending_seconds = self._DEFAULT_JOB_TIMEOUT_SECONDS * 2
        async with aiosqlite.connect(self._path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA synchronous=NORMAL")
            await db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    operation TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    retries INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    result TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                )""")
            # Migrate existing DBs that predate the result column
            try:
                await db.execute("ALTER TABLE jobs ADD COLUMN result TEXT")
            except Exception:
                pass  # column already exists
            # Migrate existing DBs that predate the progress column
            try:
                await db.execute("ALTER TABLE jobs ADD COLUMN progress TEXT")
            except Exception:
                pass  # column already exists
            # Migrate existing DBs that predate the retry_after column
            try:
                await db.execute("ALTER TABLE jobs ADD COLUMN retry_after TEXT")
            except Exception:
                pass  # column already exists
            # Migrate existing DBs that predate the submitter column — NULL means a job
            # enqueued before this column existed, or a child job with no outside caller.
            try:
                await db.execute("ALTER TABLE jobs ADD COLUMN submitter TEXT")
            except Exception:
                pass  # column already exists
            # Speeds up the pending-job cap's COUNT (status, submitter) and dequeue()'s
            # per-submitter grouping (review: both were full table scans without this).
            # retry_after makes this a covering index for dequeue's eligibility check
            # (status='pending' AND (retry_after IS NULL OR retry_after <= now)), so
            # SQLite never touches the base table row — ~4x faster than status+submitter
            # alone, which still had to visit every matching row just to read retry_after.
            # created_at last lets it jump straight to each group's minimum instead of
            # scanning every row in the group (and needs no separate sort step in the
            # dequeue's final per-submitter fetch, which sorts by the same column).
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_status_submitter_retry_created "
                "ON jobs(status, submitter, retry_after, created_at)"
            )
            # Jobs left in_progress from a crashed session can never complete —
            # mark them failed so the worker isn't blocked indefinitely on restart.
            await db.execute(
                "UPDATE jobs SET status='failed', error='server restarted while job was running' "
                "WHERE status='in_progress'"
            )
            # Pending jobs older than the stale window are zombies from a previous
            # server session — cancel them so they don't block fresh work.
            await db.execute(
                "UPDATE jobs SET status='cancelled', "
                "error='expired — job was pending for too long before server restart' "
                "WHERE status='pending' AND created_at < datetime('now', ?)",
                (f"-{stale_pending_seconds} seconds",),
            )
            await db.commit()

    @staticmethod
    def _check_submitter(submitter: str) -> None:
        if not isinstance(submitter, str) or not submitter:
            raise TypeError("submitter must be a non-empty str")

    async def enqueue(self, operation: str, payload: dict, *, submitter: str) -> str:
        """Enqueue one job. Raises ``QueueFull`` if *submitter* is at the pending-job cap
        and enforcement is on (constructor's ``enforce``); never when enforcement is off."""
        self._check_submitter(submitter)
        job_id = uuid.uuid4().hex
        async with self._lock:
            async with aiosqlite.connect(self._path) as db:
                if self._enforce:
                    async with db.execute(
                        "SELECT COUNT(*) FROM jobs WHERE submitter=? AND status='pending'",
                        (submitter,),
                    ) as cur:
                        row = await cur.fetchone()
                    if (row[0] if row else 0) >= _MAX_PENDING_PER_SUBMITTER:
                        raise QueueFull(submitter)
                await db.execute(
                    "INSERT INTO jobs (id,operation,payload,status,submitter) "
                    "VALUES (?,?,?,'pending',?)",
                    (job_id, operation, json.dumps(payload), submitter),
                )
                await db.commit()
        return job_id

    async def enqueue_many(self, operation: str, payloads: list[dict], *, submitter: str) -> list[str]:
        """Enqueue multiple jobs in a single connection and transaction.

        Never checked against the pending-job cap — see ``QueueFull``.
        """
        self._check_submitter(submitter)
        job_ids = [uuid.uuid4().hex for _ in payloads]
        async with aiosqlite.connect(self._path) as db:
            await db.executemany(
                "INSERT INTO jobs (id,operation,payload,status,submitter) "
                "VALUES (?,?,?,'pending',?)",
                [(jid, operation, json.dumps(p), submitter) for jid, p in zip(job_ids, payloads)],
            )
            await db.commit()
        return job_ids

    _ELIGIBLE = "status='pending' AND (retry_after IS NULL OR retry_after <= datetime('now'))"

    def _pick_round_robin_submitter(self, groups: list[aiosqlite.Row]) -> Optional[str]:
        """*groups* is one row per distinct submitter among eligible rows — (submitter,
        oldest), where *oldest* is that submitter's earliest eligible created_at — from
        a ``GROUP BY submitter`` query, not one row per job (review: fetching every
        pending row's full payload to rank them made dequeue scale with total pending
        rows, including the very child jobs the cap exempts, instead of with the
        number of distinct submitters).

        Picks whichever submitter was dequeued longest ago (or never); ties (several
        submitters never served) break on whoever's oldest eligible row is oldest —
        with one submitter this always picks that submitter, i.e. today's plain FIFO.
        """
        best_submitter = None
        best_last = None
        best_oldest = None
        for g in groups:
            submitter = g["submitter"]
            last = self._last_dequeued.get(submitter, -1)
            oldest = g["oldest"]
            if (best_last is None or last < best_last
                    or (last == best_last and oldest < best_oldest)):
                best_submitter, best_last, best_oldest = submitter, last, oldest
        return best_submitter

    async def dequeue(self) -> Optional[Job]:
        async with self._lock:
            async with aiosqlite.connect(self._path) as db:
                db.row_factory = aiosqlite.Row
                async with db.execute(
                    f"SELECT submitter, MIN(created_at) AS oldest FROM jobs "
                    f"WHERE {self._ELIGIBLE} GROUP BY submitter"
                ) as cur:
                    groups = await cur.fetchall()
                if not groups:
                    return None
                winner = self._pick_round_robin_submitter(groups)
                where = "submitter IS NULL" if winner is None else "submitter = ?"
                params = () if winner is None else (winner,)
                async with db.execute(
                    f"SELECT * FROM jobs WHERE {where} AND {self._ELIGIBLE} "
                    "ORDER BY created_at LIMIT 1",
                    params,
                ) as cur:
                    row = await cur.fetchone()
                if not row:
                    return None  # the winning submitter's row went stale between the two queries
                await db.execute("UPDATE jobs SET status='in_progress' WHERE id=?", (row["id"],))
                await db.commit()
                self._dequeue_seq += 1
                self._last_dequeued[row["submitter"]] = self._dequeue_seq
                return Job(id=row["id"], operation=row["operation"],
                           payload=json.loads(row["payload"]),
                           status=JobStatus.IN_PROGRESS,
                           retries=row["retries"], error=row["error"],
                           created_at=row["created_at"],
                           result=json.loads(row["result"]) if row["result"] else None,
                           progress=json.loads(row["progress"]) if row["progress"] else None,
                           retry_after=row["retry_after"],
                           submitter=row["submitter"])

    async def complete(self, job_id: str, result: Optional[dict] = None) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                "UPDATE jobs SET status='completed', result=? WHERE id=?",
                (json.dumps(result) if result else None, job_id),
            )
            await db.commit()

    async def update_progress(self, job_id: str, data: dict) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                "UPDATE jobs SET progress=? WHERE id=?",
                (json.dumps(data), job_id),
            )
            await db.commit()

    async def fail(self, job_id: str, error: str, *, min_delay: int = 0) -> None:
        """Count a failed attempt; try again no sooner than *min_delay* seconds."""
        error = redact_text(error)
        async with aiosqlite.connect(self._path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT retries FROM jobs WHERE id=?", (job_id,)) as cur:
                row = await cur.fetchone()
            retries = (row["retries"] + 1) if row else 1
            new_status = JobStatus.DEAD if retries >= self._max_retries else JobStatus.PENDING
            if new_status == JobStatus.PENDING:
                delay = max(self._backoff_delay(retries), min_delay)
                if delay > 0:
                    await db.execute(
                        "UPDATE jobs SET status=?,retries=?,error=?,"
                        "retry_after=datetime('now',?) WHERE id=?",
                        (new_status, retries, error, f"+{delay} seconds", job_id),
                    )
                else:
                    await db.execute(
                        "UPDATE jobs SET status=?,retries=?,error=?,retry_after=NULL WHERE id=?",
                        (new_status, retries, error, job_id),
                    )
            else:
                await db.execute(
                    "UPDATE jobs SET status=?,retries=?,error=?,retry_after=NULL WHERE id=?",
                    (new_status, retries, error, job_id),
                )
            await db.commit()

    async def requeue(self, job_id: str, error: str = "") -> None:
        """Reset a job to pending without incrementing the retry counter.

        Used for transient infrastructure errors (rate limits, server overload)
        that should not count against the job's retry budget.
        """
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                "UPDATE jobs SET status='pending', error=? WHERE id=?",
                (redact_text(error) or None, job_id),
            )
            await db.commit()

    async def fail_permanent(self, job_id: str, error: str) -> None:
        """Fail a job immediately with no retry — for non-transient errors."""
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                "UPDATE jobs SET status='dead',error=? WHERE id=?",
                (redact_text(error), job_id),
            )
            await db.commit()

    async def skip(self, job_id: str, reason: str) -> None:
        """Mark a job as skipped — deliberately not retried (e.g. domain auto-blocked)."""
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                "UPDATE jobs SET status='skipped',error=? WHERE id=?",
                (redact_text(reason), job_id),
            )
            await db.commit()

    async def delete(self, job_id: str, audit_db=None) -> None:
        if audit_db:
            await audit_db.record_audit_event(job_id, "job_deleted", {"deleted_by": "user"})
        async with aiosqlite.connect(self._path) as db:
            await db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            await db.commit()

    async def retry(self, job_id: str) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                "UPDATE jobs SET status='pending',retries=0,error=NULL,retry_after=NULL WHERE id=?",
                (job_id,),
            )
            await db.commit()

    async def cancel_pending(self) -> int:
        """Mark all pending jobs as cancelled. Returns the number of jobs cancelled."""
        async with aiosqlite.connect(self._path) as db:
            async with db.execute("SELECT COUNT(*) FROM jobs WHERE status='pending'") as cur:
                row = await cur.fetchone()
                count = row[0] if row else 0
            await db.execute(
                "UPDATE jobs SET status='cancelled', error='cancelled by user' WHERE status='pending'"
            )
            await db.commit()
        return count

    async def purge(self, older_than_days: int) -> int:
        async with aiosqlite.connect(self._path) as db:
            async with db.execute(
                "SELECT COUNT(*) FROM jobs WHERE status IN ('completed','dead') "
                "AND created_at < datetime('now', ?)",
                (f"-{older_than_days} days",)
            ) as cur:
                row = await cur.fetchone()
                count = row[0] if row else 0
            await db.execute(
                "DELETE FROM jobs WHERE status IN ('completed','dead') "
                "AND created_at < datetime('now', ?)",
                (f"-{older_than_days} days",)
            )
            await db.commit()
        return count

    _SORT_COLUMNS = {"created_at", "status", "operation"}

    async def list_jobs(
        self,
        status: Optional[JobStatus | list[JobStatus]] = None,
        sort_by: str = "created_at",
        order: str = "asc",
    ) -> list[Job]:
        col = sort_by if sort_by in self._SORT_COLUMNS else "created_at"
        direction = "DESC" if order.lower() == "desc" else "ASC"
        statuses = ([status] if isinstance(status, JobStatus) else status) if status else None
        async with aiosqlite.connect(self._path) as db:
            db.row_factory = aiosqlite.Row
            if statuses:
                placeholders = ",".join("?" * len(statuses))
                q = f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY {col} {direction}"
                args: tuple = tuple(s.value for s in statuses)
            else:
                q = f"SELECT * FROM jobs ORDER BY {col} {direction}"
                args = ()
            async with db.execute(q, args) as cur:
                rows = await cur.fetchall()
            return [Job(id=r["id"], operation=r["operation"],
                        payload=json.loads(r["payload"]),
                        status=JobStatus(r["status"]),
                        retries=r["retries"], error=r["error"],
                        created_at=r["created_at"],
                        result=json.loads(r["result"]) if r["result"] else None,
                        progress=json.loads(r["progress"]) if r["progress"] else None,
                        retry_after=r["retry_after"],
                        submitter=r["submitter"],
                        ) for r in rows]

    async def has_pending_jobs(self) -> bool:
        """Return True if any job is in PENDING or IN_PROGRESS state.

        Used by the sensitive-data background scan loop to pause
        scanning while the job queue has active work.
        """
        jobs = await self.list_jobs(status=[JobStatus.PENDING, JobStatus.IN_PROGRESS])
        return len(jobs) > 0

    async def get_job(self, job_id: str) -> Optional[Job]:
        """Return a single job by ID, or None if not found."""
        async with aiosqlite.connect(self._path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)) as cur:
                row = await cur.fetchone()
        if row is None:
            return None
        return Job(
            id=row["id"], operation=row["operation"],
            payload=json.loads(row["payload"]),
            status=JobStatus(row["status"]),
            retries=row["retries"], error=row["error"],
            created_at=row["created_at"],
            result=json.loads(row["result"]) if row["result"] else None,
            progress=json.loads(row["progress"]) if row["progress"] else None,
            retry_after=row["retry_after"],
            submitter=row["submitter"],
        )
