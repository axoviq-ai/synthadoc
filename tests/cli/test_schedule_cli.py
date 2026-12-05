# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner
from synthadoc.cli.main import app

runner = CliRunner()


def _make_wiki(tmp_path: Path, *, enforce: bool = False) -> Path:
    (tmp_path / ".synthadoc").mkdir(exist_ok=True)
    auth = "[auth]\nenforce = true\n" if enforce else ""
    (tmp_path / ".synthadoc" / "config.toml").write_text(
        f'[wiki]\ndomain = "Test"\n[server]\nport = 7070\n[schedule]\njobs = []\n{auth}',
        encoding="utf-8",
    )
    return tmp_path


def test_schedule_add_uninstalled_wiki_exits(tmp_path):
    """schedule add without config.toml exits non-zero."""
    result = runner.invoke(app, [
        "schedule", "add", "--op", "lint", "--cron", "0 * * * *",
        "--wiki", str(tmp_path),
    ])
    assert result.exit_code != 0


def test_schedule_add_calls_scheduler(tmp_path):
    wiki = _make_wiki(tmp_path)
    mock_sched = MagicMock()
    mock_sched.add.return_value = "sched-001"
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, [
            "schedule", "add", "--op", "lint", "--cron", "0 * * * *",
            "--wiki", str(wiki),
        ])
    assert result.exit_code == 0, result.output
    assert "sched-001" in result.output
    mock_sched.add.assert_called_once()


def test_schedule_list_shows_entries(tmp_path):
    wiki = _make_wiki(tmp_path)
    entry = MagicMock()
    entry.id = "sched-001"
    entry.cron = "0 * * * *"
    entry.op = "lint"
    entry.next_run = "2026-05-31 02:00"
    entry.last_run = "2026-05-30 02:00"
    entry.last_result = "success"
    entry.state = "n/a"
    mock_sched = MagicMock()
    mock_sched.list.return_value = [entry]
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "list", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output
    assert "sched-001" in result.output
    assert "lint" in result.output


def test_schedule_list_empty(tmp_path):
    wiki = _make_wiki(tmp_path)
    mock_sched = MagicMock()
    mock_sched.list.return_value = []
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "list", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output


def test_schedule_remove_calls_scheduler(tmp_path):
    wiki = _make_wiki(tmp_path)
    mock_sched = MagicMock()
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, [
            "schedule", "remove", "sched-001", "--wiki", str(wiki),
        ])
    assert result.exit_code == 0, result.output
    assert "sched-001" in result.output
    mock_sched.remove.assert_called_once_with("sched-001")


def test_schedule_run_uses_wiki_root_as_cwd(tmp_path):
    """schedule run must set cwd=wiki_root so relative paths like raw_sources/ resolve correctly."""
    wiki = _make_wiki(tmp_path)
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cwd"] = kwargs.get("cwd")
        return MagicMock(returncode=0)

    with patch("synthadoc.storage.log.AuditDB") as MockDB:
        instance = MagicMock()
        instance.init = AsyncMock()
        instance.record_scheduled_run_start = AsyncMock()
        instance.record_scheduled_run_finish = AsyncMock()
        MockDB.return_value = instance
        with patch("subprocess.run", side_effect=fake_run):
            result = runner.invoke(app, [
                "schedule", "run", "--op", "lint run", "--wiki", str(wiki),
            ])
    assert result.exit_code == 0, result.output
    assert captured["cwd"] == str(wiki)


