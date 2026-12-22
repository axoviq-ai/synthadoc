# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The cross-wiki endpoints say which peers were not read because they are not linked."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from synthadoc.agents.query_agent import QueryResult


def _result(**kw):
    base = dict(question="q", answer="Answer", citations=["wiki-a::P"], knowledge_gap=False,
                tokens_used=1, input_tokens=1, output_tokens=0, suggested_searches=[],
                routing_warning="wiki-b: not linked; run: synthadoc cross-wiki link wiki-a wiki-b",
                cross_wiki_offline=[], cross_wiki_unlinked=["wiki-b"],
                cross_wiki_searched=["wiki-a", "wiki-b"], cacheable=True, sub_questions_count=1)
    base.update(kw)
    return QueryResult(**base)  # type: ignore[arg-type]


def _events(body: str) -> dict[str, dict]:
    out, name = {}, ""
    for line in body.splitlines():
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            try:
                out[name] = json.loads(line[5:])
            except ValueError:
                pass
    return out


def _app(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    return create_app(wiki_root=tmp_wiki)


def _stream(tmp_wiki, *, agent_result=None, cached=None):
    agent = MagicMock()
    agent.run = AsyncMock(return_value=agent_result or _result())
    with patch("synthadoc.integration.http_server._make_cross_wiki_agent", return_value=agent), \
         patch("synthadoc.cli._wiki.read_registry_all", return_value={"wiki-a": {"port": 7070}}), \
         patch("synthadoc.integration.http_server._cw_fetch_peer_epochs",
               new=AsyncMock(return_value={"wiki-a": 1})), \
         patch("synthadoc.integration.http_server._cw_cache_read", new=AsyncMock(return_value=cached)), \
         patch("synthadoc.integration.http_server._cw_cache_write", new=AsyncMock()):
        with TestClient(_app(tmp_wiki)) as client:
            return client.get("/cross-wiki/query/stream", params={"q": "what is turing?"})


def test_a_live_answer_lists_the_unlinked_peer_apart_from_those_that_responded(tmp_wiki):
    result = _events(_stream(tmp_wiki).text)["wikis_result"]
    assert result["responded"] == ["wiki-a"]
    assert result["offline"] == []
    assert result["unlinked"] == ["wiki-b"]


def test_a_cached_answer_keeps_the_unlinked_peer_apart_too(tmp_wiki):
    cached = {"answer": "Cached", "citations": [], "knowledge_gap": False,
              "cross_wiki_searched": ["wiki-a", "wiki-b"], "cross_wiki_offline": [],
              "cross_wiki_unlinked": ["wiki-b"], "cross_wiki_skipped": False,
              "cross_wiki_skip_reason": ""}
    result = _events(_stream(tmp_wiki, cached=cached).text)["wikis_result"]
    assert result["responded"] == ["wiki-a"]
    assert result["unlinked"] == ["wiki-b"]


def test_an_entry_cached_before_this_field_existed_still_replays(tmp_wiki):
    cached = {"answer": "Cached", "citations": [], "knowledge_gap": False,
              "cross_wiki_searched": ["wiki-a", "wiki-b"], "cross_wiki_offline": [],
              "cross_wiki_skipped": False, "cross_wiki_skip_reason": ""}
    result = _events(_stream(tmp_wiki, cached=cached).text)["wikis_result"]
    assert result["unlinked"] == [] and result["responded"] == ["wiki-a", "wiki-b"]


def test_the_json_endpoint_reports_it(tmp_wiki):
    agent = MagicMock()
    agent.run = AsyncMock(return_value=_result())
    with patch("synthadoc.integration.http_server._make_cross_wiki_agent", return_value=agent):
        with TestClient(_app(tmp_wiki)) as client:
            data = client.post("/cross-wiki/query", json={"question": "q"}).json()
    assert data["cross_wiki_unlinked"] == ["wiki-b"]


def test_the_cache_keeps_the_field(tmp_wiki):
    import asyncio
    from synthadoc.integration.http_server import _cw_cache_write
    orch = MagicMock()
    orch._cache.set_query = AsyncMock()
    orch._wiki_epoch = 1
    asyncio.run(_cw_cache_write("k", orch, _result()))
    stored = orch._cache.set_query.await_args.args[2]
    assert stored["cross_wiki_unlinked"] == ["wiki-b"]
