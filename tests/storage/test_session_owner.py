# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A chat session records who made it, and listing can be limited to one owner."""
from __future__ import annotations

import sqlite3

import pytest

from synthadoc.storage.log import AuditDB


@pytest.fixture
async def db(tmp_path):
    audit = AuditDB(tmp_path / "audit.db")
    await audit.init()
    return audit


async def _chat(db, session_id, owner, question="q"):
    await db.create_session(session_id, "POWER_USER", owner)
    await db.append_message(session_id, "user", question)


async def test_create_records_the_owner(db):
    await db.create_session("s1", "POWER_USER", "api_key:a")
    assert await db.get_session_owner("s1") == (True, "api_key:a")


async def test_missing_and_ownerless_sessions_differ(db):
    await db.create_session("old", "POWER_USER")
    assert await db.get_session_owner("old") == (True, None)
    assert await db.get_session_owner("nope") == (False, None)


async def test_messages_without_a_session_row_exist_and_have_no_owner(db):
    await db.append_message("loose", "user", "hi")
    assert await db.get_session_owner("loose") == (True, None)


async def test_list_returns_only_the_owners_sessions(db):
    await _chat(db, "a1", "api_key:a")
    await _chat(db, "b1", "api_key:b")
    assert [s["session_id"] for s in await db.list_sessions(owner="api_key:a")] == ["a1"]
    assert await db.list_sessions(owner="api_key:nobody") == []


async def test_list_without_an_owner_returns_nothing_unless_all_is_asked(db):
    await _chat(db, "a1", "api_key:a")
    assert await db.list_sessions() == []


async def test_list_all_carries_each_owner(db):
    await _chat(db, "a1", "api_key:a")
    await _chat(db, "old", None)
    rows = {s["session_id"]: s["owner"] for s in await db.list_sessions(include_all=True)}
    assert rows == {"a1": "api_key:a", "old": None}


async def test_migration_adds_owner_and_keeps_rows(tmp_path):
    path = tmp_path / "audit.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE chat_sessions (session_id TEXT PRIMARY KEY, mode TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            last_active TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO chat_sessions (session_id, mode) VALUES ('s1','POWER_USER'),('s2','EXPLORER');
    """)
    con.commit()
    con.close()
    for _ in range(2):  # a second start must not fail
        audit = AuditDB(path)
        await audit.init()
    assert await audit.get_session_owner("s1") == (True, None)
    assert await audit.get_session_owner("s2") == (True, None)
