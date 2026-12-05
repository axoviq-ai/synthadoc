# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Step 7: the schedule entry's creator/scopes/tag, signing, confirm and entry_state."""
from __future__ import annotations

import json

import pytest

from synthadoc.core.scheduler import (
    Scheduler, ScheduleConfirmError, entry_is_valid, entry_state, sign_entry,
)


def _raw(root):
    return json.loads((root / ".synthadoc" / "schedules.json").read_text())


# ------------------------------------------------------------------
# add/apply: scopes are always the explicit list, never "" (required fix 1)
# ------------------------------------------------------------------

def test_add_writes_full_scopes_with_enforcement_off(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=False)
    sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]
    assert entry["creator"] == "local:local"
    assert entry["scopes"] == "admin,operate,read,write"
    assert entry["tag"] == ""


def test_add_never_opens_secret_store_with_enforcement_off(tmp_path, monkeypatch):
    from synthadoc.security import secret_store
    called = []
    monkeypatch.setattr(secret_store, "open_store", lambda **kw: called.append(kw) or (_ for _ in ()).throw(AssertionError))
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=False)
    sched.add(op="lint run", cron="0 2 * * *")
    assert called == []


def test_add_with_explicit_scopes(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.add(op="ingest raw_sources/a.pdf", cron="0 2 * * *",
              creator="user:alice", scopes=frozenset({"read", "write"}))
    entry = _raw(tmp_path)[0]
    assert entry["creator"] == "user:alice"
    assert entry["scopes"] == "read,write"


def test_add_signs_when_enforcement_on(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]
    assert entry["tag"] != ""
    assert entry_is_valid(entry, tmp_path)


def test_apply_from_config_gets_full_scopes(tmp_path):
    from synthadoc.core.scheduler import ScheduleEntry
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.apply([ScheduleEntry(op="scaffold", cron="0 3 * * 0", wiki="w")])
    entry = _raw(tmp_path)[0]
    assert entry["creator"] == "local:local"
    assert entry["scopes"] == "admin,operate,read,write"


# ------------------------------------------------------------------
# Tag round-trip over all six signed fields
# ------------------------------------------------------------------

@pytest.mark.parametrize("field,new_value", [
    ("op", "ingest raw_sources/other.pdf"), ("cron", "0 9 * * *"), ("wiki", "other-wiki"),
    ("creator", "user:mallory"), ("scopes", "read"),
])
def test_tampering_any_signed_field_invalidates_tag(tmp_path, field, new_value):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]
    assert entry_is_valid(entry, tmp_path)
    entry[field] = new_value
    assert not entry_is_valid(entry, tmp_path)


def test_untagged_entry_is_invalid(tmp_path):
    entry = {"id": "sched-x", "op": "lint run", "cron": "0 2 * * *", "wiki": "w",
             "creator": "local:local", "scopes": "admin,operate,read,write", "tag": ""}
    assert not entry_is_valid(entry, tmp_path)


# ------------------------------------------------------------------
# scopes="" never means "every scope" (required fix 1 / rev. 3 point 3)
# ------------------------------------------------------------------

def test_user_creator_with_empty_scopes_is_suspended(tmp_path):
    entry = {"id": "sched-x", "op": "ingest raw_sources/a.pdf", "cron": "0 2 * * *",
             "wiki": "w", "creator": "user:alice", "scopes": "", "tag": ""}
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op=entry["op"], cron=entry["cron"], creator=entry["creator"], scopes=frozenset())
    saved = _raw(tmp_path)[0]
    assert saved["scopes"] == ""
    assert entry_state(saved, tmp_path, enforce=True) == "suspended"


# ------------------------------------------------------------------
# confirm
# ------------------------------------------------------------------

def test_confirm_signs_a_hand_edited_entry(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=False)
    entry_id = sched.add(op="lint run", cron="0 2 * * *")
    confirmed = sched.confirm(entry_id)
    assert confirmed == [entry_id]
    entry = _raw(tmp_path)[0]
    assert entry["tag"] != ""
    assert entry_is_valid(entry, tmp_path)


