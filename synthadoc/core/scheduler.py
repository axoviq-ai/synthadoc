# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from synthadoc.utils import fmt_ts as _fmt_ts
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from synthadoc.auth import keys as _auth_keys
from synthadoc.core.schedule_ops import ScheduledCommand, parse_schedulable
from synthadoc.security.redact import redact_text
from synthadoc.utils import atomic_write_text

if TYPE_CHECKING:
    from synthadoc.storage.log import AuditDB

logger = logging.getLogger("synthadoc.scheduler")

_running_tasks: set[asyncio.Task] = set()  # strong references prevent GC cancellation

# The six fields an entry's tag covers (step 7 design doc, 4.2) — op/cron/wiki so a tampered
# entry can't change what runs, creator/scopes so it can't change who approved it or with
# what rights, id so one entry's tag cannot be copied onto another's.
_SIGNED_FIELDS = ("id", "op", "cron", "wiki", "creator", "scopes")
_FULL_SCOPES = ",".join(sorted(_auth_keys.SCOPES))
_ACTION_NAME: dict[tuple[str, ...], str] = {
    ("ingest",): "ingest", ("lint", "run"): "lint", ("scaffold",): "scaffold",
}


class ScheduleConfirmError(Exception):
    """`schedule confirm` refuses to sign *entry_id*: ``reason`` is shown to the operator."""

    def __init__(self, entry_id: str, reason: str) -> None:
        super().__init__(f"{entry_id}: {reason}")
        self.entry_id = entry_id
        self.reason = reason


class ScheduleConfirmPartialError(Exception):
    """`schedule confirm` with no entry_id confirmed `confirmed` and refused the rest
    (`failures`, as (entry_id, reason) pairs) — the good ones are already persisted."""

    def __init__(self, confirmed: list[str], failures: list[tuple[str, str]]) -> None:
        super().__init__(f"{len(confirmed)} confirmed, {len(failures)} failed")
        self.confirmed = confirmed
        self.failures = failures


@dataclass
class ScheduleEntry:
    op: str
    cron: str
    wiki: str
    id: str = field(default_factory=lambda: f"sched-{uuid.uuid4().hex[:8]}")
    creator: str = "local:local"   # Principal.subject at creation time
    scopes: str = ""               # creator's scopes at creation time, sorted & comma-joined —
                                    # always the explicit list once written by add/apply/confirm,
                                    # never "" as a shorthand for "every scope" (see Scheduler.add)
    tag: str = ""                  # integrity.sign(...) over _SIGNED_FIELDS; "" = untagged
    state: str = ""                # "ok"|"unsigned"|"not-allowed"|"suspended"|"n/a" — see entry_state
    next_run: str = ""
    last_run: str = ""
    last_result: str = ""


# ------------------------------------------------------------------
# Integrity tag (step 7 design doc, 4.2) — never touches the secret store with [auth] enforce
# off; callers (Scheduler.add/apply/confirm) are responsible for that gating, not this module.
# ------------------------------------------------------------------

# Cached per process (keyed by wiki_root), not re-opened per entry per cron tick — the
# design doc said the fire loop loads the signing key once; Peter's review found
# entry_is_valid re-opening the store and re-reading the key for every entry on every
# tick instead. Rotating schedule-signing-key needs a server restart (to drop this
# cache) plus `schedule confirm` (to re-sign under the new key) — see the release notes.
_signing_key_cache: dict[str, object] = {}


def _signing_key(wiki_root: Path):
    from synthadoc.security import integrity, paths as sec_paths, secret_store
    cache_key = str(wiki_root)
    cached = _signing_key_cache.get(cache_key)
    if cached is not None:
        return cached
    wiki_id = sec_paths.ensure_wiki_id(wiki_root)
    store = secret_store.open_store(wiki_root=wiki_root)
    key = integrity.load_or_create_key(
        store, secret_store.SecretRef("auth", wiki_id, "schedule-signing-key"))
    _signing_key_cache[cache_key] = key
    return key


