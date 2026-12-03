# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Users work on a machine without argon2-cffi (an Intel Mac), and move to argon2id when it
becomes available."""
from __future__ import annotations

import pytest

from synthadoc.auth import passwords
from synthadoc.auth.store import AuthStore

GOOD = "correct horse battery staple"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    (root / "wiki").mkdir(parents=True)
    return AuthStore.open(root)


def _hash(store):
    from contextlib import closing
    with closing(store._connect()) as conn:
        return conn.execute("SELECT password_hash FROM users").fetchone()[0]


def test_user_lifecycle_without_argon2(store, monkeypatch):
    monkeypatch.setattr(passwords, "_argon2", None)
    store.create_user("alice", "operator", GOOD, rules="length")
    assert _hash(store).startswith("$scrypt$ln=16,r=8,p=2$")
    assert store.verify_user("alice", GOOD) is not None
    assert store.verify_user("alice", "wrong password here") is None
    store.set_password("alice", "tangerine velocity harbour lamp", rules="length")
    assert store.verify_user("alice", "tangerine velocity harbour lamp") is not None
    assert store.verify_user("nobody", GOOD) is None


def test_a_scrypt_password_becomes_argon2id_at_the_next_good_sign_in(store, monkeypatch):
    pytest.importorskip("argon2")
    with monkeypatch.context() as m:
        m.setattr(passwords, "_argon2", None)
        store.create_user("alice", "viewer", GOOD, rules="length")
    assert _hash(store).startswith("$scrypt$")
    assert store.verify_user("alice", GOOD) is not None
    assert _hash(store).startswith("$argon2id$")
    assert store.verify_user("alice", GOOD) is not None


def test_an_argon2_password_on_a_machine_without_the_library_is_an_error(store, monkeypatch):
    pytest.importorskip("argon2")
    store.create_user("alice", "viewer", GOOD, rules="length")
    monkeypatch.setattr(passwords, "_argon2", None)
    with pytest.raises(passwords.AlgorithmUnavailable, match="user passwd"):
        store.verify_user("alice", GOOD)
    store.set_password("alice", GOOD, rules="length")                       # the fix the message names
    assert store.verify_user("alice", GOOD) is not None
