# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Step 7: the schedule entry's creator/scopes/tag, signing, confirm and entry_state."""
from __future__ import annotations

import json

import pytest

from synthadoc.core.scheduler import (
    Scheduler, ScheduleConfirmError, ScheduleConfirmPartialError, entry_is_valid,
    entry_state, sign_entry,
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


def test_signing_key_is_cached_not_reopened_per_call(tmp_path, monkeypatch):
    """The design doc said the fire loop loads the signing key once; Peter's review found
    entry_is_valid re-opening the store and re-reading the key on every call instead.
    open_store must be called at most once for repeated sign/verify calls against the
    same wiki_root."""
    from synthadoc.core import scheduler as scheduler_mod
    from synthadoc.security import secret_store
    scheduler_mod._signing_key_cache.pop(str(tmp_path), None)
    calls = []
    real_open_store = secret_store.open_store

    def _counting_open_store(**kw):
        calls.append(kw)
        return real_open_store(**kw)

    monkeypatch.setattr(secret_store, "open_store", _counting_open_store)
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    entry_id = sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]
    for _ in range(5):
        assert entry_is_valid(entry, tmp_path)
    assert len(calls) == 1, f"open_store called {len(calls)} times, expected 1"


def test_add_with_explicit_scopes(tmp_path):
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.add(op="ingest raw_sources/a.pdf", cron="0 2 * * *",
              creator="user:alice", scopes=frozenset({"read", "write"}))
    entry = _raw(tmp_path)[0]
    assert entry["creator"] == "user:alice"
    assert entry["scopes"] == "read,write"


def test_every_write_that_creates_or_replaces_an_entry_signs_when_enforced(tmp_path):
    """Guard test (missing per Peter's review): add, apply, and confirm are the only
    paths that create or replace an entry's content, and every one of them must leave
    the entry validly tagged once enforcement is on. remove() is exempt — it deletes an
    entry, it does not write new content that needs a tag."""
    from synthadoc.core.scheduler import ScheduleEntry
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)

    add_id = sched.add(op="lint run", cron="0 2 * * *")
    apply_ids = sched.apply([ScheduleEntry(op="scaffold", cron="0 3 * * 0", wiki="w")])
    hand_written_id = "sched-handwritten"
    entries = sched._load_raw()
    entries.append({"id": hand_written_id, "op": "lint run", "cron": "0 4 * * *", "wiki": "w"})
    sched._save_raw(entries)
    sched.confirm(hand_written_id)

    for entry_id in [add_id, *apply_ids, hand_written_id]:
        entry = next(e for e in _raw(tmp_path) if e["id"] == entry_id)
        assert entry["tag"] != "", f"{entry_id} was not signed"
        assert entry_is_valid(entry, tmp_path), f"{entry_id}'s tag does not verify"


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


def test_apply_does_not_grant_full_scopes_to_a_non_local_creator(tmp_path):
    """Peter's review: apply() passes scopes=None whenever a job's own .scopes is "",
    and add() must not then default that to the full list for a non-local creator — only
    local/local_admin get that default. A ScheduleEntry with creator="user:abc" and no
    scopes must come out with scopes="" (and therefore suspended at fire time), never
    admin,operate,read,write."""
    from synthadoc.core.scheduler import ScheduleEntry
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.apply([ScheduleEntry(op="lint run", cron="0 2 * * *", wiki="w", creator="user:abc")])
    entry = _raw(tmp_path)[0]
    assert entry["creator"] == "user:abc"
    assert entry["scopes"] == ""


def test_add_does_not_grant_full_scopes_to_a_non_local_creator(tmp_path):
    """Same bug, reached directly through add() rather than apply()."""
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.add(op="lint run", cron="0 2 * * *", creator="api_key:abc123")
    entry = _raw(tmp_path)[0]
    assert entry["scopes"] == ""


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


def test_confirm_refuses_entry_whose_scopes_do_not_cover_its_op(tmp_path, monkeypatch):
    """Peter's review: a write-only creator's lint run entry (lint needs operate) must
    not confirm cleanly only to show suspended forever the moment it's checked again —
    confirm must refuse it with a clear reason instead of signing a dead entry."""
    from synthadoc.core import scheduler as scheduler_mod
    monkeypatch.setattr(scheduler_mod, "_creator_still_valid", lambda *a, **kw: True)
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    sched.add(op="lint run", cron="0 2 * * *", creator="user:alice",
              scopes=frozenset({"write"}))
    entry_id = _raw(tmp_path)[0]["id"]
    with pytest.raises(ScheduleConfirmError, match="scopes"):
        sched.confirm(entry_id)
    entry = _raw(tmp_path)[0]
    assert entry["tag"] == ""  # untouched — confirm must not sign a dead entry


def test_confirm_all_continues_past_one_bad_entry(tmp_path):
    """One bad entry must not abort the whole batch — the good ones are confirmed and
    persisted, and the bad one is reported (Peter's review)."""
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path))
    good_id = sched.add(op="lint run", cron="0 2 * * *")
    entries = sched._load_raw()
    entries.append({"id": "sched-bad", "op": "backup the database", "cron": "0 2 * * *",
                    "wiki": "w", "creator": "local:local", "scopes": "", "tag": ""})
    sched._save_raw(entries)

    with pytest.raises(ScheduleConfirmPartialError) as excinfo:
        sched.confirm()
    assert excinfo.value.confirmed == [good_id]
    assert excinfo.value.failures == [("sched-bad", "op is not on the allowlist")]

    good_entry = next(e for e in _raw(tmp_path) if e["id"] == good_id)
    assert good_entry["tag"] != ""
    assert entry_is_valid(good_entry, tmp_path)
    bad_entry = next(e for e in _raw(tmp_path) if e["id"] == "sched-bad")
    assert bad_entry["tag"] == ""  # untouched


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


