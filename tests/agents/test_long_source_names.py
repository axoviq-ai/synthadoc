# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""A long URL's saved text has a shortened name. Ingest, lint and the resolver must agree on it."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from synthadoc.agents.ingest_agent import _url_sidecar_name
from synthadoc.agents.lint_agent import _check_page_citations, _citation_source_names
from synthadoc.core.source_names import url_digest, with_url_suffix
from synthadoc.storage.wiki import SourceRef, WikiPage

_PARENT = "settlement-account-policies-for-payments-canada-payment-systems"
LYNX = (f"https://bank.example/a/{_PARENT}/"
        "settlement-account-access-policy-lynx-automated-clearing-settlement-system/")
RTR = f"https://bank.example/a/{_PARENT}/settlement-account-access-policy-real-time-rail/"
LYNX_FULL = f"{_PARENT}-settlement-account-access-policy-lynx-automated-clearing-settlement-system"
RTR_FULL = f"{_PARENT}-settlement-account-access-policy-real-time-rail"


def _page(url, cited):
    return WikiPage(title="T", tags=[], content=f"Claim.^[{cited}:1-2]", status="active",
                    confidence="medium",
                    sources=[SourceRef(file=url, hash="x", size=1, ingested="2026-01-01")])


def _saved(extracted, url, name):
    (extracted / f"{name}.txt").write_text("a\nb\nc\n", encoding="utf-8")
    (extracted / f"{name.rsplit('-', 1)[0] if name.endswith(url_digest(url)[:8]) else name}.owner"
     ).write_text(url_digest(url), encoding="utf-8")


def test_the_name_ingest_saved_is_accepted(tmp_path):
    short = _url_sidecar_name(LYNX)
    assert len(short) == 80 and short in _citation_source_names(LYNX)
    assert _check_page_citations("t", _page(LYNX, short), tmp_path) == []


def test_no_accepted_name_is_longer_than_a_saved_one():
    assert max(map(len, _citation_source_names(LYNX))) <= 80 + len("-12345678")


def test_a_run_of_odd_characters_is_named_as_ingest_names_it():
    url = "https://bank.example/wiki/Rate_(finance)"
    assert _url_sidecar_name(url) in _citation_source_names(url)


@pytest.mark.parametrize("cited", [LYNX_FULL, with_url_suffix(LYNX_FULL, LYNX)])
def test_a_full_length_name_is_broken_and_points_back_to_the_saved_one(tmp_path, cited):
    short = _url_sidecar_name(LYNX)
    _saved(tmp_path, LYNX, short)
    issue, = _check_page_citations("t", _page(LYNX, cited), tmp_path)
    assert issue["reason"] == "broken_ref"
    assert issue["suggested_citation"] == f"^[{short}:1-2]"


def test_the_suggestion_is_the_file_this_url_owns(tmp_path):
    """Both URLs shorten to one name; the second one's text is saved under a suffix."""
    assert _url_sidecar_name(LYNX) == _url_sidecar_name(RTR)
    short = _url_sidecar_name(LYNX)
    _saved(tmp_path, LYNX, short)
    (tmp_path / f"{with_url_suffix(short, RTR)}.txt").write_text("a\nb\nc\n", encoding="utf-8")
    issue, = _check_page_citations("t", _page(RTR, with_url_suffix(RTR_FULL, RTR)), tmp_path)
    assert issue["suggested_citation"] == f"^[{with_url_suffix(short, RTR)}:1-2]"


@pytest.mark.asyncio
async def test_the_resolver_uses_the_suggestion_instead_of_removing():
    from synthadoc.agents.workflows import broken_citation_resolver as module

    issue = {"citation": f"^[{LYNX_FULL}:1-2]", "reason": "broken_ref",
             "suggested_citation": "^[saved:1-2]"}
    scan = {"pages": [{"slug": "p", "issues": [issue], "page_sources": []}], "total_issues": 1}
    confirm = AsyncMock(return_value={"confirmed": False})
    ctx = MagicMock()
    with patch.object(module, "tool_find_broken_citations", AsyncMock(return_value=scan)), \
         patch.object(module, "tool_confirm", confirm):
        async for _ in module.BrokenCitationResolverWorkflow().run_for_cli_provider(ctx, "", None):
            pass
    assert f"{issue['citation']}  → ^[saved:1-2]" in confirm.await_args.args[1]


def test_the_model_path_is_told_to_use_the_suggestion():
    from synthadoc.agents.workflows.broken_citation_resolver import _SYSTEM_PROMPT
    assert "suggested_citation" in _SYSTEM_PROMPT


def test_the_list_the_resolver_reads_keeps_the_suggestion(tmp_path):
    from synthadoc.agents.lint_agent import find_broken_citation_refs
    from synthadoc.storage.wiki import WikiStorage

    store = WikiStorage(tmp_path / "wiki")
    store.write_page("p", _page(LYNX, LYNX_FULL))
    issue, = find_broken_citation_refs(store, tmp_path)["p"]
    assert issue["suggested_citation"] == f"^[{_url_sidecar_name(LYNX)}:1-2]"