def _tag_payload(entry: dict) -> dict:
    return {k: entry.get(k, "") for k in _SIGNED_FIELDS}


def sign_entry(entry: dict, wiki_root: Path) -> str:
    from synthadoc.security import integrity
    return integrity.sign(_tag_payload(entry), key=_signing_key(wiki_root), context="schedule")


def entry_is_valid(entry: dict, wiki_root: Path) -> bool:
    """True only when *entry* carries a tag that verifies against its own six signed fields."""
    from synthadoc.security import integrity
    tag = entry.get("tag", "")
    if not tag:
        return False
    try:
        key = _signing_key(wiki_root)
    except Exception:
        return False
    return integrity.verify(_tag_payload(entry), tag, key=key, context="schedule")


# ------------------------------------------------------------------
# Creator status and scope sufficiency (4.4/4.5) — synchronous; the async fire loop wraps
# the whole call in asyncio.to_thread rather than threading each AuthStore call separately.
# ------------------------------------------------------------------

def _creator_still_valid(creator: str, snapshot_scopes: frozenset, wiki_root: Path) -> bool:
    """A creator that's disabled, revoked, demoted below its own snapshot, or unresolvable
    is no longer valid. local/local_admin (the CLI and the admin listener) never are —
    AuthStore is not even opened for them."""
    kind, _, ident = creator.partition(":")
    if kind in ("local", "local_admin"):
        return True
    from synthadoc.auth.store import AuthStore
    store = AuthStore.open(wiki_root, create=False)
    if store is None:
        return False
    if kind == "user":
        rec = store.get_user(ident)
        if rec is None or rec.status() != "active":
            return False
        return snapshot_scopes <= frozenset(_auth_keys.ROLE_SCOPES[rec.role])
    if kind == "api_key":
        rec = next((k for k in store.list_keys(include_inactive=True) if k.key_id == ident), None)
        if rec is None or rec.status() != "active":
            return False
        return snapshot_scopes <= frozenset(rec.scopes)
    return False  # an unrecognised subject shape — fail closed


def _op_scope_ok(parsed: ScheduledCommand, snapshot_scopes: frozenset) -> bool:
    from synthadoc.auth.scope_map import action_scope
    needed = action_scope(_ACTION_NAME[parsed.command])
    if parsed.command == ("ingest",) and "--force" in parsed.flags:
        return needed in snapshot_scopes and "operate" in snapshot_scopes   # as for a forced ingest anywhere else
    return needed in snapshot_scopes


def _entry_scopes(entry: dict) -> frozenset:
    return frozenset(s for s in entry.get("scopes", "").split(",") if s)


def check_entry(entry: dict, wiki_root: Path) -> tuple[str, str]:
    """(state, detail) — one function the fire loop and entry_state both call, so they
    cannot disagree (design doc, 4.3/4.4/4.8; Peter's review found them as two separately
    maintained copies). state is "ok"/"not-allowed"/"unsigned"/"suspended"; detail is a
    human-readable reason for the skip-and-log line, empty when state is "ok". Never
    signs or mutates anything — assumes the caller already knows enforcement is on."""
    parsed = parse_schedulable(entry.get("op", ""))
    if parsed is None:
        return "not-allowed", "op is not on the allowlist"
    if not entry_is_valid(entry, wiki_root):
        return "unsigned", "entry is unsigned or tampered"
    scopes = _entry_scopes(entry)
    creator = entry.get("creator") or "local:local"
    if not _creator_still_valid(creator, scopes, wiki_root):
        return "suspended", "creator is no longer active or has been demoted"
    if not _op_scope_ok(parsed, scopes):
        if parsed.command == ("ingest",) and "--force" in parsed.flags and "operate" not in scopes:
            return "suspended", "a forced ingest needs the operate scope, which the creator's scopes do not include"
        return "suspended", "creator's scopes do not cover this op"
    return "ok", ""


