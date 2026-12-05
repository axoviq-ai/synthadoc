# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""parse_schedulable: the one parser the allowlist and the in-process dispatcher share."""
from __future__ import annotations

import pytest

from synthadoc.core.schedule_ops import ScheduledCommand, parse_schedulable


@pytest.mark.parametrize("op", [
    "lint run", "lint run --scope stale", "lint run --scope=orphans --auto-resolve",
    "lint run --no-adversarial --no-lifecycle --check-urls --wait",
    "scaffold",
    "ingest --batch raw_sources/", "ingest raw_sources/a.pdf --force",
    "ingest https://example.com/page?x=1", "ingest 'search for: Alan Turing' -n 5",
    "ingest raw_sources/big.pdf --max-source-chars 128000",
])
def test_recognised_shapes_parse(op):
    assert parse_schedulable(op) is not None, op


@pytest.mark.parametrize("op", [
    "key create --name x --role admin", "key revoke x", "wiki rebind", "uninstall w --yes",
    "serve", "export --format okf", "backup", "schedule add --op x --cron x", "lint",
    "lint report", "query hello", "retract scan --apply",
    "lint run -w other", "lint run --wiki other", "lint run --wiki=other", "lint run -wother",
    "scaffold -w other", "ingest raw_sources -w other", "-w other lint run",
    "ingest raw_sources/a.txt --", "ingest -- raw_sources/a.txt",
    "ingest --file raw_sources/list.txt", "ingest /etc/passwd", "ingest C:/Users/x/a.txt",
    "ingest 'C:\\Users\\x\\a.txt'", "ingest ~/a.txt", "ingest ../other/a.txt",
    "ingest raw_sources/../../a.txt", "ingest --batch /home", "ingest a.txt b.txt",
    "lint run --scope", "lint run --unknown", "scaffold extra", "ingest", "lint run 'open",
    # --analyse-only was never enqueue-only (it POSTs synchronously, no job) and is removed
    # from the allowlist entirely — it can never be a thing a scheduler dispatches.
    "ingest raw_sources/big.pdf --analyse-only",
    "ingest raw_sources/big.pdf --max-source-chars 128000 --analyse-only",
])
def test_unrecognised_shapes_refused(op):
    assert parse_schedulable(op) is None, op


@pytest.mark.parametrize("op", [
    "ingest raw_sources/a.pdf --max-results 0",
    "ingest raw_sources/a.pdf --max-results -1",
    "ingest raw_sources/a.pdf --max-results abc",
    "ingest 'search' -n 0",
    "ingest 'search' -n notanumber",
    "ingest raw_sources/a.pdf --max-source-chars 0",
    "ingest raw_sources/a.pdf --max-source-chars -5",
])
def test_non_positive_or_non_integer_options_refused(op):
    """A bad --max-results/-n/--max-source-chars value is rejected at parse time, not left
    to fail at fire time the way the CLI's own typer-based int parsing would also reject it."""
    assert parse_schedulable(op) is None, op


@pytest.mark.parametrize("digit", [
    "²",   # superscript two — str.isdigit() is True but int() raises (Peter's review)
    "٣",   # Arabic-Indic digit three
    "３",  # full-width digit three
])
def test_non_ascii_digit_options_refused_not_crashed(digit):
    """str.isdigit() alone is not enough: it is True for forms int() rejects (e.g. "²"),
    which crashed the parser outright rather than returning None. isascii()+isdecimal()
    must reject every non-plain-ASCII digit form without raising."""
    assert parse_schedulable(f"ingest raw_sources/a.pdf -n {digit}") is None


def test_ingest_batch_does_not_require_wait_or_vice_versa():
    """--wait only exists on lint run, --batch only on ingest — they can never combine
    (the design's rev. 3 review found an open decision about this combination was moot)."""
    assert parse_schedulable("ingest --batch raw_sources/ --wait") is None
    assert parse_schedulable("lint run --wait --batch") is None


def test_parsed_command_captures_flags_options_and_arguments():
    parsed = parse_schedulable("lint run --no-adversarial --check-urls --scope=orphans")
    assert parsed == ScheduledCommand(
        command=("lint", "run"),
        flags=frozenset({"--no-adversarial", "--check-urls"}),
        options={"--scope": "orphans"},
        arguments=[],
    )


def test_parsed_ingest_captures_source_as_argument():
    parsed = parse_schedulable("ingest raw_sources/a.pdf --force --max-results 5")
    assert parsed.command == ("ingest",)
    assert parsed.arguments == ["raw_sources/a.pdf"]
    assert "--force" in parsed.flags
    assert parsed.options == {"--max-results": "5"}


def test_malformed_shlex_refused():
    assert parse_schedulable("ingest 'unterminated") is None
