# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Where Synthadoc keeps secrets it must read back: a small store behind one interface.

``file`` (the default) keeps one file per secret under ``<home>/<area>/<wiki_id>/``, in
the private directories :mod:`paths` creates and verifies. ``env`` is read-only, for
secrets handed in by the deployment (Docker or Compose secrets, environment variables).
A keyring backend is not available yet.

Rules (interface spec sections 0 and 2):

* A secret is a :class:`Secret`: it never shows its value in ``repr``, ``str`` or a log,
  and cannot be pickled.
* Writes are atomic and the file is created owner-only; the temporary file is a
  ``mkstemp`` sibling, never a predictable ``.tmp`` name with default permissions.
* ``lock`` is a cross-process exclusive lock (``filelock``) for read-modify-write
  cycles, such as rotating a refresh token. Readers do not lock. It is a plain ``with``
  block: **never hold it across an ``await``** (the page-lock rule); register
  ``".lock("`` in the guarded-lock list of ``tests/agents/test_page_lock_async_safety.py``.
* Fail closed: any doubt (a link, a foreign owner, another wiki's id, a failed write)
  raises :class:`SecretStoreError`. ``str(error)`` and ``public_message`` are generic and
  safe for API clients; ``detail`` is for the server log and ``hint`` for the operator.

Leaf module: stdlib, ``filelock`` and :mod:`synthadoc.security` only.
"""
from __future__ import annotations

import contextlib
import hmac
import logging
import os
import re
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import ContextManager, Iterator, Optional, Protocol

import filelock

from synthadoc.security import paths

logger = logging.getLogger(__name__)

MAX_SECRET_BYTES = 1024 * 1024
DEFAULT_LOCK_TIMEOUT = 30.0

_WINDOWS = sys.platform == "win32"
_WIKI_AREAS = ("auth", "live", "peers")
_AREAS = _WIKI_AREAS + ("providers",)
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_ENV_PREFIX = "SYNTHADOC_SECRET_"
_BACKENDS = ("file", "env", "keyring")
_REPLACE_TRIES = 40                                    # Windows refuses to replace an open file


class SecretStoreError(Exception):
    """A secret could not be read, written or locked, or a reference was not acceptable."""

    public_message = "Secret storage failed."

    def __init__(self, detail: str = "", hint: str = "") -> None:
        super().__init__(self.public_message)
        self.detail = detail
        self.hint = hint


# --------------------------------------------------------------------------- values

class Secret:
    """Bytes that never show themselves: ``repr`` and ``str`` are ``Secret(***)``."""

    __slots__ = ("_value",)
    __hash__ = None                                    # type: ignore[assignment]

    def __init__(self, value: "bytes | bytearray") -> None:
        if not isinstance(value, (bytes, bytearray)):
            raise TypeError("a Secret holds bytes")
        object.__setattr__(self, "_value", bytes(value))

    def reveal(self) -> bytes:
        return self._value

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "Secret(***)"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        return hmac.compare_digest(self._value, other._value)

    def __reduce__(self):
        raise TypeError("a Secret cannot be pickled")

    def __copy__(self) -> "Secret":
        return Secret(self._value)

    def __deepcopy__(self, memo) -> "Secret":
        return Secret(self._value)


@dataclass(frozen=True)
class SecretRef:
    """``area`` is one of auth, live, peers (per wiki) or providers (no wiki id).

    ``name`` becomes a file name, so it is validated: lower-case letters, digits, ``.``,
    ``_`` and ``-``, 1 to 64 characters, starting with a letter or digit. Names the store
    itself uses (``binding.json``, ``*.lock``, ``auth.db*``) are reserved.
    """

    area: str
    wiki_id: Optional[str]
    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.area, str) or self.area not in _AREAS:
            raise SecretStoreError(f"unknown secret area {self.area!r}")
        if self.area == "providers":
            if self.wiki_id is not None:
                raise SecretStoreError("the providers area has no wiki id")
        elif not paths._valid_id(self.wiki_id):
            raise SecretStoreError(f"a secret in {self.area!r} needs a valid wiki id")
        if not isinstance(self.name, str) or not _NAME_RE.fullmatch(self.name) \
                or _reserved(self.name):
            raise SecretStoreError(f"invalid or reserved secret name {self.name!r}")


def _reserved(name: str) -> bool:
    return name == "binding.json" or name.endswith(".lock") or name.startswith("auth.db")


class SecretStore(Protocol):
    writable: bool

    def get(self, ref: SecretRef) -> Optional[Secret]: ...
    def put(self, ref: SecretRef, value: bytes) -> None: ...
    def delete(self, ref: SecretRef) -> None: ...
    def list(self, area: str, wiki_id: Optional[str]) -> "list[SecretRef]": ...
    def lock(self, ref: SecretRef, *, timeout: float = DEFAULT_LOCK_TIMEOUT) -> ContextManager[None]: ...


# ------------------------------------------------------------------- environment

def _read_limited(path: Path, label: str) -> bytes:
    try:
        with open(path, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise SecretStoreError(f"{label} is not a regular file")
            data = fh.read(MAX_SECRET_BYTES + 1)
    except SecretStoreError:
        raise
    except OSError as exc:
        raise SecretStoreError(f"cannot read {label}: {exc}") from exc
    if len(data) > MAX_SECRET_BYTES:
        raise SecretStoreError(f"{label} is larger than {MAX_SECRET_BYTES} bytes")
    return data


def env_or_file(name: str) -> Optional[Secret]:
    """``NAME_FILE`` (a Docker or Compose secret path) wins over ``NAME``.

    Unset, empty or whitespace-only counts as "not set". A ``NAME_FILE`` that is set but
    unreadable is an error: there is no silent fallback to ``NAME``.
    """
    if not isinstance(name, str) or not _ENV_NAME_RE.fullmatch(name):
        raise SecretStoreError(f"invalid environment variable name {name!r}")
    file_var = os.environ.get(name + "_FILE", "")
    if file_var.strip():
        data = _read_limited(Path(file_var), f"{name}_FILE")
        if data.endswith(b"\r\n"):
            data = data[:-2]
        elif data.endswith(b"\n"):
            data = data[:-1]
        return Secret(data) if data.strip() else None
    plain = os.environ.get(name, "")
    return Secret(plain.encode("utf-8", "surrogateescape")) if plain.strip() else None


# ---------------------------------------------------------------------- file backend

def _public(exc: "paths.SecretPathError") -> SecretStoreError:
    return SecretStoreError(exc.detail, exc.hint)


def _own_private_file(path: Path, *, quiet: bool = False) -> None:
    """Make sure *path* is a regular file only the current user can reach; widened
    permissions on a file the user owns are repaired with a warning, anything else is
    refused. *quiet* skips the warning, for a file the store itself has just created (a
    fresh lock file inherits its permissions, so fixing them is routine)."""
    try:
        st = path.lstat()
    except OSError as exc:
        raise SecretStoreError(f"cannot inspect {path}: {exc}") from exc
    if paths._is_link(path) or not stat.S_ISREG(st.st_mode):
        raise SecretStoreError(f"{path} is not a plain file")
    if _WINDOWS:
        from synthadoc.security import _winacl
        try:
            _winacl.verify_current_user_only(str(path))
            return
        except _winacl.AclError:
            pass
        try:
            _winacl.restrict_to_current_user(str(path))
            _winacl.verify_current_user_only(str(path))
        except _winacl.AclError as exc:
            raise SecretStoreError(f"cannot make {path} private: {exc}") from exc
        if not quiet:
            logger.warning("repaired the permissions of a secret file (it was readable by others)")
        return
    if st.st_uid != os.getuid():
        raise SecretStoreError(f"{path} is owned by another user")
    if stat.S_IMODE(st.st_mode) & 0o077:
        try:
            os.chmod(path, 0o600)
        except OSError as exc:
            raise SecretStoreError(f"cannot make {path} private: {exc}") from exc
        if not quiet:
            logger.warning("repaired the permissions of a secret file (it was readable by others)")


class _FileStore:
    writable = True

    def __init__(self, wiki_root: Path, home: Optional[Path]) -> None:
        self._root = Path(wiki_root)
        try:
            self._home = paths.check_home(self._root, home)
        except paths.SecretPathError as exc:
            raise _public(exc) from exc

    # -- helpers

    def _directory(self, area: str, wiki_id: Optional[str]) -> Path:
        if area not in _WIKI_AREAS:
            raise SecretStoreError(f"the file backend does not keep the {area!r} area")
        if wiki_id is None or paths.read_wiki_id(self._root) != wiki_id:
            raise SecretStoreError("a secret was requested for a wiki this store does not serve")
        try:
            return paths.secret_dir(area, wiki_id, wiki_root=self._root, home=self._home)
        except paths.SecretPathError as exc:
            raise _public(exc) from exc

    def _path(self, ref: SecretRef) -> Path:
        return self._directory(ref.area, ref.wiki_id) / ref.name

    # -- interface

    def get(self, ref: SecretRef) -> Optional[Secret]:
        path = self._path(ref)
        for attempt in range(_REPLACE_TRIES if _WINDOWS else 1):
            try:
                return self._read(path)
            except SecretStoreError as exc:
                # On Windows a file being replaced is unreachable for an instant.
                if not isinstance(exc.__cause__, PermissionError) or attempt == _REPLACE_TRIES - 1:
                    raise
                time.sleep(0.005)
        raise AssertionError("unreachable")                  # pragma: no cover

    @staticmethod
    def _read(path: Path) -> Optional[Secret]:
        if not os.path.lexists(path):
            return None
        _own_private_file(path)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise SecretStoreError(f"cannot open {path}: {exc}") from exc
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise SecretStoreError(f"{path} is not a plain file")
            data = fh.read(MAX_SECRET_BYTES + 1)
        if len(data) > MAX_SECRET_BYTES:
            raise SecretStoreError(f"{path} is larger than {MAX_SECRET_BYTES} bytes")
        return Secret(data)

    def put(self, ref: SecretRef, value: bytes) -> None:
        if not isinstance(value, (bytes, bytearray)) or not value or len(value) > MAX_SECRET_BYTES:
            raise SecretStoreError("a secret must be 1 to %d bytes" % MAX_SECRET_BYTES)
        target = self._path(ref)
        if paths._is_link(target) or target.is_dir():
            raise SecretStoreError(f"{target} is not a plain file")
        fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp-")
        try:
            if _WINDOWS:
                from synthadoc.security import _winacl
                _winacl.restrict_to_current_user(tmp)
            with os.fdopen(fd, "wb") as fh:
                fh.write(bytes(value))
                fh.flush()
                os.fsync(fh.fileno())
            self._replace(tmp, target)
        except BaseException as exc:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            if isinstance(exc, OSError):
                raise SecretStoreError(f"cannot write {target}: {exc}") from exc
            raise
        self._sync_directory(target.parent)

    @staticmethod
    def _replace(tmp: str, target: Path) -> None:
        for attempt in range(_REPLACE_TRIES if _WINDOWS else 1):
            try:
                os.replace(tmp, target)
                return
            except PermissionError:
                if attempt == _REPLACE_TRIES - 1:
                    raise
                time.sleep(0.01)                         # a reader has it open for a moment

    @staticmethod
    def _sync_directory(directory: Path) -> None:
        if _WINDOWS:
            return
        with contextlib.suppress(OSError):
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def delete(self, ref: SecretRef) -> None:
        target = self._path(ref)
        if target.is_dir() and not paths._is_link(target):
            raise SecretStoreError(f"{target} is not a plain file")
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            raise SecretStoreError(f"cannot delete {target}: {exc}") from exc

    def list(self, area: str, wiki_id: Optional[str]) -> "list[SecretRef]":
        if area not in _WIKI_AREAS:
            raise SecretStoreError(f"unknown secret area {area!r}")
        directory = self._directory(area, wiki_id)
        names = sorted(
            p.name for p in directory.iterdir()
            if _NAME_RE.fullmatch(p.name) and not _reserved(p.name)
            and p.is_file() and not paths._is_link(p))
        return [SecretRef(area, wiki_id, n) for n in names]

    @contextlib.contextmanager
    def lock(self, ref: SecretRef, *, timeout: float = DEFAULT_LOCK_TIMEOUT) -> Iterator[None]:
        path = self._path(ref).with_name(ref.name + ".lock")
        flock = filelock.FileLock(str(path), timeout=timeout, mode=0o600)
        try:
            flock.acquire()
        except filelock.Timeout as exc:
            raise SecretStoreError(
                f"timed out waiting for the lock on {ref.area}/{ref.name}",
                "Another Synthadoc process is using this secret. Try again in a moment.",
            ) from exc
        except OSError as exc:
            raise SecretStoreError(f"cannot take the lock {path}: {exc}") from exc
        try:
            if os.path.lexists(path):
                _own_private_file(path, quiet=True)
            yield
        finally:
            flock.release()


# ----------------------------------------------------------------------- env backend

def normalize_name(name: str) -> str:
    """The form of a secret name the environment backend can tell apart: lower case, with
    ``.`` and ``-`` as ``_``. A variable name cannot distinguish ``a-b``, ``a.b`` and
    ``a_b``, so ``EnvStore.list`` returns this form; compare names through it."""
    return re.sub(r"[.\-]", "_", name).lower()


def _env_var(area: str, name: str) -> str:
    return _ENV_PREFIX + area.upper() + "_" + normalize_name(name).upper()


class _EnvStore:
    """Read-only: ``SYNTHADOC_SECRET_<AREA>_<NAME>`` or the same with ``_FILE``.

    One process serves one wiki, so the wiki id is not part of the variable name.
    """

    writable = False

    def get(self, ref: SecretRef) -> Optional[Secret]:
        return env_or_file(_env_var(ref.area, ref.name))

    def put(self, ref: SecretRef, value: bytes) -> None:
        raise SecretStoreError("the environment backend is read-only")

    def delete(self, ref: SecretRef) -> None:
        raise SecretStoreError("the environment backend is read-only")

    def list(self, area: str, wiki_id: Optional[str]) -> "list[SecretRef]":
        if area not in _AREAS:
            raise SecretStoreError(f"unknown secret area {area!r}")
        prefix = _ENV_PREFIX + area.upper() + "_"
        found = set()
        for key in os.environ:
            if not key.startswith(prefix):
                continue
            base = key[:-5] if key.endswith("_FILE") else key
            found.add(base)
        refs = []
        for var in sorted(found):
            name = var[len(prefix):].lower()
            try:
                ref = SecretRef(area, wiki_id, name)
            except SecretStoreError:
                continue
            if env_or_file(var) is not None:
                refs.append(ref)
        return sorted(refs, key=lambda r: r.name)

    def lock(self, ref: SecretRef, *, timeout: float = DEFAULT_LOCK_TIMEOUT) -> ContextManager[None]:
        return contextlib.nullcontext()


# --------------------------------------------------------------------------- opening

def open_store(*, backend: str = "file", home: Optional[Path] = None,
               wiki_root: Optional[Path] = None) -> SecretStore:
    """Open a secret store.

    ``file`` needs *wiki_root* and refuses at once when the home is relative, inside that
    folder, or inside a git work tree (the error names ``SYNTHADOC_HOME`` as the fix).
    """
    if backend == "keyring":
        raise SecretStoreError("the keyring backend is not available in this version")
    if not isinstance(backend, str) or backend not in ("file", "env"):
        raise SecretStoreError(f"unknown secret backend {backend!r}")
    if backend == "env":
        return _EnvStore()
    if wiki_root is None:
        raise SecretStoreError("the file backend needs the wiki folder")
    return _FileStore(Path(wiki_root), None if home is None else Path(home))