def test_check_entry_distinguishes_suspended_reasons(tmp_path):
    """Peter's review: a disabled/demoted creator and a creator whose scopes don't cover
    the op both show "suspended" in entry_state's vocabulary, but check_entry's detail
    must say which — the skip-and-log line is no longer one generic message for both."""
    from synthadoc.core.scheduler import check_entry
    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op="lint run", cron="0 2 * * *", creator="user:nosuchuser",
              scopes=frozenset({"admin", "operate", "read", "write"}))
    bad_creator_entry = _raw(tmp_path)[0]
    state, detail = check_entry(bad_creator_entry, tmp_path)
    assert state == "suspended"
    assert "creator" in detail

    sched2 = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched2.add(op="lint run", cron="0 2 * * *", creator="local:local",
              scopes=frozenset({"write"}))
    bad_scope_entry = _raw(tmp_path)[1]
    state, detail = check_entry(bad_scope_entry, tmp_path)
    assert state == "suspended"
    assert "scope" in detail


def test_a_scheduled_force_ingest_needs_operate_at_fire_time(tmp_path):
    """Forcing an ingest publishes at once, so it needs operate everywhere else. A schedule
    whose creator no longer holds operate must not keep forcing (write alone is not enough)."""
    from synthadoc.core.scheduler import check_entry
    url = "https://example.com/a"
    for op, scopes, expected in [
        (f"ingest {url} --force", {"write"}, "suspended"),
        (f"ingest {url} --force", {"read", "write", "admin"}, "suspended"),
        (f"ingest {url} --force", {"read", "write", "operate", "admin"}, "ok"),
        (f"ingest {url}", {"write"}, "ok"),
    ]:
        root = tmp_path / f"{len(op)}-{len(scopes)}"
        root.mkdir()
        Scheduler(wiki="w", wiki_root=str(root), enforce=True).add(
            op=op, cron="0 2 * * *", creator="local:local", scopes=frozenset(scopes))
        state, detail = check_entry(_raw(root)[0], root)
        assert state == expected, (op, scopes, state, detail)
        if expected == "suspended":
            assert "operate" in detail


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
    from unittest.mock import AsyncMock, MagicMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job

    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    entry_id = sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]

    audit_db = AsyncMock()
    orch = _mock_orch()
    with patch("synthadoc.core.scheduler._start_process", MagicMock()) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=True, orch=orch)
    mock_exec.assert_not_called()
    orch._queue.enqueue.assert_awaited_once()


async def test_enforcement_on_without_orch_skips_rather_than_subprocessing(tmp_path):
    """orch=None with enforcement on and a passing entry is a wiring bug, not a reason to
    fall back to the subprocess path (which would 401 anyway)."""
    from unittest.mock import AsyncMock, MagicMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job

    sched = Scheduler(wiki="w", wiki_root=str(tmp_path), enforce=True)
    sched.add(op="lint run", cron="0 2 * * *")
    entry = _raw(tmp_path)[0]

    audit_db = AsyncMock()
    with patch("synthadoc.core.scheduler._start_process", MagicMock()) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=True, orch=None)
    mock_exec.assert_not_called()
    audit_db.record_scheduled_run_start.assert_not_awaited()


# ------------------------------------------------------------------
# _run_scheduled_job: enforcement skip-and-log paths (never a subprocess attempt)
# ------------------------------------------------------------------

async def test_non_allowlisted_op_skipped_not_subprocessed_under_enforcement(tmp_path):
    from unittest.mock import AsyncMock, MagicMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job
    audit_db = AsyncMock()
    entry = {"id": "sched-x", "op": "backup the database", "cron": "0 2 * * *", "wiki": "w"}
    with patch("synthadoc.core.scheduler._start_process", MagicMock()) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=True)
    mock_exec.assert_not_called()
    audit_db.record_scheduled_run_start.assert_not_awaited()


async def test_untagged_entry_skipped_under_enforcement(tmp_path):
    from unittest.mock import AsyncMock, MagicMock, patch
    from synthadoc.core.scheduler import _run_scheduled_job
    audit_db = AsyncMock()
    entry = {"id": "sched-x", "op": "lint run", "cron": "0 2 * * *", "wiki": "w",
             "creator": "local:local", "scopes": "admin,operate,read,write", "tag": ""}
    with patch("synthadoc.core.scheduler._start_process", MagicMock()) as mock_exec:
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
    mock_proc.communicate = MagicMock(return_value=(b"", b""))
    entry = {"id": "sched-x", "op": "backup the database", "cron": "0 2 * * *", "wiki": "w"}
    with patch("synthadoc.core.scheduler._start_process", MagicMock(return_value=mock_proc)) as mock_exec:
        await _run_scheduled_job(entry, "w", tmp_path, audit_db, job_timeout_seconds=30,
                                 enforce=False)
    mock_exec.assert_called_once()
