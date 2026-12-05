# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Which operations the scheduler may run unattended, and how to run them.

One parser answers both questions (step 7 design doc, 4.3): ``core/scheduler.py``'s fire loop
and ``agents/chat_schedule.py``'s chat-facing allowlist both call :func:`parse_schedulable`, so
there is no "allowed but undispatchable" op — an earlier design that kept the allowlist and the
dispatcher as two separately-maintained sets found exactly that gap.

Lives in ``core``, not ``agents``, because ``core/scheduler.py`` needs it and ``core`` does not
import ``agents``.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath


@dataclass(frozen=True)
class ScheduledCommand:
    """The parsed shape of one schedulable op: which command, and what was given."""

    command: tuple[str, ...]
    flags: frozenset[str]
    options: dict[str, str]
    arguments: list[str]


# command words -> (flags with no value, options with a value, number of positional arguments)
_ALLOWED: dict[tuple[str, ...], tuple[frozenset[str], frozenset[str], int]] = {
    ("lint", "run"): (
        frozenset({"--auto-resolve", "--no-adversarial", "--no-lifecycle", "--check-urls",
                   "--wait"}),
        frozenset({"--scope"}), 0),
    ("scaffold",): (frozenset(), frozenset(), 0),
    ("ingest",): (
        # --analyse-only is deliberately absent: it never enqueues a job (it POSTs
        # synchronously to /analyse), so it can never be a thing a scheduler dispatches.
        frozenset({"--batch", "--no-batch", "--force"}),
        frozenset({"--max-results", "-n", "--max-source-chars"}), 1),
}

# These must be positive integers — the CLI's own typer-based parsing would reject anything
# else too, so a bad value is refused here, at add/confirm time, not left to fail at fire time.
_INTEGER_OPTIONS = frozenset({"--max-results", "-n", "--max-source-chars"})


def _inside_wiki(source: str) -> bool:
    """A URL, a search, or a relative path that stays below the wiki folder."""
    if source.startswith(("http://", "https://")):
        return True
    windows = PureWindowsPath(source)
    if windows.drive or windows.root or PurePosixPath(source).is_absolute():
        return False
    return not source.startswith("~") and ".." not in windows.parts


def _positive_int(value: str) -> bool:
    # isascii() + isdecimal() guarantees int() cannot raise here: str.isdigit() is True
    # for non-decimal digit forms such as the superscript "²", which int() rejects — a
    # crash Peter's review caught (confirmed: parse_schedulable("ingest x -n ²") raised).
    return value.isascii() and value.isdecimal() and int(value) > 0


def parse_schedulable(op: str) -> ScheduledCommand | None:
    """The parsed shape of *op* if every word matches an allowed shape, else ``None``.

    ``-w`` / ``--wiki`` is never allowed — a scheduled op always runs against the wiki the
    entry belongs to, never one named on the command line.
    """
    try:
        words = shlex.split(op)
    except ValueError:
        return None
    for command, (flag_names, with_value, wanted) in _ALLOWED.items():
        if tuple(words[:len(command)]) != command:
            continue
        rest = iter(words[len(command):])
        flags: set[str] = set()
        options: dict[str, str] = {}
        arguments: list[str] = []
        for word in rest:
            if not word.startswith("-"):
                arguments.append(word)
                continue
            name, equals, value = word.partition("=")
            if name in with_value:
                if not equals:
                    value = next(rest, "")
                if not value or value.startswith("-"):
                    return None
                if name in _INTEGER_OPTIONS and not _positive_int(value):
                    return None
                options[name] = value
            elif name in flag_names and not equals:
                flags.add(name)
            else:
                return None
        if len(arguments) != wanted or not all(_inside_wiki(a) for a in arguments):
            return None
        return ScheduledCommand(command=command, flags=frozenset(flags), options=options,
                                 arguments=arguments)
    return None
