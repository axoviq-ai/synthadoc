# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Auth events reach the wiki audit log, written synchronously and never failing the caller."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import pytest

from synthadoc.auth import audit_mirror
from synthadoc.auth.audit_mirror import SignInAuditGate, write_audit_event
from synthadoc.auth.store import AuthStore, NameInUse
from synthadoc.storage.log import AuditDB


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home


@pytest.fixture
def wiki(tmp_wiki, home):
    asyncio.run(AuditDB(tmp_wiki / ".synthadoc" / "audit.db").init())
    return tmp_wiki


def rows(wiki):
    with sqlite3.connect(wiki / ".synthadoc" / "audit.db") as db:
        return db.execute("SELECT event, actor, metadata FROM audit_events ORDER BY id").fetchall()


def test_a_row_is_written_with_no_event_loop(wiki):
    assert write_audit_event(wiki, "key_created", {"key_id": "k"}, "cli:peter") is True
    assert rows(wiki) == [("key_created", "cli:peter", '{"key_id": "k"}')]


def test_a_missing_audit_database_is_left_alone(tmp_path):
    (tmp_path / ".synthadoc").mkdir()
    assert write_audit_event(tmp_path, "x", {}, None) is False
    assert not (tmp_path / ".synthadoc" / "audit.db").exists()


def test_an_audit_database_from_before_the_actor_column_is_upgraded(tmp_path):
    tmp_wiki = tmp_path
    (tmp_wiki / ".synthadoc").mkdir()
    path = tmp_wiki / ".synthadoc" / "audit.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT,"
                   " event TEXT NOT NULL, timestamp TEXT NOT NULL, metadata TEXT)")
    assert write_audit_event(tmp_wiki, "key_revoked", {}, "cli:peter") is True
    assert rows(tmp_wiki)[0][:2] == ("key_revoked", "cli:peter")


def test_a_locked_database_is_a_logged_skip_not_an_error(wiki, caplog):
    blocker = sqlite3.connect(wiki / ".synthadoc" / "audit.db", isolation_level=None)
    blocker.execute("BEGIN EXCLUSIVE")
    try:
        started = time.monotonic()
        assert write_audit_event(wiki, "x", {}, None, busy_seconds=0.2) is False
        assert time.monotonic() - started < 2
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert any("audit" in m.lower() for m in caplog.messages)


def test_key_and_user_commands_are_mirrored_with_the_cli_actor(wiki):
    store = AuthStore.open(wiki)
    made = store.create_key("ci", ("read",), role="viewer")
    store.revoke_key("ci")
    user = store.create_user("alice", "operator", "correct horse battery staple", rules="length")
    store.set_password("alice", "tangerine velocity harbour lamp", rules="length")
    found = {event: (actor, json.loads(meta)) for event, actor, meta in rows(wiki)}
    assert found["key_created"][0].startswith("cli:")
    assert found["key_created"][1]["key_id"] == made.record.key_id
    assert found["key_created"][1]["name"] == "ci"
    assert found["key_revoked"][1]["key_id"] == made.record.key_id
    assert found["user_created"][1]["user_id"] == user.user_id
    assert found["password_changed"][1]["user_id"] == user.user_id
    assert "secret" not in json.dumps(found).lower() and made.key not in json.dumps(found)


def test_a_rolled_back_change_is_not_mirrored(wiki):
    store = AuthStore.open(wiki)
    store.create_key("ci", ("read",), role="viewer")
    with pytest.raises(NameInUse):
        store.create_key("ci", ("read",), role="viewer")
    assert [r[0] for r in rows(wiki)].count("key_created") == 1


def test_a_failing_mirror_never_fails_the_command(wiki, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk on fire")
    monkeypatch.setattr(audit_mirror, "write_audit_event", boom)
    store = AuthStore.open(wiki)
    assert store.create_key("ci", ("read",), role="viewer").key
    assert store.list_keys()


def test_internal_housekeeping_is_not_mirrored(wiki):
    store = AuthStore.open(wiki)
    with __import__("contextlib").closing(store._connect()) as conn:
        store._user_event(conn, "signin", "password_rehashed", "u", {})
    assert "password_rehashed" not in [r[0] for r in rows(wiki)]


class Clock:
    now = 10_000.0

    def __call__(self):
        return self.now


def test_the_gate_lets_one_failure_per_pair_through_each_quarter_hour():
    clock = Clock()
    gate = SignInAuditGate(clock=clock)
    assert gate.allow("1.1.1.1", "alice") == "row"
    assert gate.allow("1.1.1.1", "alice") is None
    assert gate.allow("1.1.1.1", "bob") == "row"
    clock.now += 15 * 60 + 1
    assert gate.allow("1.1.1.1", "alice") == "row"


def test_the_gate_caps_rows_per_hour_then_says_so_once_per_hour():
    clock = Clock()
    gate = SignInAuditGate(clock=clock)
    verdicts = [gate.allow(f"10.0.0.{n % 250}", f"user{n}") for n in range(200)]
    assert verdicts.count("row") == 60
    assert verdicts.count("suppressed") == 1 and verdicts[60] == "suppressed"
    assert gate.take_carried() == 0                   # the hour is not over yet
    clock.now += 3601
    assert gate.allow("9.9.9.9", "late") == "row"
    assert gate.take_carried() == 140                 # the real count of the hour just ended
    assert gate.take_carried() == 0
