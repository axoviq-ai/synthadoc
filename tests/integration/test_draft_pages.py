# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""How many pages in wiki/ are still drafts, and what chat does when asked to lint them."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from synthadoc.agents.action_agent import routed_workflow_name
from synthadoc.auth.scope_map import workflow_scope
from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"


@pytest.fixture(autouse=True)
def home(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    async def nothing(*_args, **_kwargs):
        return None
    for name in ("refresh_overview", "link_promoted_pages"):
        monkeypatch.setattr(f"synthadoc.core.orchestrator.Orchestrator.{name}", nothing)


def _write(folder, slug, status):
    folder.mkdir(parents=True, exist_ok=True)
    line = f"status: {status}\n" if status else ""
    (folder / f"{slug}.md").write_text(f"---\ntitle: {slug}\n{line}---\nBody.\n", encoding="utf-8")


@pytest.fixture
def client(tmp_wiki):
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE) as c:
        yield c


def _count(client):
    return client.get("/lifecycle/drafts").json()["count"]


def test_counts_drafts_in_wiki_but_not_staged_or_system_pages(client, tmp_wiki):
    wiki = tmp_wiki / "wiki"
    _write(wiki, "one", "draft")
    _write(wiki, "two", "draft")
    _write(wiki, "live", "active")
    _write(wiki, "unmarked", "")
    _write(wiki, "index", "draft")
    _write(wiki / "candidates", "staged", "draft")
    assert _count(client) == 2


def test_count_follows_promotion_and_publishing(client, tmp_wiki):
    _write(tmp_wiki / "wiki" / "candidates", "staged", "draft")
    assert _count(client) == 0
    assert client.post("/candidates/staged/promote").status_code == 200
    assert _count(client) == 1
    _write(tmp_wiki / "wiki", "staged", "active")          # as lint does
    assert _count(client) == 0


@pytest.mark.parametrize("text", ["Run lint and report",
                                  "Run lint and report — 3 draft pages to publish"])
def test_the_reminder_text_runs_the_lint_report_which_needs_operate(text):
    assert routed_workflow_name(text) == "lint-report"
    assert workflow_scope("lint-report") == "operate"
