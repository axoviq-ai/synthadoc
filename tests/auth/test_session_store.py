# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Sign-in sessions in auth.db: limits, hashing, and ending them with the user."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from synthadoc.auth.password_policy import PolicyError
from synthadoc.auth.session_token import generate_session
from synthadoc.auth.store import ABSOLUTE_LIMIT, IDLE_LIMIT, SCHEMA_VERSION, AuthStore

GOOD = "correct horse battery staple"
OTHER = "tangerine velocity harbour lamp"
START = datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, monkeypatch, clock):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    (root / "wiki").mkdir(parents=True)
    return AuthStore.open(root, clock=clock)


@pytest.fixture
def alice(store):
    return store.create_user("alice", "operator", GOOD, rules="length")


def _rows(store, sql, *args):
    with closing(store._connect()) as conn:
        return conn.execute(sql, args).fetchall()


def test_limits_are_twelve_hours_idle_and_seven_days_absolute():
    assert IDLE_LIMIT == timedelta(hours=12) and ABSOLUTE_LIMIT == timedelta(days=7)
    assert SCHEMA_VERSION == 3


def test_a_version_2_database_upgrades_to_3_keeping_users(store, alice):
    with closing(store._connect()) as conn:
        conn.execute("DROP TABLE sessions")
        conn.execute("UPDATE schema_meta SET version = 2")
    for _ in range(2):                                   # a second open must not fail
        upgraded = AuthStore(store.path, clock=store._clock)
        upgraded._init_schema()
        assert _rows(upgraded, "SELECT version FROM schema_meta")[0][0] == 3
    assert upgraded.get_user("alice") == alice
    token, _ = upgraded.create_session(alice.user_id, "10.0.0.1")
    assert upgraded.verify_session(token) is not None


def test_only_a_hash_of_the_secret_is_stored(store, alice):
    token, record = store.create_session(alice.user_id, "10.0.0.1")
    secret = token.rsplit("_", 1)[1]
    stored = " ".join(str(v) for row in _rows(store, "SELECT * FROM sessions") for v in tuple(row))
    assert token not in stored and secret not in stored and record.session_id in stored


def test_verify_returns_the_record_the_user_and_the_secret(store, alice):
    token, record = store.create_session(alice.user_id, "10.0.0.1")
    found = store.verify_session(token)
    assert found is not None
    got_record, user, secret = found
    assert got_record == record and user == alice and secret == token.rsplit("_", 1)[1]
    assert record.expires_at == START + ABSOLUTE_LIMIT


def test_a_wrong_secret_an_unknown_id_and_a_malformed_token_are_all_none(store, alice):
    token, record = store.create_session(alice.user_id, None)
    wrong_secret = f"sds_{record.session_id}_{'0' * 64}"
    unknown = generate_session().token
    with patch("synthadoc.auth.store.hmac.compare_digest", wraps=__import__("hmac").compare_digest) as compare:
        assert store.verify_session(wrong_secret) is None
        assert store.verify_session(unknown) is None
        assert compare.call_count == 2                  # the unknown id costs the same comparison
    for bad in ("", "nonsense", None, 5, token + "x"):
        assert store.verify_session(bad) is None


def test_idle_expiry_after_twelve_hours_and_a_touch_extends_it(store, alice, clock):
    token, record = store.create_session(alice.user_id, None)
    clock.advance(hours=11, minutes=59)
    assert store.verify_session(token) is not None
    clock.advance(minutes=1)
    assert store.verify_session(token) is None
    token2, record2 = store.create_session(alice.user_id, None)
    clock.advance(hours=11)
    store.touch_session(record2.session_id)
    clock.advance(hours=11)
    assert store.verify_session(token2) is not None


def test_absolute_expiry_after_seven_days_even_when_kept_alive(store, alice, clock):
    token, record = store.create_session(alice.user_id, None)
    for _ in range(14):                                   # touched every 11 hours
        clock.advance(hours=11)
        store.touch_session(record.session_id)
    assert clock.now - START > timedelta(days=6)
    assert store.verify_session(token) is not None
    clock.advance(days=1)
    store.touch_session(record.session_id)
    assert store.verify_session(token) is None


def test_a_disabled_user_has_no_session(store, alice):
    token, _ = store.create_session(alice.user_id, None)
    store.disable_user("alice")
    assert store.verify_session(token) is None


def test_a_role_change_shows_on_the_next_verify_without_ending_the_session(store, alice):
    token, _ = store.create_session(alice.user_id, None)
    store.set_role("alice", "viewer")
    _, user, _ = store.verify_session(token)
    assert user.role == "viewer"


def test_set_password_ends_only_that_users_sessions(store, alice):
    bob = store.create_user("bob", "viewer", OTHER, rules="length")
    a1, _ = store.create_session(alice.user_id, None)
    a2, _ = store.create_session(alice.user_id, None)
    b1, _ = store.create_session(bob.user_id, None)
    with pytest.raises(PolicyError):                      # refused before anything changes
        store.set_password("alice", "short", rules="length")
    assert store.verify_session(a1) is not None
    store.set_password("alice", OTHER + " two", rules="length")
    assert store.verify_session(a1) is None and store.verify_session(a2) is None
    assert store.verify_session(b1) is not None


def test_disable_ends_sessions_and_enable_does_not_bring_them_back(store, alice):
    token, _ = store.create_session(alice.user_id, None)
    store.disable_user("alice")
    assert _rows(store, "SELECT COUNT(*) FROM sessions")[0][0] == 0
    store.enable_user("alice")
    assert store.verify_session(token) is None


def test_ending_one_session_all_of_a_users_sessions_and_purging_expired(store, alice, clock):
    t1, r1 = store.create_session(alice.user_id, None)
    t2, r2 = store.create_session(alice.user_id, None)
    assert store.end_session(r1.session_id) is True and store.end_session(r1.session_id) is False
    assert store.verify_session(t1) is None and store.verify_session(t2) is not None
    assert store.end_user_sessions(alice.user_id) == 1
    store.create_session(alice.user_id, None)
    clock.advance(hours=13)
    assert store.purge_expired_sessions() == 1            # idle for 13 hours
    assert _rows(store, "SELECT COUNT(*) FROM sessions")[0][0] == 0


def test_starting_a_session_removes_expired_ones(store, alice, clock):
    store.create_session(alice.user_id, None)
    clock.advance(hours=13)
    store.create_session(alice.user_id, None)
    assert _rows(store, "SELECT COUNT(*) FROM sessions")[0][0] == 1


def test_two_sessions_of_one_user_are_independent(store, alice):
    t1, r1 = store.create_session(alice.user_id, None)
    t2, r2 = store.create_session(alice.user_id, None)
    assert t1 != t2 and r1.session_id != r2.session_id
    store.end_session(r1.session_id)
    assert store.verify_session(t2) is not None
