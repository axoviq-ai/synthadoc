# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime, timezone, tzinfo
from pathlib import Path

import yaml

# The one definition lives in skills/frontmatter.py (stdlib only, so skills/ can use it without
# depending on the rest of Synthadoc); it is re-exported here for every other reader.
from synthadoc.skills.frontmatter import split_frontmatter  # noqa: F401


# libyaml's C parser when PyYAML was built with it (~7x faster on page
# frontmatter, identical results); the pure-Python parser otherwise.
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load_yaml(text: str):
    """``yaml.safe_load`` using the C parser when available."""
    return yaml.load(text, Loader=_YAML_LOADER)


def fmt_ts(ts: str | None, fmt: str = "%Y-%m-%d %H:%M", tz: tzinfo | None = None) -> str:
    """Convert a stored UTC timestamp to local time for display.

    Handles both ISO 8601 strings (``+00:00`` or ``Z`` suffix, as produced by
    ``datetime.now(timezone.utc).isoformat()``) and bare SQLite
    ``datetime('now')`` strings (``YYYY-MM-DD HH:MM:SS``, no tz marker,
    assumed UTC).

    Returns a string in the local system timezone formatted with *fmt*, or
    ``"—"`` when *ts* is ``None`` or empty. *tz* overrides the target zone (used
    by tests; callers normally leave it unset to get local time).
    """
    if not ts:
        return "—"
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz).strftime(fmt)
    except (ValueError, TypeError):
        return ts[:16] if ts else "—"


def normalise_ts(ts: str) -> str:
    """Normalise *ts* to a full ISO 8601 datetime with an explicit UTC offset.

    Accepts the same inputs as :func:`fmt_ts` plus date-only strings:

    * ``"2026-07-12"``                    → ``"2026-07-12T00:00:00Z"``
    * ``"2026-09-19T00:20:23"``           → ``"2026-09-19T00:20:23Z"``
    * ``"2026-09-19T00:20:23+00:00"``     → ``"2026-09-19T00:20:23Z"``
    * ``"2026-09-19T00:20:23Z"``          → ``"2026-09-19T00:20:23Z"``

    Returns *ts* unchanged when it cannot be parsed.
    """
    if not ts:
        return ts
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        # Last chance: bare date YYYY-MM-DD (fromisoformat won't accept it on
        # Python <3.11 as a datetime; try it as a date and promote to midnight UTC)
        from datetime import date as _date
        try:
            d = _date.fromisoformat(ts[:10])
            dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        except (ValueError, TypeError):
            return ts  # unparseable; pass through unchanged
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# C0 control characters other than tab, newline and carriage return. They have
# no place in Markdown, and a NUL makes grep and editors treat the file as binary.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def strip_control_chars(text: str) -> str:
    """*text* without C0 control characters, keeping tab, newline and CR."""
    return _CONTROL_CHARS_RE.sub("", text)


def _new_file_mode(existing_mode: "int | None", created_mode: "int | None") -> int:
    """The mode for the file that replaces *path*: the old file's, so a swap never changes who
    can read or write it. For a new file, the mode the temporary file was created with (it
    already reflects the umask) with group and other write removed, so a process whose umask is
    0000 (``docker exec`` can have one) still cannot create a file that every account can edit."""
    if existing_mode is not None:
        return existing_mode
    return (0o644 if created_mode is None else created_mode) & ~0o022


def _existing_mode(path: Path) -> "int | None":
    try:
        return path.stat().st_mode & 0o7777
    except OSError:
        return None


def _apply_mode(path: Path, mode: int) -> None:
    """POSIX permission bits; Windows has no such bits, so there is nothing to carry over."""
    if sys.platform == "win32":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def atomic_write_text(
    path: Path,
    text: str,
    encoding: str = "utf-8",
    newline: str = "\n",
) -> None:
    """Write *text* to *path* atomically via a .tmp sibling then os.replace().

    On POSIX, os.replace() swaps the directory entry atomically even when
    the target is open by another process — readers never see a partial file.

    On Windows, os.replace() raises PermissionError (WinError 5) when another
    process (e.g. Obsidian) holds the target open without FILE_SHARE_DELETE.
    _replace_windows() retries with exponential backoff so transient editor
    locks do not abort the write.
    """
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding=encoding, newline=newline)
    _apply_mode(tmp, _new_file_mode(_existing_mode(path), _existing_mode(tmp)))
    if sys.platform == "win32":
        _replace_windows(tmp, path)
    else:
        os.replace(tmp, path)


