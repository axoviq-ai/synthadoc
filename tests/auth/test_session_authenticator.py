# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A session cookie becomes a user principal, and follows the user's current state."""
from __future__ import annotations

import asyncio
import time

import pytest

from synthadoc.auth.authenticator import ApiKeyAuthenticator, SessionAuthenticator
from synthadoc.auth.principal import Principal
from synthadoc.auth.store import AuthStore

GOOD = "correct horse battery staple"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    (root / "wiki").mkdir(parents=True)
    store = AuthStore.open(root)
    user = store.create_user("alice", "operator", GOOD, rules="length")
    auth = SessionAuthenticator(root, touch_interval=0.0)
    yield root, store, user, auth
    auth.close()


def test_the_principal_has_two_new_defaulted_fields():
    plain = Principal("k", "api_key", "n", None, frozenset(), None)
    assert plain.session_id is None and plain.must_change_password is False
    assert plain.subject == "api_key:k"


async def test_a_session_becomes_a_user_principal(setup):
    _root, store, user, auth = setup
    token, record = store.create_session(user.user_id, "10.0.0.1")
    principal = await auth.authenticate(token, "10.0.0.1")
    assert isinstance(auth, ApiKeyAuthenticator)
    assert (principal.id, principal.type, principal.name, principal.role) == (
        user.user_id, "user", "alice", "operator")
    assert principal.scopes == frozenset({"read", "write", "operate"})
    assert principal.session_id == record.session_id and principal.must_change_password is False
    assert principal.subject == f"user:{user.user_id}" and principal.wiki_id


async def test_a_temporary_password_shows_on_the_principal(setup):
    _root, store, _user, auth = setup
    temp = store.create_user("bob", "viewer", "tangerine velocity harbour lamp",
                             rules="length", temporary=True)
    token, _ = store.create_session(temp.user_id, None)
    assert (await auth.authenticate(token, None)).must_change_password is True


@pytest.mark.parametrize("bad", ["", "nonsense", "sd_" + "a" * 12 + "_" + "b" * 64,
                                 "sds_" + "0" * 12 + "_" + "0" * 64])
async def test_anything_else_is_not_authenticated(setup, bad):
    assert await setup[3].authenticate(bad, None) is None


async def test_a_password_change_or_disable_by_the_cli_ends_the_session_at_once(setup):
    _root, store, user, auth = setup
    token, _ = store.create_session(user.user_id, None)
    assert await auth.authenticate(token, None) is not None
    store.set_password("alice", "tangerine velocity harbour lamp", rules="length")
    assert await auth.authenticate(token, None) is None
    token, _ = store.create_session(user.user_id, None)
    store.disable_user("alice")
    assert await auth.authenticate(token, None) is None


async def test_a_role_change_applies_to_the_next_request(setup):
    _root, store, user, auth = setup
    token, _ = store.create_session(user.user_id, None)
    store.set_role("alice", "viewer")
    assert (await auth.authenticate(token, None)).scopes == frozenset({"read"})


async def test_the_last_seen_time_is_written_off_the_response_path_and_rate_limited(setup):
    root, store, user, _ = setup
    limited = SessionAuthenticator(root, touch_interval=3600.0)
    try:
        token, record = store.create_session(user.user_id, None)
        before = store.verify_session(token)[0].last_seen_at
        await asyncio.sleep(1.1)
        await limited.authenticate(token, None)
        await limited.authenticate(token, None)             # inside the interval: no second write
        for _ in range(50):                                  # the write runs on its own thread
            if store.verify_session(token)[0].last_seen_at > before:
                break
            await asyncio.sleep(0.05)
        assert store.verify_session(token)[0].last_seen_at > before
    finally:
        limited.close()


async def test_run_blocking_is_available_to_the_routes(setup):
    assert await setup[3].run_blocking(lambda: 41 + 1) == 42


def test_the_cookie_name_follows_the_wiki_id_and_is_none_before_there_is_one(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    (root / "wiki").mkdir(parents=True)
    auth = SessionAuthenticator(root)
    try:
        assert auth.cookie_name_now() is None            # no key or user has been made yet
        AuthStore.open(root)                             # creates the wiki id
        name = auth.cookie_name_now()
        assert name.startswith("synthadoc_sid_") and len(name) > len("synthadoc_sid_")
    finally:
        auth.close()
