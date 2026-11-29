# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which commands may be scheduled from chat: routine maintenance of this wiki only.

A scheduled command runs on the host with the server's own rights, so the words coming from
a chat message are matched exactly against a short list. Anything else is added on the host
with ``synthadoc schedule add``.
"""
from __future__ import annotations

import shlex
from pathlib import PurePosixPath, PureWindowsPath

NOT_SCHEDULED = (
    "**Not scheduled.** From chat you can schedule `lint run`, `scaffold`, or `ingest` of a "
    "URL, a search, or a file inside this wiki. For anything else, run "
    "`synthadoc schedule add` on the machine that hosts the wiki."
)

# command words -> (options without a value, options with a value, number of arguments)
_ALLOWED: dict[tuple[str, ...], tuple[frozenset[str], frozenset[str], int]] = {
    ("lint", "run"): (
        frozenset({"--auto-resolve", "--no-adversarial", "--no-lifecycle", "--check-urls",
                   "--wait"}),
        frozenset({"--scope"}), 0),
    ("scaffold",): (frozenset(), frozenset(), 0),
    ("ingest",): (
        frozenset({"--batch", "--no-batch", "--force", "--analyse-only"}),
        frozenset({"--max-results", "-n", "--max-source-chars"}), 1),
}


def _inside_wiki(source: str) -> bool:
    """A URL, a search, or a relative path that stays below the wiki folder."""
    if source.startswith(("http://", "https://")):
        return True
    windows = PureWindowsPath(source)
    if windows.drive or windows.root or PurePosixPath(source).is_absolute():
        return False
    return not source.startswith("~") and ".." not in windows.parts


def is_chat_schedulable(op: str) -> bool:
    """True only when every word of *op* is expected. ``-w`` / ``--wiki`` is never allowed."""
    try:
        words = shlex.split(op)                      # as the scheduler will split it
    except ValueError:
        return False
    for command, (flags, with_value, wanted) in _ALLOWED.items():
        if tuple(words[:len(command)]) != command:
            continue
        rest = iter(words[len(command):])
        arguments = []
        for word in rest:
            if not word.startswith("-"):
                arguments.append(word)
                continue
            name, equals, value = word.partition("=")
            if name in with_value:
                if not equals:
                    value = next(rest, "")
                if not value or value.startswith("-"):
                    return False
            elif name not in flags or equals:
                return False
        return len(arguments) == wanted and all(_inside_wiki(a) for a in arguments)
    return False
