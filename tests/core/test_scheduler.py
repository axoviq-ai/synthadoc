# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from synthadoc.core.scheduler import Scheduler, ScheduleEntry, _run_scheduled_job


def test_schedule_entry_parses_cron():
    entry = ScheduleEntry(op="lint", cron="0 3 * * 0", wiki="research")
    assert entry.op == "lint"
    assert entry.cron == "0 3 * * 0"


def test_apply_returns_ids(tmp_path):
    sched = Scheduler(wiki="my-wiki", wiki_root=str(tmp_path))
    jobs = [
        ScheduleEntry(op="lint run", cron="0 2 * * *", wiki="my-wiki"),
        ScheduleEntry(op="ingest run", cron="0 3 * * *", wiki="my-wiki"),
    ]
    ids = sched.apply(jobs)
    assert len(ids) == 2
    assert all(i.startswith("sched-") for i in ids)


def test_scheduler_apply_from_config(tmp_path):
    """schedule apply registers all jobs declared in config.toml."""
    from synthadoc.config import load_config
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[[schedule.jobs]]\nop = "lint"\ncron = "0 3 * * 0"\n'
        '[[schedule.jobs]]\nop = "ingest --batch raw_sources/"\ncron = "0 2 * * *"\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert len(cfg.schedule.jobs) == 2
    assert cfg.schedule.jobs[0].op == "lint"
    assert cfg.schedule.jobs[1].cron == "0 2 * * *"


# ------------------------------------------------------------------
# _run_scheduled_job — subprocess timeout and outcome recording
# ------------------------------------------------------------------

async def test_run_scheduled_job_timeout_kills_proc(tmp_path):
    """Hanging subprocess: the timeout kills the process, drains pipes, and records 'failed'."""
    import subprocess
    audit_db = AsyncMock()

    mock_proc = MagicMock()
    # First wait times out; the second (after the kill) drains the pipes.
    mock_proc.communicate = MagicMock(
        side_effect=[subprocess.TimeoutExpired("synthadoc", 0.05), (b"", b"")])

    entry = {"id": "sched-test-timeout", "op": "lint"}

    with patch("synthadoc.core.scheduler._start_process", MagicMock(return_value=mock_proc)):
        await _run_scheduled_job(entry, "test-wiki", tmp_path, audit_db, job_timeout_seconds=0.05) # type: ignore

    mock_proc.kill.assert_called_once()
    assert mock_proc.communicate.call_count == 2           # waited, then drained after the kill
    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "failed"
    assert "timed out" in call.args[3]


async def test_run_scheduled_job_success(tmp_path):
    """Subprocess exits 0: audit records 'success'."""
    audit_db = AsyncMock()

    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.communicate = MagicMock(return_value=(b"all good", b""))

    entry = {"id": "sched-test-ok", "op": "lint"}

    with patch("synthadoc.core.scheduler._start_process", MagicMock(return_value=mock_proc)):
        await _run_scheduled_job(entry, "test-wiki", tmp_path, audit_db, job_timeout_seconds=30)

    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "success"


async def test_run_scheduled_job_nonzero_exit(tmp_path):
    """Subprocess exits non-zero: audit records 'failed' with exit code message."""
    audit_db = AsyncMock()

    mock_proc = MagicMock()
    mock_proc.returncode = 2
    mock_proc.communicate = MagicMock(return_value=(b"", b"something failed"))

    entry = {"id": "sched-test-fail", "op": "ingest"}

    with patch("synthadoc.core.scheduler._start_process", MagicMock(return_value=mock_proc)):
        await _run_scheduled_job(entry, "test-wiki", tmp_path, audit_db, job_timeout_seconds=30)

    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "failed"
    assert "exit code 2" in call.args[3]


async def test_run_scheduled_job_cancelled_records_finish_and_reraises(tmp_path):
    """CancelledError: kills proc, drains pipes, records 'cancelled', then re-raises so the
    task is properly cancelled rather than swallowed."""
    import threading
    audit_db = AsyncMock()
    killed = threading.Event()

    def _block_until_killed(timeout=None):
        killed.wait(5)                      # the waiting thread returns once the process is gone
        return b"", b""

    mock_proc = MagicMock()
    mock_proc.kill = MagicMock(side_effect=killed.set)
    mock_proc.communicate = _block_until_killed

    entry = {"id": "sched-test-cancel", "op": "lint"}

    with patch("synthadoc.core.scheduler._start_process", MagicMock(return_value=mock_proc)):
        task = asyncio.create_task(
            _run_scheduled_job(entry, "test-wiki", tmp_path, audit_db, 30)
        )
        await asyncio.sleep(0.2)    # let it reach proc.communicate()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    mock_proc.kill.assert_called_once()
    audit_db.record_scheduled_run_finish.assert_awaited_once()
    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "cancelled"
    assert task.cancelled()


async def test_run_scheduled_job_op_with_spaces_in_path(tmp_path):
    """shlex.split preserves quoted paths with spaces — regression for op.split() bug."""
    audit_db = AsyncMock()
    captured_args = []

    def _fake_start(argv, cwd, env):
        captured_args.extend(argv)
        mock = MagicMock()
        mock.returncode = 0
        mock.communicate = MagicMock(return_value=(b"", b""))
        return mock

    entry = {"id": "sched-spaces", "op": 'ingest "raw sources/my report.pdf"'}

    with patch("synthadoc.core.scheduler._start_process", side_effect=_fake_start):
        await _run_scheduled_job(entry, "test-wiki", tmp_path, audit_db, job_timeout_seconds=30)

    # The path with spaces must arrive as a single argument, not split into two
    assert "raw sources/my report.pdf" in captured_args
    assert "report.pdf" not in [a for a in captured_args if a != "raw sources/my report.pdf"]