_EXTENDED_UNC = "\\\\?\\UNC\\"
_EXTENDED = "\\\\?\\"


def _plain_windows_path(p: str) -> str:
    """*p* without Windows' extended-length prefix (``\\\\?\\C:\\x`` -> ``C:\\x``, the UNC form
    ``\\\\?\\UNC\\host\\share`` -> ``\\\\host\\share``); unchanged when it has none."""
    if p.startswith(_EXTENDED_UNC):
        return "\\\\" + p[len(_EXTENDED_UNC):]
    if p.startswith(_EXTENDED):
        return p[len(_EXTENDED):]
    return p


def _is_delete_pending(real: str) -> bool:
    """``real`` is Windows' hidden holding place for a file whose delete is pending
    (``C:\\$Extend\\$Deleted\\<id>``): the name is already gone from its folder."""
    # lower(), not normcase(): the form is a Windows one wherever the code runs, and normcase
    # does nothing on POSIX.
    return real.lower()[1:].startswith(":\\$extend\\$deleted\\")


def confined_path(path: Path | str, root: Path | str) -> str:
    """The real path of *path*, which must be inside the real path of *root*, else PermissionError.

    realpath (so a link that leads outside is followed), then one startswith test that must be
    true before a path is returned: the containment form CodeQL's py/path-injection query
    recognises. resolve()+relative_to() is not recognised, and neither is a test with a second
    way past it (an earlier ``real != real_root and not real.startswith(...)`` left a path to the
    use that never evaluated the startswith). The root directory itself is not a file, so it
    needs no exception.

    On Windows ``os.path.realpath`` answers in the extended-length form (``\\\\?\\C:\\...``) for a
    file that is open, locked or being deleted at that instant, and in the plain form for the
    folder it is in. That is not a difference in where the file is, so the prefix is dropped
    before the two are compared; without that a page was refused as "outside" exactly while
    another thread was writing it.

    A file whose delete is pending (``filelock`` deletes a lock file when it is released) gets a
    third answer: the hidden ``C:\\$Extend\\$Deleted\\<id>`` folder, outside every wiki, so a
    thread asking for the same lock at that instant was refused. The name is already gone, so it
    means what a file that does not exist yet means: its folder's real path plus the name. The
    folder is still resolved and still has to be inside *root*.
    """
    real = _plain_windows_path(os.path.realpath(str(path)))
    if _is_delete_pending(real):
        folder, name = os.path.split(str(path))
        real = os.path.join(_plain_windows_path(os.path.realpath(folder or ".")), name)
    real_root = _plain_windows_path(os.path.realpath(str(root)))
    if not real.startswith(real_root + os.sep):
        raise PermissionError(f"{path} is outside {root}")
    return real


def read_text_retry(
    path: Path,
    root: Path,
    encoding: str = "utf-8",
    retries: int = 4,
    base_delay: float = 0.05,
) -> str:
    """``path.read_text()`` with a short backoff for Windows' transient PermissionError.

    *root* is the folder *path* must be inside (after symlinks are resolved); anything else
    raises PermissionError without being opened, so this shared helper can never be turned
    into a read of an arbitrary file by a caller that passes a request-derived path.

    Opening a file at the instant another thread or process replaces it (what
    :func:`atomic_write_text` does) raises PermissionError (WinError 5) for a few
    milliseconds; the writer retries that, so readers that can race a writer must too.
    Blocking: call it from a worker thread when on the event loop. Waits 0.05 s, 0.1 s, 0.2 s,
    0.4 s (~0.75 s) before giving up, then re-raises. Other errors propagate immediately.
    """
    real = confined_path(path, root)
    for attempt in range(retries + 1):
        try:
            return Path(real).read_text(encoding=encoding)
        except PermissionError:
            if attempt == retries:
                raise
            time.sleep(base_delay * (2 ** attempt))
    raise AssertionError("unreachable")  # pragma: no cover


def _replace_windows(
    src: Path,
    dst: Path,
    retries: int = 5,
    base_delay: float = 0.1,
) -> None:
    """os.replace() with exponential-backoff retry for Windows file-share locks.

    Attempts: 1 immediate + up to *retries* waits of base_delay * 2^attempt.
    Default schedule: 0.1 s, 0.2 s, 0.4 s, 0.8 s, 1.6 s — ~3.1 s total.
    Only retries on PermissionError; all other exceptions propagate immediately.
    """
    for attempt in range(retries + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == retries:
                raise
            time.sleep(base_delay * (2 ** attempt))
