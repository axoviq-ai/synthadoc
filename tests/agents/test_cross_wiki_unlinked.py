# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A peer that is not linked (or whose key was refused) is not reported as searched.

The coordinator never read such a peer. It used to be counted as one that "responded", so a
reader saw "Searched: a, b" for an answer that came from a alone.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from synthadoc.agents.cross_wiki_query_agent import (
    CrossWikiQueryAgent, PeerNotLinked, PeerRefused,
)

REGISTRY = {
    "coordinator": {"path": "/wikis/coord", "port": 7070, "purpose_summary": "Finance domain"},
    "target": {"path": "/wikis/target", "port": 7071, "purpose_summary": "Legal domain"},
}


OWN_OK = {"wiki_name": "coordinator", "purpose_summary": "Finance", "routing_warning": "",
          "pages": [{"slug": "p", "title": "P", "score": 4.0, "content": "c"}]}


def _peer_fails_with(failure):
    """The coordinator answers; only the peer (port 7071) fails."""
    async def fetch(base_url, *args, **kwargs):
        if base_url.endswith(":7071"):
            raise failure
        return OWN_OK
    return fetch


def _agent():
    provider = MagicMock()
    resp = MagicMock()
    resp.text, resp.total_tokens, resp.input_tokens, resp.output_tokens = "An answer", 1, 1, 1
    provider.complete = AsyncMock(return_value=resp)
    return CrossWikiQueryAgent(provider=provider, registry=REGISTRY, own_wiki_name="coordinator")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [PeerNotLinked, PeerRefused])
async def test_a_peer_that_never_answered_is_unlinked_not_offline_and_not_searched(failure):
    agent = _agent()
    with patch.object(agent, "_fetch_retrieve", _peer_fails_with(failure())):
        result = await agent.run("is anything linked?")
    assert result.cross_wiki_unlinked == ["target"]
    assert result.cross_wiki_offline == []
    assert "not linked" in result.routing_warning or "refused" in result.routing_warning


@pytest.mark.asyncio
async def test_a_peer_that_answers_is_not_listed_as_unlinked():
    agent = _agent()
    ok = {"wiki_name": "target", "purpose_summary": "Legal", "routing_warning": "",
          "pages": [{"slug": "p", "title": "P", "score": 4.0, "content": "c"}]}
    with patch.object(agent, "_fetch_retrieve", AsyncMock(return_value=ok)):
        result = await agent.run("q?")
    assert result.cross_wiki_unlinked == []


@pytest.mark.asyncio
async def test_a_stopped_peer_is_offline_and_not_unlinked():
    agent = _agent()
    with patch.object(agent, "_fetch_retrieve", _peer_fails_with(ConnectionError("down"))):
        result = await agent.run("q?")
    assert result.cross_wiki_offline == ["target"]
    assert result.cross_wiki_unlinked == []