def entry_state(entry: dict, wiki_root: Path, enforce: bool) -> str:
    """"ok" | "unsigned" | "not-allowed" | "suspended" | "n/a" — the same checks the fire
    loop runs, run again here for display. Never signs or mutates anything. "n/a" with
    enforce off, without opening the store at all (consistent with never touching it then)."""
    if not enforce:
        return "n/a"
    state, _detail = check_entry(entry, wiki_root)
    return state


class Scheduler:
    def __init__(self, wiki: str, wiki_root: str, *, enforce: bool = False) -> None:
        self._wiki = wiki
        self._wiki_root = Path(wiki_root)
        self._path = self._wiki_root / ".synthadoc" / "schedules.json"
        self._enforce = enforce

    def add(self, op: str, cron: str, *, creator: str = "local:local",
            scopes: Optional[frozenset] = None) -> str:
        """*scopes* is the creator's actual scopes at creation time — always written as the
        explicit, sorted list (never "", which would decode to no scopes at all, 4.1/4.2).
        Omitted, it defaults to the full scope list only for a local/local_admin creator
        (matching "local:local" holding every scope); for any other creator, an omitted
        value stays empty rather than silently granting everything — Peter's review found
        apply() could reach this with a non-local creator and an omitted scopes, which
        the old unconditional default would have signed as all-powerful. Signed only when
        [auth] enforce is on; the secret store is never touched otherwise."""
        entry_id = f"sched-{uuid.uuid4().hex[:8]}"
        entries = self._load_raw()
        if scopes is not None:
            scope_list = ",".join(sorted(scopes))
        elif creator.partition(":")[0] in ("local", "local_admin"):
            scope_list = _FULL_SCOPES
        else:
            scope_list = ""
        entry = {"id": entry_id, "op": op, "cron": cron, "wiki": self._wiki,
                 "creator": creator, "scopes": scope_list, "tag": ""}
        if self._enforce:
            entry["tag"] = sign_entry(entry, self._wiki_root)
        entries.append(entry)
        self._save_raw(entries)
        return entry_id

    def remove(self, entry_id: str) -> None:
        self._save_raw([e for e in self._load_raw() if e["id"] != entry_id])

    def list(self) -> list[ScheduleEntry]:
        raw = self._load_raw()
        last_runs = self._fetch_last_runs()
        result = []
        for e in raw:
            cron = e.get("cron", "")
            lr = last_runs.get(e["id"], {})
            result.append(ScheduleEntry(
                id=e["id"],
                op=e["op"],
                cron=cron,
                wiki=e.get("wiki", self._wiki),
                creator=e.get("creator", "local:local"),
                scopes=e.get("scopes", ""),
                tag=e.get("tag", ""),
                state=entry_state(e, self._wiki_root, self._enforce),
                next_run=_cron_next_run(cron),
                last_run=_format_run_ts(lr.get("started_at", "")),
                last_result=lr.get("status", ""),
            ))
        return result

    def apply(self, jobs: list[ScheduleEntry]) -> list[str]:
        return [
            self.add(op=j.op, cron=j.cron, creator=j.creator,
                     scopes=_entry_scopes({"scopes": j.scopes}) if j.scopes else None)
            for j in jobs
        ]

    def _confirm_one(self, e: dict) -> Optional[str]:
        """Attempt to (re-)sign *e* in place. Returns a failure reason, or None on
        success — e is mutated only on success, so a failed entry is left byte-for-byte
        as found. For a local/local_admin creator (including a missing creator key,
        which reads back as "local:local" — a genuinely legacy entry), also (re)writes
        creator/scopes to the full list, so an entry made before the scopes="" bug was
        fixed does not get signed with empty scopes and suspended forever. For any other
        creator, scopes are left as found: the creator must still be active, and its
        snapshot scopes must still cover what the op needs — Peter's review found a
        write-only creator's lint run entry would confirm fine and then show suspended
        forever, since the old code never checked the op's own scope requirement here."""
        parsed = parse_schedulable(e.get("op", ""))
        if parsed is None:
            return "op is not on the allowlist"
        creator = e.get("creator") or "local:local"
        kind = creator.partition(":")[0]
        if kind in ("local", "local_admin"):
            e["creator"] = creator
            e["scopes"] = _FULL_SCOPES
        else:
            scopes = _entry_scopes(e)
            if not _creator_still_valid(creator, scopes, self._wiki_root):
                return "creator cannot be verified"
            if not _op_scope_ok(parsed, scopes):
                return "creator's scopes do not cover this op"
            e["creator"] = creator
        e["tag"] = sign_entry(e, self._wiki_root)
        return None

    def confirm(self, entry_id: Optional[str] = None) -> list[str]:
        """Re-sign one entry (by id) or all entries with a fresh tag — for an entry that was
        added or edited by hand in schedules.json, or that predates this step entirely. Does
        not change op/cron. Confirming a single entry raises on any failure. Confirming
        every entry (entry_id=None) confirms what it can and raises
        ScheduleConfirmPartialError naming the rest, rather than letting one bad entry
        abort the whole batch (Peter's review)."""
        entries = self._load_raw()
        confirmed: list[str] = []
        failures: list[tuple[str, str]] = []
        for e in entries:
            if entry_id is not None and e["id"] != entry_id:
                continue
            reason = self._confirm_one(e)
            if reason is None:
                confirmed.append(e["id"])
            else:
                failures.append((e["id"], reason))
        if confirmed:
            self._save_raw(entries)
        if entry_id is not None:
            if failures:
                raise ScheduleConfirmError(*failures[0])
            if not confirmed:
                raise ScheduleConfirmError(entry_id, "no such entry")
            return confirmed
        if failures:
            raise ScheduleConfirmPartialError(confirmed, failures)
        return confirmed

    # ------------------------------------------------------------------
    # Internal storage
    # ------------------------------------------------------------------

    def _load_raw(self) -> list[dict]:
        if not self._path.exists():
            return []
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []

    def _save_raw(self, entries: list[dict]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self._path, json.dumps(entries, indent=2))

    def _fetch_last_runs(self) -> dict[str, dict]:
        from synthadoc.storage.log import AuditDB
        db = AuditDB(self._wiki_root / ".synthadoc" / "audit.db")

        async def _query():
            await db.init()
            return await db.get_last_run_per_entry()

        coro = _query()
        try:
            return asyncio.run(coro)
        except Exception:
            coro.close()
            return {}