def test_schedule_history_empty(tmp_path):
    """schedule history with no runs must echo a 'no history' message."""
    wiki = _make_wiki(tmp_path)
    with patch("synthadoc.storage.log.AuditDB") as MockDB:
        instance = MagicMock()
        instance.init = AsyncMock()
        instance.list_scheduled_runs = AsyncMock(return_value=[])
        MockDB.return_value = instance
        result = runner.invoke(app, ["schedule", "history", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output
    assert "No scheduled run history" in result.output


def test_schedule_history_shows_entries(tmp_path):
    """schedule history must render run rows when runs exist."""
    wiki = _make_wiki(tmp_path)
    run = {
        "run_id": "run-001",
        "op": "lint",
        "started_at": "2026-06-01T02:00:00",
        "duration_s": 4.2,
        "status": "success",
        "error": None,
    }
    with patch("synthadoc.storage.log.AuditDB") as MockDB:
        instance = MagicMock()
        instance.init = AsyncMock()
        instance.list_scheduled_runs = AsyncMock(return_value=[run])
        MockDB.return_value = instance
        result = runner.invoke(app, ["schedule", "history", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output
    assert "run-001" in result.output
    assert "lint" in result.output


def test_schedule_add_refuses_non_allowlisted_op_with_enforcement_on(tmp_path):
    wiki = _make_wiki(tmp_path, enforce=True)
    result = runner.invoke(app, [
        "schedule", "add", "--op", "backup the database", "--cron", "0 * * * *",
        "--wiki", str(wiki),
    ])
    assert result.exit_code != 0
    assert "ERR-SCHED-001" in result.output


def test_schedule_add_allows_non_allowlisted_op_with_enforcement_off(tmp_path):
    """Enforcement off: neither check runs (design doc, 4.3) — an existing user who has
    never turned auth on must keep scheduling anything, exactly as on main today."""
    wiki = _make_wiki(tmp_path, enforce=False)
    mock_sched = MagicMock()
    mock_sched.add.return_value = "sched-001"
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, [
            "schedule", "add", "--op", "backup the database", "--cron", "0 * * * *",
            "--wiki", str(wiki),
        ])
    assert result.exit_code == 0, result.output
    mock_sched.add.assert_called_once()


def test_schedule_add_never_opens_secret_store_with_enforcement_off(tmp_path, monkeypatch):
    from synthadoc.security import secret_store
    monkeypatch.setattr(
        secret_store, "open_store",
        lambda **kw: (_ for _ in ()).throw(AssertionError("store opened")))
    wiki = _make_wiki(tmp_path, enforce=False)
    result = runner.invoke(app, [
        "schedule", "add", "--op", "lint run", "--cron", "0 * * * *", "--wiki", str(wiki),
    ])
    assert result.exit_code == 0, result.output


def test_schedule_add_normalises_bare_lint(tmp_path):
    wiki = _make_wiki(tmp_path)
    mock_sched = MagicMock()
    mock_sched.add.return_value = "sched-001"
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, [
            "schedule", "add", "--op", "lint", "--cron", "0 * * * *", "--wiki", str(wiki),
        ])
    assert result.exit_code == 0, result.output
    assert mock_sched.add.call_args.kwargs["op"] == "lint run"


def test_schedule_confirm_calls_scheduler(tmp_path):
    wiki = _make_wiki(tmp_path)
    mock_sched = MagicMock()
    mock_sched.confirm.return_value = ["sched-001"]
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "confirm", "sched-001", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output
    assert "sched-001" in result.output
    mock_sched.confirm.assert_called_once_with("sched-001")


def test_schedule_confirm_all_when_no_id_given(tmp_path):
    wiki = _make_wiki(tmp_path)
    mock_sched = MagicMock()
    mock_sched.confirm.return_value = ["sched-001", "sched-002"]
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "confirm", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output
    mock_sched.confirm.assert_called_once_with(None)


def test_schedule_confirm_reports_failure(tmp_path):
    from synthadoc.core.scheduler import ScheduleConfirmError
    wiki = _make_wiki(tmp_path)
    mock_sched = MagicMock()
    mock_sched.confirm.side_effect = ScheduleConfirmError("sched-bad", "op is not on the allowlist")
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "confirm", "sched-bad", "--wiki", str(wiki)])
    assert result.exit_code != 0
    assert "ERR-SCHED-002" in result.output


def test_schedule_apply_refuses_non_allowlisted_job_with_enforcement_on(tmp_path):
    wiki = _make_wiki(tmp_path)
    (wiki / ".synthadoc" / "config.toml").write_text(
        '[wiki]\ndomain = "Test"\n[server]\nport = 7070\n[auth]\nenforce = true\n'
        '[[schedule.jobs]]\nop = "backup the database"\ncron = "0 0 * * *"\n',
        encoding="utf-8",
    )
    result = runner.invoke(app, ["schedule", "apply", "--wiki", str(wiki)])
    assert result.exit_code != 0
    assert "ERR-SCHED-001" in result.output