def test_confirm_all_entries_when_no_id_given(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.add(op="lint run", cron="0 2 * * *")
    sched.add(op="scaffold", cron="0 3 * * 0")
    confirmed = sched.confirm()
    assert len(confirmed) == 2
    for entry in _raw(tmp_path):
        assert entry_is_valid(entry, tmp_path)


def test_confirm_refuses_non_allowlisted_op(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    entries = sched._load_raw()
    entries.append({"id": "sched-bad", "op": "backup the database", "cron": "0 2 * * *",
                    "wiki": "w", "creator": "local:local", "scopes": "", "tag": ""})
    sched._save_raw(entries)
    with pytest.raises(ScheduleConfirmError):
        sched.confirm("sched-bad")


def test_confirm_refuses_unknown_entry_id(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.add(op="lint run", cron="0 2 * * *")
    with pytest.raises(ScheduleConfirmError):
        sched.confirm("sched-does-not-exist")


def test_confirm_refuses_entry_with_unverifiable_creator(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    entries = sched._load_raw()
    entries.append({"id": "sched-ghost", "op": "lint run", "cron": "0 2 * * *",
                    "wiki": "w", "creator": "user:nosuchuser", "scopes": "read", "tag": ""})
    sched._save_raw(entries)
    with pytest.raises(ScheduleConfirmError):
        sched.confirm("sched-ghost")


def test_confirm_sets_full_scopes_for_legacy_entry_with_no_creator_key(tmp_path):
    """A genuinely legacy entry (predates this step): no creator/scopes/tag key at all.
    confirm must treat it as local:local and write the full scope list, not leave scopes
    missing/empty (required fix 1's exact scenario)."""
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    entries = [{"id": "sched-legacy", "op": "lint run", "cron": "0 2 * * *", "wiki": "w"}]
    sched._save_raw(entries)
    sched.confirm("sched-legacy")
    entry = _raw(tmp_path)[0]
    assert entry["creator"] == "local:local"
    assert entry["scopes"] == "admin,operate,read,write"
    assert entry_is_valid(entry, tmp_path)


def test_confirm_leaves_scopes_as_found_for_a_user_creator(tmp_path, monkeypatch):
    from synthadoc.core import scheduler as scheduler_mod
    monkeypatch.setattr(scheduler_mod, "_creator_still_valid", lambda *a, **kw: True)
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.add(op="ingest raw_sources/a.pdf", cron="0 2 * * *",
              creator="user:alice", scopes=frozenset({"read", "write"}))
    entries = _raw(tmp_path)
    sched.confirm(entries[0]["id"])
    entry = _raw(tmp_path)[0]
    assert entry["scopes"] == "read,write"
    assert entry["creator"] == "user:alice"


# ------------------------------------------------------------------
# entry_state
# ------------------------------------------------------------------

def test_entry_state_n_a_without_enforcement_never_touches_store(tmp_path, monkeypatch):
    from synthadoc.security import secret_store
    monkeypatch.setattr(secret_store, "open_store",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("store opened")))
    entry = {"id": "sched-x", "op": "lint run", "cron": "0 2 * * *", "wiki": "w",
             "creator": "local:local", "scopes": "", "tag": ""}
    assert entry_state(entry, tmp_path, enforce=False) == "n/a"


def test_entry_state_not_allowed(tmp_path):
    entry = {"id": "sched-x", "op": "backup the database", "cron": "0 2 * * *", "wiki": "w",
             "creator": "local:local", "scopes": "", "tag": ""}
    assert entry_state(entry, tmp_path, enforce=True) == "not-allowed"


def test_entry_state_unsigned(tmp_path):
    entry = {"id": "sched-x", "op": "lint run", "cron": "0 2 * * *", "wiki": "w",
             "creator": "local:local", "scopes": "admin,operate,read,write", "tag": ""}
    assert entry_state(entry, tmp_path, enforce=True) == "unsigned"


def test_entry_state_ok(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]
    assert entry_state(entry, tmp_path, enforce=True) == "ok"


def test_schedule_list_includes_state_creator_scopes_and_tag(tmp_path):
    """Scheduler.list() must pass creator/scopes/tag through, not drop them."""
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op="lint run", cron="0 2 * * *", creator="user:alice",
              scopes=frozenset({"read", "operate"}))
    [e] = sched.list()
    assert e.creator == "user:alice"
    assert e.scopes == "operate,read"
    assert e.tag != ""
    assert e.state in ("suspended", "ok")  # depends on whether user:alice resolves


# ------------------------------------------------------------------
# The upgrade path itself (rev. 4, required fix 1)
# ------------------------------------------------------------------

def _mock_orch():
    from unittest.mock import AsyncMock, MagicMock
    orch = MagicMock()
    orch._queue = MagicMock()
    orch._queue.enqueue = AsyncMock(return_value="job-001")
    orch._cfg = MagicMock()
    orch._cfg.wiki.domain = "Test Domain"
    return orch


async def test_upgrade_path_entry_made_off_confirmed_then_fired_with_enforcement_on(tmp_path):
    """An entry created while enforcement was off, then confirmed, then fired after
    enforcement is turned on, must actually run — not be suspended for scopes=''."""
    from unittest.mock import AsyncMock
    from synthadoc.core.scheduler import _run_scheduled_job

    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=False)
    entry_id = sched.add(op="lint run", cron="0 2 * * *")
    sched.confirm(entry_id)
    entry = _raw(tmp_path)[0]
    assert entry["scopes"] == "admin,operate,read,write"  # not "" (the bug this fix closes)

    audit_db = AsyncMock()
    orch = _mock_orch()
    await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                             enforce=True, orch=orch)
    audit_db.record_scheduled_run_start.assert_awaited_once()
    orch._queue.enqueue.assert_awaited_once()
    assert orch._queue.enqueue.call_args.args[0] == "lint"
    assert orch._queue.enqueue.call_args.kwargs["submitter"] == f"schedule:{entry_id}"
    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "success"