# ------------------------------------------------------------------
# Server-side scheduler loop — runs inside synthadoc serve
# ------------------------------------------------------------------

async def run_scheduler_loop(
    wiki: str, wiki_root: Path, audit_db: "AuditDB", job_timeout_seconds: int,
    enforce: bool = False, orch: object = None,
) -> None:
    """Asyncio background task: fire scheduled jobs at their cron times. *orch* is the live
    Orchestrator, used only to dispatch a passing entry in-process once enforcement is on
    (step 7 design doc, 4.5) — never touched with enforce off."""
    while True:
        now = datetime.now()
        sleep_secs = max(1.0, 60.0 - now.second - now.microsecond / 1_000_000)
        await asyncio.sleep(sleep_secs)

        now = datetime.now()
        try:
            sched = Scheduler(wiki=wiki, wiki_root=str(wiki_root))
            for entry in sched._load_raw():
                if _matches_cron(entry.get("cron", ""), now):
                    task = asyncio.create_task(
                        _run_scheduled_job(entry, wiki, wiki_root, audit_db, job_timeout_seconds,
                                           enforce, orch)
                    )
                    _running_tasks.add(task)
                    task.add_done_callback(_running_tasks.discard)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("scheduler loop error: %s", exc)


def _kill_proc(proc: object) -> None:
    """Kill a subprocess, silently ignoring errors (already exited, no permission, etc.)."""
    if proc is not None:
        try:
            proc.kill()  # type: ignore[union-attr]
        except Exception:
            pass



