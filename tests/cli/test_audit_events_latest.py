# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""`synthadoc audit events` lists oldest first; `--latest` shows the newest events instead.

Without it, `-n 5` on a wiki with more than five events can never show what just happened, which
is what the handbook's "Check your setup" needs.
"""
import asyncio
import json

from typer.testing import CliRunner

from synthadoc.cli.main import app
from synthadoc.storage.log import AuditDB

runner = CliRunner()


def _wiki_with_events(tmp_path, count=8):
    (tmp_path / "wiki").mkdir()
    (tmp_path / ".synthadoc").mkdir()
    db = AuditDB(tmp_path / ".synthadoc" / "audit.db")

    async def seed():
        await db.init()
        for i in range(1, count + 1):
            await db.record_audit_event(f"job-{i}", f"event_{i}", {"n": i})

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(seed())
    finally:
        loop.close()
    return tmp_path


def _events(wiki, *args):
    result = runner.invoke(app, ["audit", "events", "--wiki", str(wiki), "--json", *args])
    lines = [l for l in result.output.splitlines() if not l.startswith("[wiki:")]
    return result, [e["event"] for e in json.loads("\n".join(lines))] if result.exit_code == 0 else []


def test_without_latest_the_oldest_events_come_first(tmp_path):
    _, names = _events(_wiki_with_events(tmp_path), "-n", "3")
    assert names == ["event_1", "event_2", "event_3"]


def test_latest_shows_the_newest_events_in_time_order(tmp_path):
    _, names = _events(_wiki_with_events(tmp_path), "-n", "3", "--latest")
    assert names == ["event_6", "event_7", "event_8"]


def test_latest_with_more_requested_than_exist_shows_all(tmp_path):
    _, names = _events(_wiki_with_events(tmp_path, count=3), "-n", "10", "--latest")
    assert names == ["event_1", "event_2", "event_3"]


def test_latest_cannot_be_combined_with_offset(tmp_path):
    result, _ = _events(_wiki_with_events(tmp_path), "--latest", "--offset", "2")
    assert result.exit_code != 0
    assert "--latest" in result.output and "--offset" in result.output
