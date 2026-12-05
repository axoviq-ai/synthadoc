# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Optional

import typer

from synthadoc.cli.main import app
from synthadoc.cli._wiki import resolve_wiki_path, _raise_wiki_not_registered
from synthadoc import errors as E

schedule_app = typer.Typer(help="Manage recurring scheduled operations.")
app.add_typer(schedule_app, name="schedule")


def _resolve_and_validate(wiki: Optional[str]) -> Path:
    if wiki is None:
        E.cli_error(
            E.WIKI_NOT_FOUND,
            "--wiki / -w is required for schedule commands.",
            "Provide a registered wiki name: synthadoc schedule <cmd> -w <name>",
        )
    root = resolve_wiki_path(wiki)
    if not (root / ".synthadoc" / "config.toml").exists():
        _raise_wiki_not_registered(wiki)
    return root


def _load_enforce(root: Path) -> bool:
    from synthadoc.config import load_config
    try:
        cfg = load_config(project_config=root / ".synthadoc" / "config.toml")
    except E.ConfigError as exc:
        E.cli_error(exc.code, str(exc), exc.hint)
    return cfg.auth.enforce


def _normalise(op: str) -> str:
    """"lint" alone needs its subcommand to mean anything — same convenience chat's
    schedule_add already applies before checking the allowlist."""
    return "lint run" if op.strip() == "lint" else op


def _secret_errors():
    """SecretStoreError and IntegrityError, imported lazily like the rest of this
    module's dependencies — the exception tuple to catch around a call that may sign
    an entry (add/apply with enforcement on, confirm always)."""
    from synthadoc.security.integrity import IntegrityError
    from synthadoc.security.secret_store import SecretStoreError
    return (SecretStoreError, IntegrityError)


def _secret_error(exc: Exception) -> None:
    """The design promised a clear CLI message for add, apply and confirm when the
    signing key cannot be read or created — not a raw traceback (Peter's review)."""
    message = getattr(exc, "public_message", str(exc))
    hint = getattr(exc, "hint", "")
    E.cli_error(E.SCHED_SECRET_UNAVAILABLE, message, hint)