async def test_legacy_entry_no_creator_key_confirmed_then_fired_with_enforcement_on(tmp_path):
    """A genuinely legacy entry (no creator/scopes/tag key at all) must also survive
    confirm + firing under enforcement, same as the newer-default case above."""
    from unittest.mock import AsyncMock
    from synthadoc.core.scheduler import _run_scheduled_job

    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched._save_raw([{"id": "sched-legacy", "op": "scaffold", "cron": "0 3 * * 0", "wiki": "w"}])
    sched.confirm("sched-legacy")
    entry = _raw(tmp_path)[0]

    audit_db = AsyncMock()
    orch = _mock_orch()
    await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                             enforce=True, orch=orch)
    orch._queue.enqueue.assert_awaited_once_with(
        "scaffold", {"domain": "Test Domain"}, submitter="schedule:sched-legacy")
    call = audit_db.record_scheduled_run_finish.call_args
    assert call.args[1] == "success"


async def test_passing_entry_with_enforcement_on_dispatches_in_process_not_subprocess(tmp_path):
    """Once enforcement is on, a passing entry is never a subprocess attempt — even one
    that would have succeeded there too (step 7 design doc rev. 3/4: 'nothing runs as a
    subprocess once enforcement is on')."""
    from unittest.mock import AsyncMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job

    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    entry_id = sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]

    audit_db = AsyncMock()
    orch = _mock_orch()
    with patch("asyncio.create_subprocess_exec", AsyncMock()) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=True, orch=orch)
    mock_exec.assert_not_called()
    orch._queue.enqueue.assert_awaited_once()


async def test_enforcement_on_without_orch_skips_rather_than_subprocessing(tmp_path):
    """orch=None with enforcement on and a passing entry is a wiring bug, not a reason to
    fall back to the subprocess path (which would 401 anyway)."""
    from unittest.mock import AsyncMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job

    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]

    audit_db = AsyncMock()
    with patch("asyncio.create_subprocess_exec", AsyncMock()) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=True, orch=None)
    mock_exec.assert_not_called()
    audit_db.record_scheduled_run_start.assert_not_awaited()


# ------------------------------------------------------------------
# _run_scheduled_job: enforcement skip-and-log paths (never a subprocess attempt)
# ------------------------------------------------------------------

async def test_non_allowlisted_op_skipped_not_subprocessed_under_enforcement(tmp_path):
    from unittest.mock import AsyncMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job
    audit_db = AsyncMock()
    entry = {"id": "sched-x", "op": "backup the database", "cron": "0 2 * * *", "wiki": "w"}
    with patch("asyncio.create_subprocess_exec", AsyncMock()) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=True)
    mock_exec.assert_not_called()
    audit_db.record_scheduled_run_start.assert_not_awaited()


async def test_untagged_entry_skipped_under_enforcement(tmp_path):
    from unittest.mock import AsyncMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job
    audit_db = AsyncMock()
    entry = {"id": "sched-x", "op": "lint run", "cron": "0 2 * * *", "wiki": "w",
             "creator": "local:local", "scopes": "admin,operate,read,write", "tag": ""}
    with patch("asyncio.create_subprocess_exec", AsyncMock()) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=True)
    mock_exec.assert_not_called()


async def test_entry_fires_as_subprocess_without_enforcement_regardless_of_tag(tmp_path):
    """Enforcement off: every entry runs exactly as today, allowlisted or not, tagged or
    not — explicit test (design doc, 4.3)."""
    from unittest.mock import AsyncMock, patch, MagicMock
    from synthadoc.core.scheduler import _run_scheduled_job
    audit_db = AsyncMock()
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.communicate = AsyncMock(return_value=(b"", b""))
    entry = {"id": "sched-x", "op": "backup the database", "cron": "0 2 * * *", "wiki": "w"}
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=mock_proc)) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=False)
    mock_exec.assert_called_once()