def test_save_raw_is_atomic(tmp_path):
    """_save_raw writes via a .tmp sibling then renames — no partial file on failure."""
    sched = Scheduler(wiki="test", wiki_root=str(tmp_path))
    sched.add("ingest", "0 2 * * *")

    # The .tmp file must not be left behind after a successful write
    tmp_file = sched._path.with_suffix(".tmp")
    assert not tmp_file.exists()

    # The target file must be valid JSON and contain the entry
    import json
    data = json.loads(sched._path.read_text())
    assert len(data) == 1
    assert data[0]["op"] == "ingest"


def test_save_raw_uses_unix_line_endings(tmp_path):
    """_save_raw must pass newline="\\n" to write_text regardless of platform.

    A binary-mode read catches the symptom on Windows; the write_text spy
    catches a missing newline= argument on Linux/Mac where Python never
    produces CRLF anyway (so the byte check alone would always pass there).
    """
    import pathlib
    from unittest.mock import patch, call

    real_write_text = pathlib.Path.write_text
    calls: list = []

    def spy(self, data, *args, **kwargs):
        calls.append((args, kwargs))
        return real_write_text(self, data, *args, **kwargs)

    sched = Scheduler(wiki="test", wiki_root=str(tmp_path))
    with patch.object(pathlib.Path, "write_text", spy):
        sched.add("ingest", "0 2 * * *")

    # Verify newline="\n" was passed on every write_text call
    for _, kwargs in calls:
        assert kwargs.get("newline") == "\n", "write_text called without newline='\\n'"
    # Also verify the on-disk bytes contain no CRLF
    assert b"\r\n" not in sched._path.read_bytes()


# ---- redaction of captured output (v1.5.4) ---------------------------------

async def test_scheduled_run_output_and_errors_are_redacted_before_recording(tmp_path):
    audit_db = AsyncMock()
    mock_proc = MagicMock()
    mock_proc.returncode = 1
    mock_proc.communicate = MagicMock(return_value=(
        b"fetched https://h.example/f?api_key=SECRET123&p=1\n",
        b"HTTP 401 Authorization: Bearer abcdefgh12345678"))

    with patch("synthadoc.core.scheduler._start_process", MagicMock(return_value=mock_proc)):
        await _run_scheduled_job({"id": "sched-r", "op": "ingest"}, "w", tmp_path, audit_db,
                                 job_timeout_seconds=30)

    call = audit_db.record_scheduled_run_finish.call_args
    recorded = " ".join(str(a) for a in list(call.args) + list(call.kwargs.values()))
    assert "SECRET123" not in recorded and "abcdefgh12345678" not in recorded
    assert "exit code 1" in recorded and "p=1" in recorded


async def test_scheduled_success_output_is_redacted(tmp_path):
    audit_db = AsyncMock()
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.communicate = MagicMock(return_value=(b"token=hunter2value done", b""))

    with patch("synthadoc.core.scheduler._start_process", MagicMock(return_value=mock_proc)):
        await _run_scheduled_job({"id": "sched-s", "op": "lint"}, "w", tmp_path, audit_db,
                                 job_timeout_seconds=30)

    call = audit_db.record_scheduled_run_finish.call_args
    recorded = " ".join(str(a) for a in list(call.args) + list(call.kwargs.values()))
    assert "hunter2value" not in recorded and "done" in recorded


# ------------------------------------------------------------------
# The server runs on SelectorEventLoop on Windows, which cannot start asyncio subprocesses
# ------------------------------------------------------------------

def test_a_scheduled_job_runs_a_real_process_on_a_selector_loop(tmp_path):
    """`synthadoc serve` sets the Selector loop on Windows (an IOCP deadlock fix). There
    asyncio.create_subprocess_exec raises a message-less NotImplementedError, and every
    scheduled job failed with an empty reason. A real process, on that loop."""
    audit_db = AsyncMock()
    seen = {}

    async def run():
        seen["loop"] = type(asyncio.get_running_loop()).__name__
        await _run_scheduled_job({"id": "sched-real", "op": "--version"}, "w", tmp_path,
                                 audit_db, job_timeout_seconds=120)

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(run())

    assert "Selector" in seen["loop"]
    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "success", call
    assert "synthadoc" in str(call.kwargs.get("output", ""))


async def test_an_error_with_no_message_is_recorded_by_its_type(tmp_path):
    audit_db = AsyncMock()
    with patch("synthadoc.core.scheduler._start_process", MagicMock(side_effect=NotImplementedError())):
        await _run_scheduled_job({"id": "sched-e", "op": "lint run"}, "w", tmp_path, audit_db,
                                 job_timeout_seconds=30)
    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "failed"
    assert call.args[3] == "NotImplementedError"


def test_the_timeout_holds_when_a_grandchild_keeps_the_pipes_open(monkeypatch):
    """Killing the job's process does not close pipes a process it started still holds. The
    drain after the kill must give up, not wait for that process to exit."""
    import subprocess
    import sys
    import time

    from synthadoc.core import scheduler

    monkeypatch.setattr(scheduler, "_DRAIN_SECONDS", 1, raising=False)
    child = ("import subprocess, sys, time;"
             "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'],"
             "                 stdout=sys.stdout, stderr=sys.stderr);"
             "time.sleep(15)")
    proc = scheduler._start_process([sys.executable, "-c", child], None, None)
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        scheduler._wait_for_process(proc, 2)
    assert time.monotonic() - start < 8
