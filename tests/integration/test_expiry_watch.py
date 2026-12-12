# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The server starts the daily key-expiry check only when authentication is on."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import key_age
from synthadoc.integration.http_server import create_app


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))


def _run(wiki, enforce, monkeypatch):
    started, stopped = [], []

    async def fake(root, **kwargs):
        started.append(root)
        try:
            await asyncio.sleep(3600)
        finally:
            stopped.append(root)

    monkeypatch.setattr(key_age, "watch_expiring_keys", fake)
    config = wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + f"\n[auth]\nenforce = {'true' if enforce else 'false'}\n")
    with TestClient(create_app(wiki_root=wiki), base_url="http://localhost:7070"):
        pass
    return started, stopped


def test_started_with_enforcement_and_stopped_at_shutdown(tmp_wiki, home, monkeypatch):
    started, stopped = _run(tmp_wiki, True, monkeypatch)
    assert started == [tmp_wiki] and stopped == [tmp_wiki]


def test_not_started_without_enforcement(tmp_wiki, home, monkeypatch):
    started, _ = _run(tmp_wiki, False, monkeypatch)
    assert started == []
