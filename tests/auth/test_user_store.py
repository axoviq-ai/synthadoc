# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Users in auth.db: schema upgrade, creation, changes, sign-in checks, events."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

from synthadoc.auth import keys, passwords
from synthadoc.auth.password_policy import PolicyError
from synthadoc.auth.store import _SCHEMA, SCHEMA_VERSION, AuthStore, AuthStoreError, NameInUse

GOOD = "correct horse battery staple"
OTHER = "tangerine velocity harbour lamp"


@pytest.fixture
def wiki(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    (root / "wiki").mkdir(parents=True)
    return root


@pytest.fixture
def store(wiki):
    return AuthStore.open(wiki)


def _rows(store, sql, *args):
    with closing(store._connect()) as conn:
        return conn.execute(sql, args).fetchall()


def test_a_version_1_database_upgrades_keeping_keys_and_events(store):
    created = store.create_key("ci", ("read",), role="viewer")
    with closing(store._connect()) as conn:               # turn it back into a version 1 file
        for table in ("sessions", "users", "user_events"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("UPDATE schema_meta SET version = 1")
    for _ in range(2):                                    # a second open must not fail
        upgraded = AuthStore(store.path)
        upgraded._init_schema()
        assert _rows(upgraded, "SELECT version FROM schema_meta")[0][0] == SCHEMA_VERSION == 3
    assert upgraded.verify_key(created.key).name == "ci"
    assert [e.event for e in upgraded.events()] == ["wiki_id_created", "key_created"]
    upgraded.create_user("alice", "viewer", GOOD, rules="length")


def test_a_fresh_database_has_the_user_tables(store):
    names = {r[0] for r in _rows(store, "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"api_keys", "key_events", "users", "user_events"} <= names


def test_a_newer_database_is_refused(store):
    with closing(store._connect()) as conn:
        conn.execute("UPDATE schema_meta SET version = 99")
    with pytest.raises(AuthStoreError, match="newer Synthadoc"):
        AuthStore(store.path)._init_schema()


def test_create_and_read_a_user(store):
    user = store.create_user("alice", "operator", GOOD, actor="cli:test", rules="length")
    assert len(user.user_id) == 12 and user.username == "alice" and user.role == "operator"
    assert user.created_by == "cli:test" and user.status() == "active"
    stored = _rows(store, "SELECT password_hash FROM users")[0][0]
    assert GOOD not in stored and stored.startswith(("$argon2id$", "$scrypt$"))
    assert store.get_user("alice") == user == store.get_user(user.user_id) == store.get_user("ALICE")
    assert store.list_users() == [user]


@pytest.mark.parametrize("args,error", [
    (("al ice", "viewer", GOOD), ValueError),
    (("alice", "boss", GOOD), ValueError),
    (("0123456789ab", "viewer", GOOD), ValueError),        # looks like an id
    (("alice", "viewer", "short"), PolicyError),
    (("alice", "viewer", "alice-alice-alice"), PolicyError),
])
def test_bad_input_is_refused_and_nothing_is_stored(store, args, error):
    with pytest.raises(error):
        store.create_user(*args, rules="length")
    assert store.list_users() == []


def test_the_rules_setting_is_applied(store):
    with pytest.raises(PolicyError):
        store.create_user("alice", "viewer", GOOD, rules="complexity")
    store.create_user("alice", "viewer", "Correct horse 7 battery!", rules="complexity")


def test_usernames_are_unique_ignoring_case_even_when_disabled(store):
    store.create_user("Alice", "viewer", GOOD, rules="length")
    with pytest.raises(NameInUse):
        store.create_user("alice", "viewer", OTHER, rules="length")
    store.disable_user("Alice")
    with pytest.raises(NameInUse):
        store.create_user("ALICE", "viewer", OTHER, rules="length")


def test_set_password_replaces_the_hash(store):
    store.create_user("alice", "viewer", GOOD, rules="length")
    old = _rows(store, "SELECT password_hash FROM users")[0][0]
    assert store.set_password("alice", OTHER, actor="cli:test", rules="length").username == "alice"
    assert _rows(store, "SELECT password_hash FROM users")[0][0] != old
    assert store.verify_user("alice", GOOD) is None and store.verify_user("alice", OTHER)
    with pytest.raises(PolicyError):
        store.set_password("alice", "short", rules="length")
    assert store.set_password("nobody", OTHER, rules="length") is None


def test_set_role(store):
    store.create_user("alice", "viewer", GOOD, rules="length")
    assert store.set_role("alice", "admin").role == "admin"
    with pytest.raises(ValueError):
        store.set_role("alice", "boss")
    assert store.set_role("nobody", "admin") is None


def test_disable_and_enable_report_whether_they_changed(store):
    store.create_user("alice", "viewer", GOOD, rules="length")
    user, changed = store.disable_user("alice", actor="cli:test")
    assert changed and user.status() == "disabled" and user.disabled_by == "cli:test"
    assert store.disable_user("alice")[1] is False
    assert store.list_users(include_disabled=False) == []
    user, changed = store.enable_user("alice")
    assert changed and user.status() == "active" and user.disabled_at is None
    assert store.enable_user("alice")[1] is False
    assert store.disable_user("nobody") is None


def test_verify_user_returns_the_record_only_for_the_right_password(store):
    user = store.create_user("alice", "viewer", GOOD, rules="length")
    assert store.verify_user("alice", GOOD) == user
    assert store.verify_user("ALICE", GOOD) == user
    assert store.verify_user("alice", OTHER) is None


def test_unknown_and_disabled_users_cost_the_same_work_as_a_wrong_password(store):
    store.create_user("alice", "viewer", GOOD, rules="length")
    store.create_user("bob", "viewer", OTHER, rules="length")
    store.disable_user("bob")
    with patch("synthadoc.auth.store.passwords.verify_dummy") as dummy, \
         patch("synthadoc.auth.store.passwords.verify_password",
               wraps=passwords.verify_password) as real:
        assert store.verify_user("nobody", GOOD) is None
        assert store.verify_user("bob", OTHER) is None         # right password, but disabled
        assert dummy.call_count == 2 and real.call_count == 0
        assert store.verify_user("alice", "wrong password here") is None
        assert real.call_count == 1


def test_an_argon2_hash_at_the_old_minimum_is_replaced_by_the_current_cost_after_a_good_sign_in(store):
    argon2 = pytest.importorskip("argon2")
    store.create_user("alice", "viewer", GOOD, rules="length")
    old = argon2.PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1).hash(GOOD)
    with closing(store._connect()) as conn:
        conn.execute("UPDATE users SET password_hash = ?", (old,))
    assert store.verify_user("alice", GOOD) is not None
    current = _rows(store, "SELECT password_hash FROM users")[0][0]
    assert current.startswith("$argon2id$v=19$m=47104,t=2,p=1$") and current != old
    assert "password_rehashed" in [e.event for e in store.user_events()]


def test_a_hash_with_old_parameters_is_replaced_after_a_good_sign_in(store):
    store.create_user("alice", "viewer", GOOD, rules="length")
    weaker = _scrypt_with(GOOD, ln=14)
    with closing(store._connect()) as conn:
        conn.execute("UPDATE users SET password_hash = ?", (weaker,))
    assert store.verify_user("alice", GOOD) is not None
    current = _rows(store, "SELECT password_hash FROM users")[0][0]
    assert current != weaker and not passwords.verify_password(GOOD, current).needs_rehash
    assert "password_rehashed" in [e.event for e in store.user_events()]
    assert store.verify_user("alice", GOOD) is not None


def _scrypt_with(password, ln):
    import base64
    import hashlib
    salt = b"s" * 16
    digest = hashlib.scrypt(passwords.normalise(password).encode(), salt=salt, n=2 ** ln, r=8, p=2,
                            maxmem=256 * 1024 * 1024, dklen=32)
    enc = lambda raw: base64.b64encode(raw).decode().rstrip("=")  # noqa: E731
    return f"$scrypt$ln={ln},r=8,p=2${enc(salt)}${enc(digest)}"


def test_events_are_recorded_with_the_actor_and_never_hold_a_secret(store):
    store.create_user("alice", "viewer", GOOD, actor="cli:peter", rules="length")
    store.set_password("alice", OTHER, actor="cli:peter", rules="length")
    store.set_role("alice", "operator", actor="cli:peter")
    store.disable_user("alice", actor="cli:peter")
    store.enable_user("alice", actor="cli:peter")
    events = store.user_events()
    assert [e.event for e in events] == [
        "user_created", "password_changed", "role_changed", "user_disabled", "user_enabled"]
    assert {e.actor for e in events} == {"cli:peter"} and all(e.user_id for e in events)
    stored = _rows(store, "SELECT password_hash FROM users")[0][0]
    text = " ".join(f"{e.event} {e.detail}" for e in events)
    assert GOOD not in text and OTHER not in text and stored not in text
    assert events[2].detail == {"from": "viewer", "to": "operator"}


def test_user_events_cannot_be_changed_or_deleted(store):
    store.create_user("alice", "viewer", GOOD, rules="length")
    with closing(store._connect()) as conn:
        with pytest.raises(sqlite3.DatabaseError, match="append only"):
            conn.execute("UPDATE user_events SET event = 'x'")
        with pytest.raises(sqlite3.DatabaseError, match="append only"):
            conn.execute("DELETE FROM user_events")


def test_a_users_principal(store):
    user = store.create_user("alice", "operator", GOOD, rules="length")
    principal = user.principal("wiki-1")
    assert (principal.id, principal.type, principal.name, principal.role, principal.wiki_id) == (
        user.user_id, "user", "alice", "operator", "wiki-1")
    assert principal.scopes == frozenset(keys.ROLE_SCOPES["operator"])
    assert principal.subject == f"user:{user.user_id}"


def test_a_temporary_password_is_flagged_until_a_new_one_is_set(store):
    plain = store.create_user("alice", "viewer", GOOD, rules="length")
    assert plain.must_change_password is False
    temp = store.create_user("bob", "viewer", OTHER, temporary=True, rules="length")
    assert temp.must_change_password is True
    assert store.get_user("bob").must_change_password is True
    assert store.verify_user("bob", OTHER).must_change_password is True   # sign-in can see it
    assert store.set_password("bob", GOOD + " two", rules="length").must_change_password is False
    assert store.set_password("alice", OTHER, temporary=True, rules="length").must_change_password is True
    assert store.set_password("alice", GOOD, temporary=False, rules="length").must_change_password is False


def test_the_events_say_a_password_was_temporary_without_holding_it(store):
    store.create_user("bob", "viewer", OTHER, temporary=True, rules="length")
    store.set_password("bob", GOOD, temporary=True, rules="length")
    details = [e.detail for e in store.user_events() if e.event in ("user_created", "password_changed")]
    assert all(d.get("temporary") is True for d in details)
    assert OTHER not in str(details) and GOOD not in str(details)


def test_a_rehash_does_not_change_the_flag(store):
    store.create_user("bob", "viewer", GOOD, temporary=True, rules="length")
    with closing(store._connect()) as conn:
        conn.execute("UPDATE users SET password_hash = ?", (_scrypt_with(GOOD, ln=14),))
    assert store.verify_user("bob", GOOD).must_change_password is True
    assert store.get_user("bob").must_change_password is True


def test_a_sign_in_with_an_unencodable_password_is_just_wrong(store):
    store.create_user("alice", "viewer", GOOD, rules="length")
    assert store.verify_user("alice", "correct horse \ud800 battery staple") is None
    with pytest.raises(PolicyError):
        store.create_user("bob", "viewer", "correct horse \ud800 battery staple", rules="length")


def test_the_password_rules_must_be_named_by_the_caller(store):
    """A caller that forgot the configured rules would silently use the weaker ones."""
    with pytest.raises(TypeError):
        store.create_user("alice", "viewer", GOOD)
    store.create_user("alice", "viewer", GOOD, rules="length")
    with pytest.raises(TypeError):
        store.set_password("alice", OTHER)
