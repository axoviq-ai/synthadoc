# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from synthadoc.auth.authenticator import ApiKeyAuthenticator, AuthUnavailable
from synthadoc.auth.principal import LOCAL, Principal, principal_of
from synthadoc.auth.store import AuthStore
from synthadoc.security import paths

T0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home, wiki


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make_auth(env, clock):
    made = []

    def _make(**kwargs):
        auth = ApiKeyAuthenticator(env[1], clock=clock, **kwargs)
        made.append(auth)
        return auth

    yield _make
    for auth in made:
        auth.close()


def _key(wiki, clock, name="ci", scopes=("read",), role="viewer", **kwargs):
    store = AuthStore.open(wiki, clock=clock)
    return store, store.create_key(name, scopes, role=role, **kwargs)


async def _wait_for(predicate, timeout=2.0):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "condition not met in time"
        await asyncio.sleep(0.01)


def test_principal_helpers():
    assert LOCAL.type == "local"
    assert all(LOCAL.has_scope(s) for s in ("read", "write", "operate", "admin"))
    p = Principal("a", "api_key", "ci", "viewer", frozenset({"read"}), "w")
    assert p.has_scope("read") and not p.has_scope("write")
    assert principal_of({}) is None
    assert principal_of({"state": {}}) is None
    assert principal_of({"state": {"principal": p}}) is p


async def test_valid_key_gives_a_principal(env, clock, make_auth):
    _, wiki = env
    _, made = _key(wiki, clock, scopes=("read", "write"), role="contributor")
    principal = await make_auth().authenticate(made.key, "10.0.0.1")
    assert principal == Principal(
        made.record.key_id, "api_key", "ci", "contributor",
        frozenset({"read", "write"}), paths.read_wiki_id(wiki))


async def test_wrong_revoked_and_expired_keys_give_none(env, clock, make_auth):
    _, wiki = env
    store, made = _key(wiki, clock, expires_at=T0 + timedelta(hours=1))
    auth = make_auth()
    assert await auth.authenticate(f"sd_{made.record.key_id}_{'0' * 64}", None) is None
    assert await auth.authenticate("not-a-key", None) is None
    assert await auth.authenticate(made.key, None) is not None
    clock.now = T0 + timedelta(hours=2)                      # expires while "serving"
    assert await auth.authenticate(made.key, None) is None
    clock.now = T0
    store.revoke_key("ci")
    assert await auth.authenticate(made.key, None) is None


async def test_no_store_gives_none_and_creates_nothing(env, make_auth):
    home, wiki = env
    assert await make_auth().authenticate("sd_" + "a" * 12 + "_" + "b" * 64, None) is None
    assert not home.exists()
    assert paths.read_wiki_id(wiki) is None


async def test_key_created_after_the_first_request_works(env, clock, make_auth):
    _, wiki = env
    auth = make_auth()
    assert await auth.authenticate("sd_" + "a" * 12 + "_" + "b" * 64, None) is None
    _, made = _key(wiki, clock)
    assert await auth.authenticate(made.key, None) is not None


async def test_deleted_database_is_noticed_and_not_recreated(env, clock, make_auth):
    _, wiki = env
    store, made = _key(wiki, clock)
    auth = make_auth(touch_interval=3600)
    assert await auth.authenticate(made.key, None) is not None
    await _wait_for(lambda: store.list_keys()[0].last_used_at is not None)
    for leftover in store.path.parent.glob("auth.db*"):
        leftover.unlink()
    assert await auth.authenticate(made.key, None) is None
    assert not store.path.exists()


async def test_changed_wiki_id_reopens(env, clock, make_auth):
    _, wiki = env
    _, old = _key(wiki, clock)
    auth = make_auth()
    assert await auth.authenticate(old.key, None) is not None
    (wiki / ".synthadoc" / "wiki_id").unlink()
    _, new = _key(wiki, clock)                                # new id, new auth.db
    assert await auth.authenticate(old.key, None) is None
    assert await auth.authenticate(new.key, None) is not None


