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


# libyaml's C parser when PyYAML was built with it (~7x faster on page
# frontmatter, identical results); the pure-Python parser otherwise.
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load_yaml(text: str):
    """``yaml.safe_load`` using the C parser when available."""
    return yaml.load(text, Loader=_YAML_LOADER)


# The fence is a line that is exactly "---" (trailing blanks allowed), at the very start of the
# text for the opening one. A "---" inside a value (a URL such as ".../coso---internal-control")
# is not a fence. "fm" and "body" are the text before and after the closing fence, so
# ``text[3:]`` splits the same way the old ``text.split("---", 2)`` did for ordinary files.
_FRONTMATTER_RE = re.compile(
    r"\A---(?P<fm>[ \t]*\r?\n(?:.*?\r?\n)?)---[ \t]*(?=\r?\n|\Z)", re.DOTALL)


def split_frontmatter(text: str) -> tuple[str, str] | None:
    """``(yaml_text, body)`` for a page that starts with a ``---`` block, else ``None``.

    The block ends at the first line that is exactly ``---``. Never split on the first
    ``---`` anywhere in the text: a URL, title or tag may contain three dashes, and cutting
    the block there loses the status, title and sources and, once the page is written back,
    keeps the loss.
    """
    m = _FRONTMATTER_RE.match(text)
    if m is None:
        return None
    return m.group("fm"), text[m.end():]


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
    if sys.platform == "win32":
        _replace_windows(tmp, path)
    else:
        os.replace(tmp, path)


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
