# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Key age, "never expires", and the warning before a key runs out."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from synthadoc.auth import key_age
from synthadoc.auth.key_age import expiring_keys, format_age, warn_expiring_keys, watch_expiring_keys
from synthadoc.auth.store import AuthStore
from synthadoc.cli.main import app

# Tracks the real clock on purpose: the code under test reads keys through a store that uses
# the real clock, so a fixed date turns "expires in 5 days" into "already expired" once it passes.
NOW = datetime.now(timezone.utc).replace(microsecond=0)
runner = CliRunner()


@pytest.fixture
def wiki(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    (root / "wiki").mkdir(parents=True)
    return root


def make(wiki, name, days=None, clock=None):
    store = AuthStore.open(wiki, clock=lambda: NOW - timedelta(days=3))
    expires = NOW + timedelta(days=days) if days is not None else None
    return store, store.create_key(name, ("read",), expires_at=expires)


def test_format_age_picks_days_hours_or_minutes():
    assert format_age(NOW - timedelta(days=3, hours=2), NOW) == "3d"
    assert format_age(NOW - timedelta(hours=5), NOW) == "5h"
    assert format_age(NOW - timedelta(minutes=12), NOW) == "12m"
    assert format_age(NOW + timedelta(minutes=1), NOW) == "0m"


def test_the_window_is_fourteen_days_inclusive_and_skips_revoked_keys(wiki):
    store, _ = make(wiki, "none")
    make(wiki, "soon", days=5)
    make(wiki, "edge", days=14)
    make(wiki, "later", days=15)
    _, gone = make(wiki, "gone", days=2)
    store.revoke_key("gone")
    names = sorted(k.name for k in expiring_keys(store, NOW))
    assert names == ["edge", "soon"]


def test_key_list_shows_age_never_and_days_left(wiki, monkeypatch):
    monkeypatch.setattr(key_age, "_now", lambda: NOW)
    make(wiki, "plain")
    make(wiki, "soon", days=5)
    out = runner.invoke(app, ["key", "list", "-w", str(wiki)]).output
    header = next(line for line in out.splitlines() if line.startswith("KEY ID"))
    assert "AGE" in header
    plain = next(line for line in out.splitlines() if " plain " in line)
    soon = next(line for line in out.splitlines() if " soon " in line)
    assert "3d" in plain and "never" in plain and "(in" not in plain
    assert "3d" in soon and "(in 5d)" in soon


def test_the_warning_names_the_key_and_date_never_the_secret(wiki, caplog):
    store, made = make(wiki, "soon", days=5)
    make(wiki, "later", days=40)
    caplog.set_level(logging.WARNING)
    assert warn_expiring_keys(wiki, NOW) == 1
    [message] = [m for m in caplog.messages if "expires" in m]
    assert "soon" in message and made.record.key_id in message and f"{NOW + timedelta(days=5):%Y-%m-%d}" in message
    assert made.key not in message and "later" not in message


def test_no_keys_or_no_store_warns_nothing(wiki, caplog):
    caplog.set_level(logging.WARNING)
    assert warn_expiring_keys(wiki, NOW) == 0
    assert not caplog.messages


def test_the_daily_check_warns_again_after_a_day_and_not_before(wiki, caplog):
    make(wiki, "soon", days=5)
    caplog.set_level(logging.WARNING)
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(watch_expiring_keys(wiki, interval=86400, sleep=fake_sleep, clock=lambda: NOW))
    assert waits == [86400, 86400, 86400]
    assert len([m for m in caplog.messages if "expires" in m]) == 3     # start, +1 day, +2 days
