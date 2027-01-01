# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Tells other commands that a server is using a wiki folder.

A serving process holds an exclusive lock on ``.synthadoc/server.lock`` for as long as it runs.
The operating system releases that lock when the process ends, however it ends (Ctrl+C, a crash,
``kill -9``, a container kill), so a wiki can never look busy after its server has gone. The file
itself is left in place and only the lock means anything; a file that merely exists says nothing.

The file is created readable by other accounts, and a check only needs to read it, so a command run
as another user (a container started with ``--user``) sees the lock of a server run by someone else.
When the file exists and still cannot be opened, the answer is "unknown", never "free": a caller
must not treat a wiki as idle because it could not look.

Nothing here is in the way of a server from an earlier version, which holds no lock: a command that
checks sees a wiki that nobody serves, as before. The lock reaches another process, or another
container, that uses the same folder through the same operating system kernel; it may not reach
across the file share of Docker Desktop, so a check that finds nothing is not proof of a stopped
server.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import IO, Optional

LOCK_NAME = "server.lock"

# Kept open for the life of the process: closing the file would drop the lock.
_held: dict[str, IO[bytes]] = {}


def _lock_path(wiki_root: Path) -> Path:
    return Path(wiki_root) / ".synthadoc" / LOCK_NAME


def _try_lock(fh: IO[bytes], exclusive: bool = True) -> bool:
    """Take the lock without waiting. False when another open file holds it. A check asks for a
    shared lock on systems that have one: it works on a file opened read-only and still fails
    while a server holds the exclusive one."""
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _open(wiki_root: Path) -> tuple[Optional[IO[bytes]], str]:
    """(file, "") when opened; (None, "free") when there is nothing to open; (None, "unknown")
    when the file is there but this account cannot open it."""
    path = _lock_path(wiki_root)
    if not path.parent.is_dir():
        return None, "free"
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        return os.fdopen(fd, "r+b"), ""
    except OSError:
        pass
    if not path.exists():
        return None, "free"          # a read-only folder: no lock, no server
    try:
        return os.fdopen(os.open(path, os.O_RDONLY), "rb"), ""
    except OSError:
        return None, "unknown"


def hold_server_lock(wiki_root: Path) -> bool:
    """Take the lock for the life of this process. False when another process holds it or the
    lock cannot be made; the server starts either way."""
    key = str(Path(wiki_root).resolve())
    if key in _held:
        return True
    fh, _state = _open(wiki_root)
    if fh is None:
        return False
    if not _try_lock(fh):
        fh.close()
        return False
    if sys.platform != "win32":
        try:                          # the umask may have narrowed it; other accounts must read it
            os.fchmod(fh.fileno(), 0o644)
        except OSError:
            pass
    _held[key] = fh
    return True


def server_lock_status(wiki_root: Path) -> str:
    """"held" when a server is using this wiki folder, "free" when none is, "unknown" when the lock
    file exists and cannot be opened. Takes the lock for an instant to find out and gives it back."""
    fh, state = _open(wiki_root)
    if fh is None:
        return state
    try:
        if _try_lock(fh, exclusive=False):
            _unlock(fh)
            return "free"
        return "held"
    finally:
        fh.close()


def server_lock_is_held(wiki_root: Path) -> bool:
    """True when a server is certainly using this wiki folder."""
    return server_lock_status(wiki_root) == "held"
