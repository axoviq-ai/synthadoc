# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Synthadoc's own folders are never a source: ingest would publish them as wiki content."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from synthadoc.core.source_guard import is_protected_source
from synthadoc.integration.http_server import create_app


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "secret-home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home


def _file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("text")
    return path


def test_what_is_protected(tmp_path, home):
    wiki = tmp_path / "wiki-root"
    assert is_protected_source(_file(wiki / ".synthadoc" / "extracted" / "a.txt"), wiki)
    assert is_protected_source(_file(wiki / ".SYNTHADOC" / "b.md"), wiki)
    assert is_protected_source(wiki / "raw_sources" / ".." / ".synthadoc" / "a.txt", wiki)
    assert is_protected_source(_file(home / "auth" / "x" / "notes.txt"), wiki)
    assert is_protected_source(_file(tmp_path / "other" / ".synthadoc" / "c.txt"), wiki)
    assert not is_protected_source(_file(wiki / "raw_sources" / "a.txt"), wiki)
    assert not is_protected_source(_file(wiki / "synthadoc-notes.md"), wiki)
    assert not is_protected_source(_file(tmp_path / "elsewhere" / "d.txt"), wiki)


def test_a_wiki_that_lives_under_a_synthadoc_folder_still_ingests(tmp_path, home):
    in_home = home / "wikis" / "mine"
    under_state = tmp_path / ".synthadoc" / "wikis" / "other"
    for root in (in_home, under_state):
        assert not is_protected_source(_file(root / "raw_sources" / "a.txt"), root)
        assert is_protected_source(_file(root / ".synthadoc" / "a.txt"), root)


async def test_ingest_refuses_it_even_with_enforcement_off(tmp_wiki, home):
    from synthadoc.agents.ingest_agent import IngestAgent
    from synthadoc.agents.skill_agent import SkillAgent

    source = _file(tmp_wiki / ".synthadoc" / "extracted" / "a.txt")
    agent = IngestAgent.__new__(IngestAgent)          # only the source checks run
    agent._wiki_root, agent._allow_external_paths = tmp_wiki, True
    agent._skill_agent = SkillAgent()
    with pytest.raises(PermissionError) as err:
        await agent._run(str(source))
    assert str(tmp_wiki) not in str(err.value)


def test_analyse_refuses_it(tmp_wiki, home):
    _file(tmp_wiki / ".synthadoc" / "extracted" / "a.txt")
    no_llm = patch("synthadoc.providers.make_provider", return_value=MagicMock())
    with no_llm, TestClient(create_app(wiki_root=tmp_wiki)) as client:
        response = client.post("/analyse", json={"source": ".synthadoc/extracted/a.txt"})
    assert response.status_code == 403


def test_a_url_sourced_page_is_re_ingested_from_its_url(tmp_path, home):
    """Lint re-ingests from the recorded source, never from the copy under .synthadoc, so
    the guard does not get in the way."""
    from synthadoc.agents.skill_agent import SkillAgent
    from synthadoc.agents.workflows._tools import _resolve_source_path
    from synthadoc.storage.wiki import portable_source_path

    wiki = tmp_path / "wiki-root"
    url = "https://example.com/articles/turing.html"
    recorded = portable_source_path(url, wiki)
    again = _resolve_source_path(wiki, recorded)
    assert recorded == again == url
    assert SkillAgent().needs_path_resolution(again) is False     # no file check, no guard
