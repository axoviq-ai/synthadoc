# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``key list`` keeps a long name (a 50-character peer key) apart from the next column."""
from __future__ import annotations

import re

import pytest
from typer.testing import CliRunner

from synthadoc.auth import peers
from synthadoc.auth.store import AuthStore
from synthadoc.cli.main import app

runner = CliRunner()


@pytest.fixture
def wiki(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki"
    (root / "wiki").mkdir(parents=True)
    return root


def test_a_long_peer_name_does_not_run_into_the_grants_column(wiki):
    name = peers.peer_key_name("0b6f3d1e-5c0a-4b7e-9d2a-1f3c5e7a9b11", "abcd1234")
    AuthStore.open(wiki).create_key(name, ("read",), allow_reserved=True)
    out = runner.invoke(app, ["key", "list", "-w", str(wiki)]).output
    assert re.search(re.escape(name) + r"\s+read\b", out), out


def test_short_names_keep_the_usual_column_width(wiki):
    AuthStore.open(wiki).create_key("alice", ("read",))
    lines = runner.invoke(app, ["key", "list", "-w", str(wiki)]).output.splitlines()
    header = next(line for line in lines if line.startswith("KEY ID"))
    assert header.index("GRANTS") == len("KEY ID") + 7 + 22
