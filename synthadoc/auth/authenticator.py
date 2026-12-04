# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Turn a presented credential into a :class:`Principal`.

All SQLite work runs on this module's own small executors. Any well-formed wrong key reaches
the database, so a flood must not occupy the thread pool the rest of the server uses, and a
caller that cannot get a thread within a bounded wait is refused rather than queued.
"""
from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Protocol

from synthadoc.auth import session_token
from synthadoc.auth.principal import Principal
from synthadoc.auth.store import AuthStore
from synthadoc.security import paths

logger = logging.getLogger(__name__)


class AuthUnavailable(Exception):
    """Credentials cannot be checked right now. Never treated as success."""


class Authenticator(Protocol):
    async def authenticate(self, credential: str, client_ip: Optional[str]) -> Optional[Principal]:
        """The caller's principal, or ``None`` when the credential is not accepted."""

    def close(self) -> None:
        """Release threads. The authenticator stays usable."""


class ApiKeyAuthenticator:
    """API keys from the wiki's ``auth.db``.

    The store is opened once and cached, because opening runs the schema transaction and the
    owner, permission and binding checks. Each request only re-checks that the wiki id is the
    same and ``auth.db`` still exists. Those other checks are **not** repeated on a cached
    store, which is why ``wiki rebind`` needs a server restart.
    """

    def __init__(self, wiki_root: Path, *, workers: int = 4, wait_seconds: float = 2.0,
                 touch_interval: float = 60.0,
                 clock: Optional[Callable[[], datetime]] = None) -> None:
        self._root = Path(wiki_root)
        self._workers = workers
        self._wait = wait_seconds
        self._touch_interval = touch_interval
        self._clock = clock
        # Read and replaced by the verification threads without a lock, on purpose: each
        # assignment swaps a whole tuple (or None), and every reader works on its own local
        # copy. The worst a race does is open the store twice.
        self._cached: Optional[tuple[str, AuthStore]] = None
        self._touched: dict[str, float] = {}
        self._pool: Optional[ThreadPoolExecutor] = None
        self._touch_pool: Optional[ThreadPoolExecutor] = None
        self._slots: Optional[asyncio.Semaphore] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ------------------------------------------------------------------- store

    def _current(self) -> Optional[tuple[str, AuthStore]]:
        """``(wiki_id, store)``, or ``None`` when there are no keys. Never creates anything."""
        wiki_id = paths.read_wiki_id(self._root)
        cached = self._cached
        if (cached is not None and cached[0] == wiki_id and cached[1].path.is_file()):
            return cached
        self._cached = None
        if wiki_id is None:
            return None
        store = AuthStore.open(self._root, create=False, clock=self._clock)
        if store is None:
            return None
        self._cached = (wiki_id, store)
        return self._cached

    def _verify(self, credential: str) -> Optional[tuple[AuthStore, Principal]]:
        try:
            current = self._current()
            if current is None:
                return None
            wiki_id, store = current
            record = store.verify_key(credential)
        except Exception:
            self._cached = None
            raise
        if record is None:
            return None
        return store, Principal(record.key_id, "api_key", record.name, record.role,
                                frozenset(record.scopes), wiki_id)

    def active_key_count(self) -> int:
        """For the startup notice. Synchronous and read-only."""
        current = self._current()
        return len(current[1].list_keys()) if current else 0

    def active_user_count(self) -> int:
        """Enabled users, for the startup notice. Synchronous and read-only."""
        current = self._current()
        return len(current[1].list_users(include_disabled=False)) if current else 0

    # ----------------------------------------------------------------- serving

    async def authenticate(self, credential: str, client_ip: Optional[str]) -> Optional[Principal]:
        found = await self._run_bounded(lambda: self._verify(credential))
        if found is None:
            return None
        store, principal = found
        self._record_use(store, principal.id, client_ip)
        return principal

    async def run_blocking(self, work: Callable):
        """Run blocking work (SQLite, password hashing) on this authenticator's bounded pool,
        for the sign-in routes, so a flood of sign-ins cannot starve the rest of the server."""
        return await self._run_bounded(work)

    async def _run_bounded(self, work: Callable):
        loop = asyncio.get_running_loop()
        if self._loop is not loop or self._slots is None:
            self._loop, self._slots = loop, asyncio.Semaphore(self._workers)
        if self._pool is None:
            self._pool = ThreadPoolExecutor(self._workers, thread_name_prefix="auth")
        slots = self._slots
        # asyncio.timeout, not wait_for: no second task between a grant and this caller, so
        # a cancellation cannot strand a permit.
        try:
            async with asyncio.timeout(self._wait):
                await slots.acquire()
        except TimeoutError:
            raise AuthUnavailable("every authentication thread is busy") from None

        def release(_done) -> None:
            try:
                loop.call_soon_threadsafe(slots.release)
            except RuntimeError:                     # the loop has closed
                pass

        try:
            running = self._pool.submit(work)
        except BaseException:
            slots.release()
            raise
        # Released when the thread finishes, not when the caller stops waiting.
        running.add_done_callback(release)
        return await asyncio.wrap_future(running)

    def _write_use(self, store: AuthStore, ident: str, client_ip: Optional[str]) -> None:
        store.touch(ident, client_ip)

    def _record_use(self, store: AuthStore, key_id: str, client_ip: Optional[str]) -> None:
        """``last_used_*``, off the response path and at most once per interval per key."""
        now = time.monotonic()
        last = self._touched.get(key_id)
        if last is not None and now - last < self._touch_interval:
            return
        self._touched[key_id] = now

        def touch() -> None:
            try:
                self._write_use(store, key_id, client_ip)
            except Exception as exc:
                logger.warning("could not record the last use of %s: %s", key_id, exc)

        if self._touch_pool is None:
            self._touch_pool = ThreadPoolExecutor(1, thread_name_prefix="auth-touch")
        self._touch_pool.submit(touch)

    def close(self) -> None:
        for pool in (self._pool, self._touch_pool):
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
        self._pool = self._touch_pool = self._slots = self._loop = None


class SessionAuthenticator(ApiKeyAuthenticator):
    """Sign-in sessions from the wiki's ``auth.db``, with the same store cache, bounded
    pool and off-path "last seen" write as the API-key authenticator."""

    def _verify(self, credential: str) -> Optional[tuple[AuthStore, Principal]]:
        try:
            current = self._current()
            if current is None:
                return None
            wiki_id, store = current
            found = store.verify_session(credential)
        except Exception:
            self._cached = None
            raise
        if found is None:
            return None
        record, user, _secret = found
        return store, user.principal(wiki_id, session_id=record.session_id)

    def _write_use(self, store: AuthStore, ident: str, client_ip: Optional[str]) -> None:
        store.touch_session(ident)

    def store_now(self) -> Optional[tuple[str, AuthStore]]:
        """``(wiki_id, store)`` for the sign-in routes, or ``None`` when nobody was ever made.
        Blocking: call it through :meth:`run_blocking`."""
        return self._current()

    def cookie_name_now(self) -> Optional[str]:
        """The sign-in cookie's name for this wiki, or ``None`` while the wiki has no id yet
        (no key or user was ever made, so nobody can be signed in). Looked up per request,
        because the id appears when the CLI first creates one while the server runs."""
        wiki_id = paths.read_wiki_id(self._root)
        return session_token.cookie_name(wiki_id) if wiki_id else None

    async def authenticate(self, credential: str, client_ip: Optional[str]) -> Optional[Principal]:
        found = await self._run_bounded(lambda: self._verify(credential))
        if found is None:
            return None
        store, principal = found
        self._record_use(store, principal.session_id, client_ip)
        return principal