async def test_store_error_raises_and_drops_the_cache(env, clock, make_auth):
    _, wiki = env
    _, made = _key(wiki, clock)
    auth = make_auth()
    assert await auth.authenticate(made.key, None) is not None
    with patch.object(AuthStore, "verify_key", side_effect=OSError("disk gone")):
        with pytest.raises(OSError):
            await auth.authenticate(made.key, None)
    assert auth._cached is None
    assert await auth.authenticate(made.key, None) is not None


async def test_all_threads_busy_is_unavailable_not_queued(env, clock, make_auth):
    _, wiki = env
    _, made = _key(wiki, clock)
    release = threading.Event()
    auth = make_auth(workers=1, wait_seconds=0.2)
    with patch.object(AuthStore, "verify_key", side_effect=lambda *_: release.wait(5) and None):
        first = asyncio.ensure_future(auth.authenticate(made.key, None))
        await asyncio.sleep(0.05)
        started = time.monotonic()
        with pytest.raises(AuthUnavailable):
            await auth.authenticate(made.key, None)
        assert time.monotonic() - started < 2
        # a cancelled caller must not hand its slot out while the thread still runs
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(AuthUnavailable):
            await auth.authenticate(made.key, None)
        release.set()
    assert await auth.authenticate(made.key, None) is not None


async def test_touch_records_use_once_per_interval(env, clock, make_auth):
    _, wiki = env
    store, made = _key(wiki, clock)
    auth = make_auth(touch_interval=3600)
    await auth.authenticate(made.key, "10.0.0.1")
    await _wait_for(lambda: store.list_keys()[0].last_used_at is not None)
    assert store.list_keys()[0].last_used_ip == "10.0.0.1"
    with patch.object(AuthStore, "touch") as touch:
        await auth.authenticate(made.key, "10.0.0.2")
        await asyncio.sleep(0.1)
    touch.assert_not_called()


async def test_slow_or_failing_touch_does_not_affect_the_request(env, clock, make_auth):
    _, wiki = env
    _, made = _key(wiki, clock)
    release = threading.Event()

    def slow_then_fail(*_):
        release.wait(5)
        raise OSError("locked")

    auth = make_auth()
    with patch.object(AuthStore, "touch", side_effect=slow_then_fail):
        started = time.monotonic()
        assert await auth.authenticate(made.key, None) is not None
        assert time.monotonic() - started < 2
        release.set()


async def test_close_then_use_again(env, clock, make_auth):
    _, wiki = env
    _, made = _key(wiki, clock)
    auth = make_auth()
    assert await auth.authenticate(made.key, None) is not None
    auth.close()
    assert await auth.authenticate(made.key, None) is not None


def test_works_across_event_loops(env, clock, make_auth):
    _, wiki = env
    _, made = _key(wiki, clock)
    auth = make_auth()
    for _ in range(2):
        assert asyncio.run(auth.authenticate(made.key, None)) is not None


def test_active_key_count(env, clock, make_auth):
    home, wiki = env
    auth = make_auth()
    assert auth.active_key_count() == 0
    assert not home.exists()
    store, _made = _key(wiki, clock)
    assert auth.active_key_count() == 1
    store.revoke_key("ci")
    assert auth.active_key_count() == 0


async def test_cancel_races_never_lose_a_thread_slot(env, clock, make_auth):
    """A caller cancelled just as it is granted a slot must give it back, or after
    ``workers`` of those every request would get 503 until restart. Guards the waiting
    code on every supported Python (3.11 on)."""
    auth = make_auth(workers=1, wait_seconds=1.0)
    for release_at in range(6):
        for cancel_at in range(6):
            gate = threading.Event()
            first = asyncio.ensure_future(auth._run_bounded(lambda: gate.wait(5)))
            await asyncio.sleep(0)
            waiting = asyncio.ensure_future(auth._run_bounded(lambda: None))
            for step in range(8):
                if step == release_at:
                    gate.set()
                    await first
                if step == cancel_at:
                    waiting.cancel()
                await asyncio.sleep(0)
            with contextlib.suppress(asyncio.CancelledError):
                await waiting
            assert await auth._run_bounded(lambda: "free") == "free", (release_at, cancel_at)
