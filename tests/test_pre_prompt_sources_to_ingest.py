# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""_build_pre_prompt offers an ingest prompt when an answer says sources are still to be ingested."""
import pytest
from synthadoc.agents.query_agent import _build_pre_prompt

_PROMPT = "Ingest the missing source: "


@pytest.mark.parametrize("answer", [
    "The Turing biography is not yet ingested.",
    "Two of the cited papers are still to be ingested.",
    "Sources to add: the 2019 survey.",
    "This page needs to be ingested before it can be answered.",
])
def test_sources_to_ingest_phrases_offer_ingest_prompt(answer):
    assert _build_pre_prompt(answer) == _PROMPT


@pytest.mark.parametrize("answer", [
    "Everything has been ingested.",
    "All sources are already ingested; nothing to be ingested.",
    "The ingest completed with no issues.",
])
def test_no_pending_sources_gives_no_prompt(answer):
    assert _build_pre_prompt(answer) is None


def test_contradicted_pages_keep_priority_over_sources_to_ingest():
    answer = "2 contradicted pages found.\nAlso not yet ingested: paper."
    assert "contradicted" in _build_pre_prompt(answer)