def _int_option(value: Optional[str]) -> Optional[int]:
    """parse_schedulable already validated this is a positive integer at add/confirm
    time (4.3) — never left to fail here, at fire time."""
    return int(value) if value is not None else None


async def _wait_for_jobs(orch: object, job_ids: list[str], job_timeout_seconds: int) -> tuple[str, str]:
    """Poll every 2s (cli/lint.py's own polling convention) until each job reaches a
    terminal status or job_timeout_seconds elapses. "success" only if every job completed."""
    from synthadoc.core.queue import JobStatus
    deadline = time.monotonic() + job_timeout_seconds
    final: dict[str, JobStatus] = {}
    for job_id in job_ids:
        while job_id not in final:
            job = await orch._queue.get_job(job_id)
            if job is not None and job.status.is_terminal:
                final[job_id] = job.status
                break
            if time.monotonic() >= deadline:
                return "failed", f"timed out after {job_timeout_seconds}s waiting on {job_id}"
            await asyncio.sleep(2.0)
    if all(status == JobStatus.COMPLETED for status in final.values()):
        return "success", "completed: " + ", ".join(job_ids)
    failed = [jid for jid, st in final.items() if st != JobStatus.COMPLETED]
    return "failed", "job(s) did not complete: " + ", ".join(failed)


async def _dispatch_in_process(
    parsed: ScheduledCommand, orch: object, wiki_root: Path, submitter: str,
    job_timeout_seconds: int,
) -> tuple[str, str]:
    """Enqueue *parsed* in-process via orch._queue, using the same payload builders
    POST /jobs/ingest and POST /jobs/lint use (step 7 design doc, 4.5) — never
    orchestrator.ingest()/.lint(), which build smaller, chat/MCP-only payloads."""
    from synthadoc.core.queue import QueueFull
    from synthadoc.core.schedule_dispatch import (
        BatchDirectoryNotFound, BatchDirectoryOutsideWiki, build_ingest_payload,
        build_lint_payload, expand_batch_sources,
    )
    job_ids: list[str] = []
    if parsed.command == ("ingest",):
        force = "--force" in parsed.flags
        max_results = _int_option(parsed.options.get("--max-results") or parsed.options.get("-n"))
        max_source_chars = _int_option(parsed.options.get("--max-source-chars"))
        if "--batch" in parsed.flags:
            try:
                sources = expand_batch_sources(wiki_root, parsed.arguments[0])
            except BatchDirectoryOutsideWiki:
                return "failed", "batch directory is outside the wiki"
            except BatchDirectoryNotFound:
                return "failed", "batch directory not found"
        else:
            sources = parsed.arguments
        enqueued = 0
        try:
            for s in sources:
                payload = build_ingest_payload(s, wiki_root, force=force,
                                               max_results=max_results,
                                               max_source_chars=max_source_chars)
                job_ids.append(await orch._queue.enqueue("ingest", payload, submitter=submitter))
                enqueued += 1
        except QueueFull:
            # Caught, not left as a generic failure (step 7 design doc rev. 3, point 4):
            # enqueue_many's cap exemption is for worker-spawned children, not a top-level
            # scheduled submission, so it is not used here to make this all-or-nothing.
            return "failed", f"{enqueued} of {len(sources)} enqueued (queue full for this schedule)"
    elif parsed.command == ("lint", "run"):
        payload = build_lint_payload(
            parsed.options.get("--scope", "all"),
            auto_resolve="--auto-resolve" in parsed.flags,
            adversarial="--no-adversarial" not in parsed.flags,
            lifecycle="--no-lifecycle" not in parsed.flags,
            check_url_availability=True if "--check-urls" in parsed.flags else None)
        try:
            job_ids.append(await orch._queue.enqueue("lint", payload, submitter=submitter))
        except QueueFull as exc:
            return "failed", f"queue is full for this schedule: {exc}"
    else:  # ("scaffold",)
        domain = getattr(orch, "_cfg", None)
        domain = getattr(getattr(domain, "wiki", None), "domain", "") or ""
        if not domain.strip():
            return "failed", "scaffold domain is blank"
        try:
            job_ids.append(
                await orch._queue.enqueue("scaffold", {"domain": domain}, submitter=submitter))
        except QueueFull as exc:
            return "failed", f"queue is full for this schedule: {exc}"

    if "--wait" in parsed.flags:
        return await _wait_for_jobs(orch, job_ids, job_timeout_seconds)
    return "success", "enqueued: " + ", ".join(job_ids)


