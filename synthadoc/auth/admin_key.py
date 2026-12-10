# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The local admin key: the one credential the loopback admin listener accepts.

It is a secret kept in the per-user secret home (never in the wiki folder, which is often
synced or committed), made by ``serve`` the first time enforcement is on. It is not an API
key: it is not in ``auth.db``, so the public listener does not know it and answers ``401``
to it. A request is trusted because it holds the key, never because of where it came from.
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from synthadoc.auth import keys
from synthadoc.auth.principal import Principal
from synthadoc.security import paths
from synthadoc.security.secret_store import (Secret, SecretRef, SecretStore, SecretStoreError,
                                             open_store)

PREFIX = "sda_"
ADMIN_KEY_NAME = "admin-key"
_SHAPE = re.compile(r"^sda_[A-Za-z0-9_-]{43}$")
_BOM = chr(0xFEFF)                   # a byte-order mark, spelt out so no invisible character is in the source
_NEVER_MATCHES = "\x00" * 48          # compared when no key is set, so a miss costs the same


def generate_admin_key() -> str:
    """``sda_`` and 256 random bits, url-safe (43 characters)."""
    return PREFIX + secrets.token_urlsafe(32)


def _clean(value: bytes) -> str:
    return value.decode("utf-8", "replace").lstrip(_BOM).strip()


@dataclass(frozen=True)
class AdminKeyStatus:
    """Where the key is and whether this call made it. ``path`` is ``None`` for a key the
    deployment supplied (environment or ``*_FILE``); never holds the value in its text."""
    path: Optional[Path]
    created: bool
    secret: Optional[Secret] = None

    def __repr__(self) -> str:
        return f"AdminKeyStatus(path={self.path!r}, created={self.created})"


def _check_shape(secret: Secret) -> None:
    if not _SHAPE.match(_clean(secret.reveal())):
        raise SecretStoreError("the local admin key has the wrong shape",
                               "It must be 'sda_' followed by 43 URL-safe characters. Remove "
                               "the secret (or the file) and restart to have one made.")


def ensure_admin_key(wiki_root: Path, *, store: Optional[SecretStore] = None) -> AdminKeyStatus:
    """The admin key for this wiki, made (owner-only) if it does not exist yet.

    A key supplied by the deployment (``SYNTHADOC_SECRET_AUTH_ADMIN_KEY`` or ``_FILE``) is
    used as it is and nothing is written. A store that cannot be used raises
    ``SecretStoreError``; the caller decides what that means for the listener.
    """
    wiki_root = Path(wiki_root)
    if store is None:
        supplied = open_store(backend="env").get(_env_ref(wiki_root))
        if supplied is not None:
            _check_shape(supplied)
            return AdminKeyStatus(None, False, supplied)
        store = open_store(wiki_root=wiki_root)
    wiki_id = paths.ensure_wiki_id(wiki_root)
    ref = SecretRef("auth", wiki_id, ADMIN_KEY_NAME)
    existing = store.get(ref)
    created = False
    if existing is None:
        if not store.writable:
            raise SecretStoreError("the local admin key is missing and the store is read-only",
                                   "Provide the key to the store, or use a writable one.")
        with store.lock(ref):
            existing = store.get(ref)
            if existing is None:
                store.put(ref, generate_admin_key().encode("ascii"))
                existing = store.get(ref)
                created = True
        if existing is None:                                     # pragma: no cover
            raise SecretStoreError("the local admin key could not be read back after creation")
    _check_shape(existing)
    directory = paths.secret_dir("auth", wiki_id, wiki_root=wiki_root)
    return AdminKeyStatus(directory / ADMIN_KEY_NAME, created, existing)


MARKER_NAME = "admin.pid"


def marker_path(wiki_root: Path) -> Path:
    """Where ``serve`` records that its admin listener is up (in the wiki's ``.synthadoc``,
    which holds a process id and nothing secret)."""
    return Path(wiki_root) / ".synthadoc" / MARKER_NAME


def write_marker(path: Path) -> None:
    Path(path).write_text(str(os.getpid()), encoding="ascii")


def remove_marker(path: Path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def pid_alive(pid: int) -> bool:
    """Is a process with this id running? It only asks: on Windows ``os.kill(pid, 0)`` would
    terminate the process, so the query goes through ``OpenProcess``."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code)))                 and code.value == 259                            # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OverflowError:
        return False
    return True


def listener_running(wiki_root: Path) -> bool:
    """True when the wiki's marker names a live process. This narrows the window in which the
    CLI could hand the admin key to whatever holds a free loopback port (a stopped server);
    it does not prove who is listening."""
    try:
        text = marker_path(wiki_root).read_text(encoding="ascii").strip()
        return text.isdigit() and pid_alive(int(text))
    except (OSError, ValueError):
        return False


def read_admin_key(wiki_root: Path) -> Optional[Secret]:
    """The admin key for the CLI to send: the deployment's (environment) first, then the one in
    the secret home. **Read only**: nothing is created or written, and a missing, unreadable or
    malformed key is ``None`` (``serve`` is what makes the key)."""
    wiki_id = paths.read_wiki_id(wiki_root)
    if wiki_id is None:
        return None
    try:
        secret = open_store(backend="env").get(_env_ref(wiki_root))
        if secret is None:
            secret = open_store(wiki_root=wiki_root).get(SecretRef("auth", wiki_id, ADMIN_KEY_NAME))
        if secret is not None:
            _check_shape(secret)
        return secret
    except (SecretStoreError, paths.SecretPathError):
        return None


def _env_ref(wiki_root: Path) -> SecretRef:
    # The environment backend ignores the wiki id; a valid one is still needed to build a ref.
    return SecretRef("auth", paths.ensure_wiki_id(wiki_root), ADMIN_KEY_NAME)


def load_admin_authenticator(wiki_root: Path) -> "AdminKeyAuthenticator":
    """For ``create_app``: reads the key if there is one, never creates it and never raises.
    No key (not made yet, unreadable home, malformed) gives an authenticator that refuses
    everything, so the admin listener fails closed while the public one keeps working."""
    import logging
    wiki_id = paths.read_wiki_id(wiki_root)
    try:
        supplied = open_store(backend="env").get(_env_ref(wiki_root)) if wiki_id else None
        secret = supplied
        if secret is None and wiki_id:
            secret = open_store(wiki_root=wiki_root).get(SecretRef("auth", wiki_id, ADMIN_KEY_NAME))
        if secret is not None:
            _check_shape(secret)
        return AdminKeyAuthenticator(wiki_id, secret)
    except SecretStoreError as exc:
        logging.getLogger(__name__).error("the local admin key cannot be used: %s",
                                          getattr(exc, "public_message", "unavailable"))
        return AdminKeyAuthenticator(wiki_id, None)


class AdminKeyAuthenticator:
    """Accepts ``sda_…`` only, in constant time. With no key set every credential is refused
    (after the same comparison), so the admin listener fails closed."""

    def __init__(self, wiki_id: Optional[str], secret: Optional[Secret]) -> None:
        self._wiki_id = wiki_id
        self._expected = _clean(secret.reveal()) if secret is not None else None

    async def authenticate(self, credential: str, client_ip: Optional[str]) -> Optional[Principal]:
        presented = (credential or "").encode("utf-8", "replace")
        expected = (self._expected if self._expected is not None else _NEVER_MATCHES).encode("utf-8")
        matched = hmac.compare_digest(presented, expected)
        if not matched or self._expected is None:
            return None
        return Principal(id="admin", type="local_admin", name="local admin", role="admin",
                         scopes=frozenset(keys.SCOPES), wiki_id=self._wiki_id)