def test_schedule_apply_allows_non_allowlisted_job_with_enforcement_off(tmp_path):
    """Enforcement off: apply must not abort an existing user's whole batch over an op
    that has always been accepted with auth off (design doc, 4.3)."""
    wiki = _make_wiki(tmp_path, enforce=False)
    (wiki / ".synthadoc" / "config.toml").write_text(
        '[wiki]\ndomain = "Test"\n[server]\nport = 7070\n'
        '[[schedule.jobs]]\nop = "backup the database"\ncron = "0 0 * * *"\n',
        encoding="utf-8",
    )
    mock_sched = MagicMock()
    mock_sched.apply.return_value = ["sched-002"]
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "apply", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output
    mock_sched.apply.assert_called_once()


def test_schedule_apply_never_opens_secret_store_with_enforcement_off(tmp_path, monkeypatch):
    from synthadoc.security import secret_store
    monkeypatch.setattr(
        secret_store, "open_store",
        lambda **kw: (_ for _ in ()).throw(AssertionError("store opened")))
    wiki = _make_wiki(tmp_path, enforce=False)
    (wiki / ".synthadoc" / "config.toml").write_text(
        '[wiki]\ndomain = "Test"\n[server]\nport = 7070\n'
        '[[schedule.jobs]]\nop = "lint run"\ncron = "0 0 * * *"\n',
        encoding="utf-8",
    )
    result = runner.invoke(app, ["schedule", "apply", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output


def test_schedule_apply_registers_jobs(tmp_path):
    wiki = _make_wiki(tmp_path)
    (wiki / ".synthadoc" / "config.toml").write_text(
        '[wiki]\ndomain = "Test"\n[server]\nport = 7070\n'
        '[[schedule.jobs]]\nop = "lint"\ncron = "0 0 * * *"\n',
        encoding="utf-8",
    )
    mock_sched = MagicMock()
    mock_sched.apply.return_value = ["sched-002"]
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "apply", "--wiki", str(wiki)])
    assert result.exit_code == 0, result.output
    assert "sched-002" in result.output


# ── Peter's review: a clear message, not a raw traceback, when the signing key can't
# be read or created (reproduced directly with a relative SYNTHADOC_HOME) ───────────

@pytest.mark.parametrize("cmd,sched_method", [
    (["schedule", "add", "--op", "lint run", "--cron", "0 * * * *"], "add"),
    (["schedule", "confirm"], "confirm"),
])
def test_schedule_add_and_confirm_report_secret_store_errors_cleanly(tmp_path, cmd, sched_method):
    from synthadoc.security.secret_store import SecretStoreError
    wiki = _make_wiki(tmp_path, enforce=True)
    mock_sched = MagicMock()
    getattr(mock_sched, sched_method).side_effect = SecretStoreError(
        "detail with a local path", "Set SYNTHADOC_HOME to an absolute path outside the wiki.")
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, cmd + ["--wiki", str(wiki)])
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "ERR-SCHED-003" in result.output
    assert "Set SYNTHADOC_HOME" in result.output


def test_schedule_apply_reports_secret_store_errors_cleanly(tmp_path):
    from synthadoc.security.secret_store import SecretStoreError
    wiki = _make_wiki(tmp_path)
    (wiki / ".synthadoc" / "config.toml").write_text(
        '[wiki]\ndomain = "Test"\n[server]\nport = 7070\n[auth]\nenforce = true\n'
        '[[schedule.jobs]]\nop = "lint run"\ncron = "0 0 * * *"\n',
        encoding="utf-8",
    )
    mock_sched = MagicMock()
    mock_sched.apply.side_effect = SecretStoreError(
        "detail with a local path", "Set SYNTHADOC_HOME to an absolute path outside the wiki.")
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, ["schedule", "apply", "--wiki", str(wiki)])
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "ERR-SCHED-003" in result.output


def test_schedule_add_reports_integrity_errors_cleanly(tmp_path):
    from synthadoc.security.integrity import IntegrityError
    wiki = _make_wiki(tmp_path, enforce=True)
    mock_sched = MagicMock()
    mock_sched.add.side_effect = IntegrityError(
        "the signing key is shorter than 16 bytes",
        "Delete the key so a new one is created, then re-sign the entries.")
    with patch("synthadoc.core.scheduler.Scheduler", return_value=mock_sched):
        result = runner.invoke(app, [
            "schedule", "add", "--op", "lint run", "--cron", "0 * * * *", "--wiki", str(wiki),
        ])
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "ERR-SCHED-003" in result.output