async def _run_scheduled_job(
    entry: dict, wiki: str, wiki_root: Path, audit_db: "AuditDB",
    job_timeout_seconds: int, enforce: bool = False, orch: object = None,
) -> None:
    """Execute one scheduled job and record the result in the audit DB.

    With [auth] enforce on, an op that is not on the allowlist, an untagged or tampered
    entry, or a suspended creator is skipped and logged — never attempted, as a subprocess
    or otherwise (step 7 design doc, 4.3/4.4). A passing entry is dispatched in-process via
    *orch* (4.5) — nothing runs as a subprocess once enforcement is on; if *orch* was not
    supplied (a startup wiring bug, not a per-entry problem), the entry is skipped and
    logged rather than falling back to the subprocess path, which would 401 anyway.

    With enforce off, every entry still runs exactly as today: subprocess, allowlisted or
    not, tagged or not.
    """
    op = entry["op"]
    entry_id = entry["id"]
    parsed = None

    if enforce:
        # One check function, shared with entry_state (4.8), so the fire loop and
        # `schedule list` cannot disagree about whether an entry would run.
        state, detail = await asyncio.to_thread(check_entry, entry, wiki_root)
        if state != "ok":
            logger.warning("[schedule] %s  skipped: %s", entry_id, detail)
            return
        parsed = parse_schedulable(op)  # cheap re-parse — check_entry already verified it
        if orch is None:
            logger.error(
                "[schedule] %s  skipped: enforcement is on but no orchestrator was given to "
                "the scheduler loop — a startup wiring bug, not a per-entry issue", entry_id)
            return

    run_id = f"run-{uuid.uuid4().hex[:8]}"
    await audit_db.record_scheduled_run_start(run_id, op, wiki, entry_id)
    logger.info("[schedule] %s  %s  starting", run_id, op)
    t0 = time.monotonic()

    if enforce:
        submitter = f"schedule:{entry_id}"
        try:
            status, detail = await _dispatch_in_process(
                parsed, orch, wiki_root, submitter, job_timeout_seconds)
        except Exception as exc:
            duration = time.monotonic() - t0
            detail = redact_text(str(exc)) or type(exc).__name__
            await audit_db.record_scheduled_run_finish(run_id, "failed", duration, detail)
            logger.error("[schedule] %s  %s  failed: %s", run_id, op, detail)
            return
        duration = time.monotonic() - t0
        # record_scheduled_run_finish's output/error columns hold the enqueued job ids (or
        # what went wrong) for an in-process run — there is no subprocess output to record
        # (step 7 design doc rev. 3, point 13); redacted the same way subprocess output is.
        out = _truncate_output(redact_text(detail))
        if status == "success":
            await audit_db.record_scheduled_run_finish(run_id, "success", duration, output=out)
            logger.info("[schedule] %s  %s  %.1fs  success", run_id, op, duration)
        else:
            await audit_db.record_scheduled_run_finish(run_id, "failed", duration, out)
            logger.warning("[schedule] %s  %s  %.1fs  failed (%s)", run_id, op, duration, out)
        return

    proc = None
    loop = asyncio.get_running_loop()
    try:
        # Not asyncio.create_subprocess_exec: the CLI runs the server on SelectorEventLoop on
        # Windows (an IOCP deadlock fix), and that loop cannot start subprocesses; it raises a
        # NotImplementedError with no message, which is how every scheduled job failed with an
        # empty reason. A thread runs the process on any loop.
        proc = await loop.run_in_executor(
            None, _start_process,
            [sys.executable, "-m", "synthadoc", "-w", wiki, *shlex.split(op)],
            str(wiki_root), {**os.environ, "PYTHONIOENCODING": "utf-8"})
        stdout, stderr = await loop.run_in_executor(
            None, _wait_for_process, proc, job_timeout_seconds)
        duration = time.monotonic() - t0
        # Redact before truncating: a secret cut at the boundary would no longer match a pattern.
        out = _truncate_output(redact_text(stdout.decode(errors="replace").strip()) if stdout else "")

        if proc.returncode == 0:
            await audit_db.record_scheduled_run_finish(run_id, "success", duration, output=out)
            logger.info("[schedule] %s  %s  %.1fs  success", run_id, op, duration)
        else:
            err = f"exit code {proc.returncode}"
            if stderr:
                err += f": {redact_text(stderr.decode(errors='replace').strip())[:300]}"
            await audit_db.record_scheduled_run_finish(run_id, "failed", duration, err, out)
            logger.warning("[schedule] %s  %s  %.1fs  failed (%s)", run_id, op, duration, err)
    except subprocess.TimeoutExpired:     # _wait_for_process has already killed and drained it
        duration = time.monotonic() - t0
        err = f"timed out after {job_timeout_seconds}s"
        await audit_db.record_scheduled_run_finish(run_id, "failed", duration, err)
        logger.warning("[schedule] %s  %s  %.1fs  %s", run_id, op, duration, err)
    except asyncio.CancelledError:
        _kill_proc(proc)                  # the thread waiting on it returns once it is gone
        duration = time.monotonic() - t0
        try:
            await audit_db.record_scheduled_run_finish(run_id, "cancelled", duration)
        except Exception:
            pass
        raise
    except Exception as exc:
        duration = time.monotonic() - t0
        # Some exceptions have no message; the type is what says what went wrong.
        detail = redact_text(str(exc)) or type(exc).__name__
        await audit_db.record_scheduled_run_finish(run_id, "failed", duration, detail)
        logger.error("[schedule] %s  %s  failed: %s", run_id, op, detail)


