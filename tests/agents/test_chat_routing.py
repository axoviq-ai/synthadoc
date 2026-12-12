# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which chat sentences start a re-ingest, and what a reader without the right is told."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from synthadoc.agents.action_agent import ActionAgent
from synthadoc.agents.query_agent import QueryAgent


@pytest.fixture
def wiki(tmp_path):
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "edvac-report.md").write_text(
        "---\ntitle: EDVAC\nsources:\n- file: raw_sources/public/vonneumann.txt\n---\nbody\n",
        encoding="utf-8")
    return tmp_path


def _agent(wiki, scopes=("read", "write", "operate")):
    orch = MagicMock()
    orch._cfg.chat.clarify_lookback = 5
    provider = AsyncMock()
    return ActionAgent(provider=provider, orchestrator=orch, wiki_root=wiki,
                       scopes=frozenset(scopes), show_server_paths=True), provider


@pytest.mark.parametrize("question", [
    'reingest page "edvac-report"', "re-ingest edvac-report", "Re-ingest [[edvac-report]]",
    "Please re-ingest the edvac-report page.", "can you reingest edvac-report",
    "re-ingest vonneumann.txt", "re-ingest the source vonneumann.txt",
])
def test_a_re_ingest_of_an_existing_page_is_recognised(wiki, question):
    agent, _ = _agent(wiki)
    assert agent.detect(question) is True
    assert agent._match_fast_path(question, None) == (None, "re-ingest the edvac-report page")


@pytest.mark.parametrize("question", [
    "How do I re-ingest with --force?", "re-ingest no-such-page", "re-ingest unknown.txt",
    "Why did the re-ingest of edvac-report fail?",
])
def test_other_sentences_about_re_ingesting_are_not_orders(wiki, question):
    agent, _ = _agent(wiki)
    assert agent._match_fast_path(question, None) is None


async def test_a_reader_is_refused_rather_than_answered(wiki):
    agent, provider = _agent(wiki, ("read",))
    events = [e async for e in agent.run_gen('reingest page "edvac-report"')]
    text = "".join(e["data"]["text"] for e in events if e["event"] == "token")
    assert text.startswith("**Not permitted.** Your role cannot run this action")
    assert provider.complete.await_count == 0


@pytest.mark.parametrize("question", [
    "What are the stale pages in my wiki?", "What are these stale pages?",
    "Which stale pages do I have?", "Show me the stale pages", "Archive a stale page",
])
def test_asking_about_stale_pages_does_not_start_a_re_ingest(wiki, question):
    agent, _ = _agent(wiki)
    assert agent._match_fast_path(question, None) is None
    assert agent.detect(question) is True            # still read as a request: report or archive


@pytest.mark.parametrize("question", [
    "Re-ingest stale pages", "re-ingest the stale pages", "fix the stale pages",
    "Please refresh all stale pages", "Can you update the stale pages?",
])
def test_orders_about_stale_pages_still_start_the_workflow(wiki, question):
    agent, _ = _agent(wiki)
    found = agent._match_fast_path(question, None)
    assert found is not None and found[0].NAME == "ingest-lint"


@pytest.mark.parametrize("scopes,said,not_said", [
    ({"read"}, "read-only", None),
    ({"read", "write"}, "may add sources", "read-only"),
    ({"read", "write", "operate"}, None, "role of the person"),
    (set(), None, "role of the person"),
])
def test_the_answering_model_is_told_what_the_asker_may_do(scopes, said, not_said):
    agent = QueryAgent(provider=AsyncMock(), store=MagicMock(), search=MagicMock(),
                       scopes=frozenset(scopes))
    system = agent._build_synthesis_system("How do I re-ingest?")
    if said:
        assert said in system
    if not_said:
        assert not_said not in system


def test_a_contributor_is_not_sent_to_an_operator_to_ingest_again():
    """``ingest <source> --force`` is an ingest, so a contributor may run it."""
    agent = QueryAgent(provider=AsyncMock(), store=MagicMock(), search=MagicMock(),
                       scopes=frozenset({"read", "write"}))
    note = agent._build_synthesis_system("How do I re-ingest?")
    assert "ingest <source> --force" in note
    assert "re-ingest, lint" not in note          # the old, blanket wording


def test_a_long_run_of_spaces_does_not_stall_the_re_ingest_check(wiki):
    """The pattern reads request text, so its time must not grow with the square of the length."""
    from time import perf_counter

    from synthadoc.agents.action_agent import reingest_page
    started = perf_counter()
    assert reingest_page("re-ingest x" + " " * 20_000 + "y", wiki) is None
    assert perf_counter() - started < 0.5


@pytest.mark.parametrize("question", ["re-ingest EDVAC-Report", "reingest page Edvac-report"])
def test_the_slug_comes_from_the_page_on_disk_not_from_the_message(wiki, question):
    """No file path is built out of request text: the name is compared with the pages there are."""
    from synthadoc.agents.action_agent import reingest_page
    assert reingest_page(question, wiki) == "edvac-report"
