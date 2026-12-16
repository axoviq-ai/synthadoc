# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""No route or tool returns a secret from a stored source URL.

A source URL is stored as given (re-ingest, lint and claim re-verification need it) and masked
wherever it is displayed. The canary sits in a query parameter and in the user:password part
of the URL, in every place a source URL is kept; every route and tool that can return one is
called and the whole response is searched.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from synthadoc.core.queue import JobQueue
from synthadoc.integration.http_server import create_app
from synthadoc.storage.log import AuditDB

CANARY = "CANARY-srcurl-quokka-4417"
PARAM_URL = f"https://example.test/p?api_key={CANARY}&x=1"
USERINFO_URL = f"https://user:{CANARY}@example.test/p"

CANDIDATE = f"""---
title: Staged
status: draft
sources:
- file: {PARAM_URL}
- file: {USERINFO_URL}
---
# Staged
"""
ACTIVE = f"""---
status: active
sources:
  - file: '{PARAM_URL}'
    hash: abc
    size: 45000
    ingested: '2026-07-12'
    truncated: true
  - file: '{USERINFO_URL}'
    hash: def
    size: 10
    ingested: '2026-07-12'
lint_warnings:
  - claim: 'Claim A'
    concern: 'Overstated'
---

# Active
"""


@pytest.fixture
def wiki(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    (tmp_wiki / "wiki" / "candidates").mkdir()
    (tmp_wiki / "wiki" / "candidates" / "staged.md").write_text(CANDIDATE, encoding="utf-8")
    (tmp_wiki / "wiki" / "active.md").write_text(ACTIVE, encoding="utf-8")

    async def seed():
        queue = JobQueue(tmp_wiki / ".synthadoc" / "jobs.db")
        await queue.init()
        for url in (PARAM_URL, USERINFO_URL):
            job_id = await queue.enqueue("ingest", {"source": url}, submitter="test:queue")
            await queue.skip(job_id, f"could not fetch {url}")
        audit = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
        await audit.init()
        for url in (PARAM_URL, USERINFO_URL):
            await audit.record_claim_citations("active", [{
                "source_file": url, "line_start": 1, "line_end": 2, "claim_excerpt": "x"}])
            await audit.record_audit_event("j1", "citation_validation_failed", {
                "page_slug": "active", "source_file": url, "citation": "[[c]]", "reason": "r"})
            await audit.record_audit_event("j1", "ingest_started", {"source": url})

    asyncio.run(seed())
    return tmp_wiki


ROUTES = ["/candidates", "/candidates/staged", "/lint/report", "/provenance/citations",
          "/provenance/citations?broken=true", "/jobs", "/audit/events", "/audit/history",
          "/pages/active/history?include_content=true", "/snapshots", "/lifecycle/pages",
          "/lifecycle/events", "/lifecycle/drafts", "/graph", "/status", "/registry"]


@pytest.mark.parametrize("route", ROUTES)
def test_no_route_returns_the_canary(wiki, route):
    with TestClient(create_app(wiki_root=wiki), base_url="http://localhost:7070") as client:
        response = client.get(route)
        assert response.status_code == 200, response.text
        assert CANARY not in response.text
        if route == "/jobs":
            job_id = response.json()[0]["id"]
            assert CANARY not in client.get(f"/jobs/{job_id}").text


@pytest.mark.asyncio
async def test_no_mcp_tool_returns_the_canary(wiki):
    from synthadoc.config import load_config
    from synthadoc.core.orchestrator import Orchestrator
    pytest.importorskip("mcp.server.fastmcp")
    from synthadoc.integration.mcp_server import create_mcp_server
    async with Orchestrator(wiki_root=wiki, config=load_config()) as orch:
        mcp = create_mcp_server(orch)
        calls = [("synthadoc_read_page", {"slug": "active"}),
                 ("synthadoc_jobs", {"status": "all"}),
                 ("synthadoc_lint_report", {}),
                 ("synthadoc_list_pages", {}),
                 ("synthadoc_search", {"terms": "active"}),
                 ("synthadoc_status", {})]
        for name, args in calls:
            result = await mcp._tool_manager.call_tool(name, args, convert_result=False)
            assert CANARY not in str(result), name


def test_masking_is_display_only_the_stored_value_is_still_raw(wiki):
    assert PARAM_URL in (wiki / "wiki" / "active.md").read_text(encoding="utf-8")

    async def stored_jobs():
        queue = JobQueue(wiki / ".synthadoc" / "jobs.db")
        await queue.init()
        return [j.payload["source"] for j in await queue.list_jobs()]

    assert PARAM_URL in asyncio.run(stored_jobs())


def test_every_get_route_is_free_of_the_canary(wiki):
    """Walks every parameterless or slug-addressed GET route, so a route added later that
    returns a source URL fails here until it masks it. Routes needing a body or query
    string answer 4xx, which is fine: the canary must still be absent."""
    with TestClient(create_app(wiki_root=wiki), base_url="http://localhost:7070") as client:
        job_id = client.get("/jobs").json()[0]["id"]
        values = {"slug": "active", "job_id": job_id, "session_id": "none", "path": ""}
        walked = 0
        for route in client.app.routes:
            path = getattr(route, "path", "")
            if "GET" not in getattr(route, "methods", ()) or path.startswith(("/app", "/docs",
                                                                              "/openapi", "/redoc")):
                continue
            if "stream" in path or path in ("/shutdown",):
                continue                                  # long-lived, takes a question
            url = path
            for name, value in values.items():
                url = url.replace("{" + name + "}", value).replace("{" + name + ":path}", value)
            if "{" in url:
                continue
            response = client.get(url)
            assert CANARY not in response.text, url
            walked += 1
    assert walked >= 25, f"only {walked} routes walked: the walk is no longer covering the API"
