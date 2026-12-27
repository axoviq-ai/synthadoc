# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Two URLs with the same last path segments must not share one source text file."""
from unittest.mock import AsyncMock, patch

from synthadoc.agents.ingest_agent import IngestAgent
from synthadoc.agents.lint_agent import find_broken_citation_refs
from synthadoc.providers.base import CompletionResponse
from synthadoc.skills.base import ExtractedContent, SkillMeta
from synthadoc.storage.log import AuditDB, LogWriter
from synthadoc.storage.search import HybridSearch
from synthadoc.storage.wiki import SourceRef, WikiPage, WikiStorage

BANK = "https://bank.example/rates/savings"
INVEST = "https://invest.example/rates/savings"


async def _agent(tmp_wiki, cache):
    """An agent that creates one page per URL and cites whatever name it is given."""
    async def reply(*args, **kwargs):
        prompt = " ".join(m.content for m in (kwargs.get("messages") or args[0]))
        if "You maintain a knowledge wiki" in prompt:
            slug = "invest" if "INVEST-TEXT" in prompt else "bank"
            text = f'{{"action":"create","target":"","new_slug":"{slug}","update_content":""}}'
        else:
            text = '{"entities":["Rates"],"tags":["rates"],"summary":"s","relevant":true}'
        return CompletionResponse(text=text, input_tokens=1, output_tokens=1)

    provider = AsyncMock()
    provider.complete.side_effect = reply
    store = WikiStorage(tmp_wiki / "wiki")
    audit = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    await audit.init()
    agent = IngestAgent(provider=provider, store=store,
                        search=HybridSearch(store, tmp_wiki / ".synthadoc" / "embeddings.db"),
                        log_writer=LogWriter(tmp_wiki / "wiki" / "log.md"), audit_db=audit,
                        cache=cache, max_pages=15, wiki_root=tmp_wiki)
    agent._annotate_citations = AsyncMock(
        side_effect=lambda section, text, name, **kw: (f"{section}\n\nCited.^[{name}:1-1]", []))
    return agent, store


async def _ingest(agent, url, text, **kw):
    content = ExtractedContent(text=text, source_path=url, metadata={})
    with patch.object(agent._skill_agent, "extract", return_value=content), \
         patch.object(agent._skill_agent, "detect_skill",
                      return_value=SkillMeta(name="url", description="URL skill")):
        return await agent.run(url, **kw)


def _texts(tmp_wiki):
    folder = tmp_wiki / ".synthadoc" / "extracted"
    return {p.name: p.read_text(encoding="utf-8") for p in folder.glob("*.txt")}


async def test_two_sites_with_the_same_path_keep_both_texts(tmp_wiki, cache):
    agent, store = await _agent(tmp_wiki, cache)
    await _ingest(agent, BANK, "BANK-TEXT is here.")
    await _ingest(agent, INVEST, "INVEST-TEXT is here.")

    texts = _texts(tmp_wiki)
    assert texts["rates-savings.txt"] == "BANK-TEXT is here."
    assert sorted(texts.values()) == ["BANK-TEXT is here.", "INVEST-TEXT is here."]
    assert find_broken_citation_refs(store, tmp_wiki / ".synthadoc" / "extracted") == {}


async def test_a_url_keeps_its_name_when_ingested_again(tmp_wiki, cache):
    agent, _ = await _agent(tmp_wiki, cache)
    await _ingest(agent, BANK, "BANK-TEXT one.")
    await _ingest(agent, INVEST, "INVEST-TEXT one.")
    await _ingest(agent, BANK, "BANK-TEXT two.", force=True)
    await _ingest(agent, INVEST, "INVEST-TEXT two.", force=True)

    assert sorted(_texts(tmp_wiki).values()) == ["BANK-TEXT two.", "INVEST-TEXT two."]


async def test_a_text_file_from_an_earlier_version_is_not_taken_over(tmp_wiki, cache):
    agent, store = await _agent(tmp_wiki, cache)
    folder = tmp_wiki / ".synthadoc" / "extracted"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rates-savings.txt").write_text("BANK-TEXT from before.", encoding="utf-8")
    store.write_page("bank", WikiPage(
        title="Bank", tags=[], content="# Bank", status="active", confidence="high",
        created="2026-01-01",
        sources=[SourceRef(file=BANK, hash="h", size=1, ingested="2026-01-01")]))

    await _ingest(agent, INVEST, "INVEST-TEXT new.")

    assert _texts(tmp_wiki)["rates-savings.txt"] == "BANK-TEXT from before."
    assert "INVEST-TEXT new." in _texts(tmp_wiki).values()


async def test_names_with_an_extension_stay_separate(tmp_wiki, cache):
    agent, store = await _agent(tmp_wiki, cache)
    await _ingest(agent, "https://bank.example/rates/page.html", "BANK-TEXT html.")
    await _ingest(agent, "https://invest.example/rates/page.html", "INVEST-TEXT html.")

    assert sorted(_texts(tmp_wiki).values()) == ["BANK-TEXT html.", "INVEST-TEXT html."]
    assert find_broken_citation_refs(store, tmp_wiki / ".synthadoc" / "extracted") == {}
