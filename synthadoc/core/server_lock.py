# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Tells other commands that a server is using a wiki folder.

A serving process holds an exclusive lock on ``.synthadoc/server.lock`` for as long as it runs.
The operating system releases that lock when the process ends, however it ends (Ctrl+C, a crash,
``kill -9``, a container kill), so a wiki can never look busy after its server has gone. The file
itself is left in place and only the lock means anything; a file that merely exists says nothing.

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


def _try_lock(fh: IO[bytes]) -> bool:
    """Take the lock without waiting. False when another open file holds it."""
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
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


def _open(wiki_root: Path) -> Optional[IO[bytes]]:
    path = _lock_path(wiki_root)
    if not path.parent.is_dir():
        return None
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None          # a read-only folder: no lock, no harm
    return os.fdopen(fd, "r+b")


def hold_server_lock(wiki_root: Path) -> bool:
    """Take the lock for the life of this process. False when another process holds it or the
    lock cannot be made; the server starts either way."""
    key = str(Path(wiki_root).resolve())
    if key in _held:
        return True
    fh = _open(wiki_root)
    if fh is None:
        return False
    if not _try_lock(fh):
        fh.close()
        return False
    _held[key] = fh
    return True


def server_lock_is_held(wiki_root: Path) -> bool:
    """True when a server is using this wiki folder. Takes the lock for an instant to find out
    and gives it back; a folder with no .synthadoc is not held."""
    fh = _open(wiki_root)
    if fh is None:
        return False
    try:
        if _try_lock(fh):
            _unlock(fh)
            return False
        return True
    finally:
        fh.close()