def _start_process(argv: list, cwd: str, env: dict) -> "subprocess.Popen":
    return subprocess.Popen(argv, cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


_DRAIN_SECONDS = 5      # how long to collect a killed process's last output


def _wait_for_process(proc: "subprocess.Popen", timeout: float) -> tuple:
    """Output of *proc*; past *timeout* it is killed and its pipes drained, then
    ``subprocess.TimeoutExpired`` is raised. Runs in a thread.

    The drain is bounded too: a process the job started can still hold the pipes after the
    kill, and an unbounded wait would run until that one exits."""
    try:
        return proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as expired:
        proc.kill()
        try:
            proc.communicate(timeout=_DRAIN_SECONDS)
        except subprocess.TimeoutExpired:
            pass                                    # give up on the rest of its output
        raise expired


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

_OUTPUT_LIMIT = 500


def _truncate_output(text: str) -> str:
    if len(text) <= _OUTPUT_LIMIT:
        return text
    return text[:_OUTPUT_LIMIT] + "…"


def _cron_next_run(cron: str) -> str:
    """Return the next scheduled datetime string for a cron expression, or ''."""
    try:
        from croniter import croniter
        it = croniter(cron, datetime.now())
        return it.get_next(datetime).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def _format_run_ts(ts: str) -> str:
    """Convert a stored UTC ISO timestamp to local YYYY-MM-DD HH:MM, or '' on error."""
    return _fmt_ts(ts) if ts else ""


def _matches_cron(cron: str, dt: datetime) -> bool:
    """Return True if dt (at minute precision) matches the cron expression."""
    try:
        from croniter import croniter
        return croniter.match(cron, dt)
    except Exception:
        return False