@schedule_app.command("add")
def add_cmd(
    op: str = typer.Option(..., "--op", help="synthadoc operation (e.g. 'lint run')"),
    cron: str = typer.Option(..., "--cron", help="Cron expression"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Register a recurring operation with the synthadoc server scheduler."""
    from synthadoc.cli._wiki import resolve_wiki
    wiki = resolve_wiki(wiki)
    from synthadoc.core.scheduler import Scheduler
    from synthadoc.core.schedule_ops import parse_schedulable
    root = _resolve_and_validate(wiki)
    op = _normalise(op)
    enforce = _load_enforce(root)
    # Enforcement off: neither check runs, in the scheduler or here (design doc, 4.3) —
    # every entry still fires exactly as today, allowlisted or not. Peter's review (merge
    # blocker 1) caught this gating missing: the allowlist check must not run unless
    # enforcement is actually on, or every existing user who has never turned auth on
    # would suddenly have schedule add refuse ops it accepts on main today.
    if enforce and parse_schedulable(op) is None:
        E.cli_error(
            E.SCHED_NOT_ALLOWED,
            f"{op!r} is not on the scheduler's allowlist.",
            "Only `lint run`, `scaffold`, and `ingest` of a URL, search, or in-wiki file or "
            "directory may run unattended. See `synthadoc schedule add --help`.",
        )
    sched = Scheduler(wiki=wiki, wiki_root=str(root), enforce=enforce)
    try:
        entry_id = sched.add(op=op, cron=cron)
    except _secret_errors() as exc:
        _secret_error(exc)
    typer.echo(f"Scheduled: {entry_id}")


@schedule_app.command("list")
def list_cmd(wiki: Optional[str] = typer.Option(None, "--wiki", "-w")) -> None:
    """List all synthadoc-registered scheduled jobs with schedule and run history."""
    from synthadoc.cli._wiki import resolve_wiki
    wiki = resolve_wiki(wiki)
    from synthadoc.core.scheduler import Scheduler
    root = _resolve_and_validate(wiki)
    sched = Scheduler(wiki=wiki, wiki_root=str(root), enforce=_load_enforce(root))
    entries = sched.list()
    if not entries:
        typer.echo("No scheduled jobs found.")
        return
    typer.echo(
        f"{'ID':<20} {'Schedule':<18} {'Next Run':<20} {'Last Run':<20} {'Last Result':<14}"
        f" {'State':<11} Command"
    )
    typer.echo("-" * 122)
    for e in entries:
        typer.echo(
            f"{e.id:<20} {(e.cron or '—'):<18} {(e.next_run or '—'):<20}"
            f" {(e.last_run or '—'):<20} {(e.last_result or '—'):<14} {(e.state or '—'):<11} {e.op}"
        )


@schedule_app.command("remove")
def remove_cmd(
    entry_id: str = typer.Argument(...),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Remove a scheduled job by ID."""
    from synthadoc.cli._wiki import resolve_wiki
    wiki = resolve_wiki(wiki)
    from synthadoc.core.scheduler import Scheduler
    root = _resolve_and_validate(wiki)
    sched = Scheduler(wiki=wiki, wiki_root=str(root))
    sched.remove(entry_id)
    typer.echo(f"Removed: {entry_id}")


@schedule_app.command("apply")
def apply_cmd(wiki: Optional[str] = typer.Option(None, "--wiki", "-w")) -> None:
    """Register all jobs declared in [schedule] in the project config."""
    from synthadoc.cli._wiki import resolve_wiki
    wiki = resolve_wiki(wiki)
    from synthadoc.config import load_config
    from synthadoc.core.scheduler import Scheduler, ScheduleEntry
    from synthadoc.core.schedule_ops import parse_schedulable
    root = _resolve_and_validate(wiki)
    try:
        cfg = load_config(project_config=root / ".synthadoc" / "config.toml")
    except E.ConfigError as exc:
        E.cli_error(exc.code, str(exc), exc.hint)
    jobs = [ScheduleEntry(op=_normalise(j.op), cron=j.cron, wiki=wiki) for j in cfg.schedule.jobs]
    # Enforcement off: neither check runs here either (design doc, 4.3; Peter's review,
    # merge blocker 1) — apply must not abort an existing user's whole batch over an op
    # that has always been accepted with auth off.
    if cfg.auth.enforce:
        for j in jobs:
            if parse_schedulable(j.op) is None:
                E.cli_error(
                    E.SCHED_NOT_ALLOWED,
                    f"{j.op!r} (from [[schedule.jobs]] in config.toml) is not on the "
                    "scheduler's allowlist.",
                    "Only `lint run`, `scaffold`, and `ingest` of a URL, search, or in-wiki "
                    "file or directory may run unattended.",
                )
    sched = Scheduler(wiki=wiki, wiki_root=str(root), enforce=cfg.auth.enforce)
    try:
        ids = sched.apply(jobs)
    except _secret_errors() as exc:
        _secret_error(exc)
    for entry_id in ids:
        typer.echo(f"Registered: {entry_id}")


@schedule_app.command("confirm")
def confirm_cmd(
    entry_id: Optional[str] = typer.Argument(
        None, help="Confirm only this entry; omit to confirm every entry"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Re-sign an entry (or every entry) after a hand-edit, a restore, or before turning on
    [auth] enforce for the first time. Does not change what an entry runs or on what
    schedule — only that this machine's operator approved the file as it now reads."""
    from synthadoc.cli._wiki import resolve_wiki
    wiki = resolve_wiki(wiki)
    from synthadoc.core.scheduler import (
        Scheduler, ScheduleConfirmError, ScheduleConfirmPartialError,
    )
    root = _resolve_and_validate(wiki)
    sched = Scheduler(wiki=wiki, wiki_root=str(root))
    try:
        confirmed = sched.confirm(entry_id)
    except ScheduleConfirmPartialError as exc:
        # One bad entry does not abort the batch: the good ones are already persisted.
        for cid in exc.confirmed:
            typer.echo(f"Confirmed: {cid}")
        for cid, reason in exc.failures:
            typer.echo(f"Failed: {cid} ({reason})", err=True)
        raise typer.Exit(1)
    except ScheduleConfirmError as exc:
        E.cli_error(E.SCHED_CONFIRM_FAILED, str(exc),
                   "Fix or remove the entry in schedules.json, then try again.")
    except _secret_errors() as exc:
        _secret_error(exc)
    for cid in confirmed:
        typer.echo(f"Confirmed: {cid}")


@schedule_app.command("run")
def run_cmd(
    op: str = typer.Option(..., "--op", help="Operation to run (e.g. 'lint run')"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Execute a scheduled operation and record the result in the audit trail."""
    from synthadoc.cli._wiki import resolve_wiki
    from synthadoc.storage.log import AuditDB

    wiki_name = resolve_wiki(wiki)
    root = _resolve_and_validate(wiki_name)
    run_id = f"run-{uuid.uuid4().hex[:8]}"

    db = AuditDB(root / ".synthadoc" / "audit.db")
    asyncio.run(db.init())
    asyncio.run(db.record_scheduled_run_start(run_id, op, wiki_name))

    typer.echo(f"[schedule] {run_id}  {op}  starting")
    t0 = time.monotonic()
    try:
        cmd = [sys.executable, "-m", "synthadoc", "-w", wiki_name] + shlex.split(op)
        sub_env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        result = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                                encoding="utf-8", env=sub_env)
        duration = time.monotonic() - t0
        if result.stdout:
            typer.echo(result.stdout, nl=False)
        if result.returncode == 0:
            asyncio.run(db.record_scheduled_run_finish(run_id, "success", duration))
            typer.echo(f"[schedule] {run_id}  {op}  {duration:.1f}s  success")
        else:
            stderr_snippet = result.stderr.strip()[:300] if result.stderr else ""
            err = f"exit code {result.returncode}" + (f": {stderr_snippet}" if stderr_snippet else "")
            asyncio.run(db.record_scheduled_run_finish(run_id, "failed", duration, err))
            if result.stderr:
                typer.echo(result.stderr, nl=False, err=True)
            typer.echo(f"[schedule] {run_id}  {op}  {duration:.1f}s  failed ({err})", err=True)
            raise typer.Exit(result.returncode)
    except typer.Exit:
        raise
    except Exception as exc:
        duration = time.monotonic() - t0
        asyncio.run(db.record_scheduled_run_finish(run_id, "failed", duration, str(exc)))
        typer.echo(f"  {run_id}  {op}  failed: {exc}", err=True)
        raise typer.Exit(1)


@schedule_app.command("history")
def history_cmd(
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    limit: int = typer.Option(20, "--limit", "-n"),
) -> None:
    """Show recent scheduled run history from the audit trail."""
    from synthadoc.cli._wiki import resolve_wiki
    from synthadoc.storage.log import AuditDB

    wiki_name = resolve_wiki(wiki)
    root = _resolve_and_validate(wiki_name)
    db = AuditDB(root / ".synthadoc" / "audit.db")

    async def _fetch():
        await db.init()
        return await db.list_scheduled_runs(limit=limit)

    from synthadoc.core.scheduler import _format_run_ts

    runs = asyncio.run(_fetch())
    if not runs:
        typer.echo("No scheduled run history found.")
        return

    typer.echo(f"{'Run ID':<20} {'Op':<14} {'Started':<20} {'Duration':>10}  Status")
    typer.echo("-" * 72)
    for r in runs:
        dur = f"{r['duration_s']:.1f}s" if r.get("duration_s") is not None else "-"
        started = _format_run_ts(r.get("started_at") or "")
        typer.echo(
            f"{r['run_id']:<20} {r['op']:<14} {started:<20} {dur:>10}  {r.get('status') or '-'}"
        )

    detail_runs = [
        r for r in runs
        if (r.get("status") == "success" and r.get("output"))
        or (r.get("status") != "success" and (r.get("error") or r.get("output")))
    ]
    if detail_runs:
        typer.echo("")
        typer.echo("Details")
        typer.echo("-" * 7)
        for r in detail_runs:
            typer.echo(f"{r['run_id']}  {r['op']}  {r.get('status') or '-'}")
            content = (
                r.get("error") if r.get("status") != "success"
                else r.get("output") or ""
            )
            for line in (content or "").splitlines():
                typer.echo(f"  {line}")
            typer.echo("")
