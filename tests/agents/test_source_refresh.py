# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Refreshing a changed URL replaces its old text, in a candidate, never live (issue #680)."""
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from synthadoc.agents.ingest_agent import IngestAgent
from synthadoc.config import IngestConfig
from synthadoc.core import pending_sources
from synthadoc.providers.base import CompletionResponse
from synthadoc.skills.base import ExtractedContent, SkillMeta
from synthadoc.storage.log import AuditDB, LogWriter
from synthadoc.storage.search import HybridSearch
from synthadoc.storage.wiki import SourceRef, WikiStorage

URL = "https://bank.example/rates/savings"
OLD = "FACT-OLD the rate is three percent. FACT-KEEP the account is free."
NEW = "FACT-NEW the rate is five percent. FACT-KEEP the account is free."


def _facts(text):
    return re.findall(r"FACT-[A-Z]+[^.]*\.", text)


def _reply(prompts, refresh_body=None, cut_off=False):
    async def reply(*args, **kwargs):
        prompt = "\n".join(m.content for m in (kwargs.get("messages") or args[0]))
        if "You are refreshing a wiki page" in prompt:
            prompts.append(prompt)
            new = prompt.split("NEW SOURCE")[1]
            kept = [f for f in _facts(prompt.split("NEW SOURCE")[0]) if "OTHER" in f]
            text = refresh_body if refresh_body is not None else \
                "# Savings\n\n" + " ".join(kept + _facts(new))
        elif "You maintain a knowledge wiki" in prompt:
            facts = " ".join(_facts(prompt))
            text = ('{"action":"create","target":"","new_slug":"savings","update_content":"",'
                    f'"page_content":"# Savings\\n\\n{facts}"}}')
        else:
            text = '{"entities":["Savings"],"tags":["rates"],"summary":"s","relevant":true}'
        return CompletionResponse(
            text=text, input_tokens=1, output_tokens=1,
            truncated=cut_off and "You are refreshing" in prompt)
    return reply


class Wiki:
    def __init__(self, root, cache, audit):
        self.root, self.cache, self.audit = root, cache, audit
        self.store = WikiStorage(root / "wiki")
        self.candidates = WikiStorage(root / "wiki" / "candidates")
        self.prompts = []

    async def ingest(self, text, url=URL, policy="off", refresh_body=None, cut_off=False, **kw):
        provider = AsyncMock()
        provider.complete.side_effect = _reply(self.prompts, refresh_body, cut_off)
        cfg = MagicMock()
        cfg.ingest = IngestConfig(staging_policy=policy)
        cfg.agents.llm_timeout_seconds = 0
        agent = IngestAgent(
            provider=provider, store=self.store,
            search=HybridSearch(self.store, self.root / ".synthadoc" / "embeddings.db"),
            log_writer=LogWriter(self.root / "wiki" / "log.md"), audit_db=self.audit,
            cache=self.cache, max_pages=15, wiki_root=self.root, cfg=cfg)
        agent._annotate_citations = AsyncMock(side_effect=lambda section, *a, **k: (section, []))
        content = ExtractedContent(text=text, source_path=url, metadata={})
        with patch.object(agent._skill_agent, "extract", return_value=content), \
             patch.object(agent._skill_agent, "detect_skill",
                          return_value=SkillMeta(name="url", description="URL skill")):
            return await agent.run(url, **kw)

    def text_file(self):
        return (self.root / ".synthadoc" / "extracted" / "rates-savings.txt").read_text("utf-8")


@pytest.fixture
async def wiki(tmp_wiki, cache):
    audit = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    await audit.init()
    return Wiki(tmp_wiki, cache, audit)


async def test_refresh_replaces_outdated_text_in_a_candidate(wiki):
    await wiki.ingest(OLD)
    live = wiki.store.read_page("savings").content

    result = await wiki.ingest(NEW, refresh=True)

    assert result.pages_staged == ["savings"]
    assert wiki.store.read_page("savings").content == live          # nothing published
    candidate = wiki.candidates.read_page("savings")
    assert "FACT-NEW" in candidate.content and "FACT-OLD" not in candidate.content
    assert any("fact-old" in s for s in result.removed_sentences["savings"])
    assert "FACT-OLD" not in wiki.prompts[0]                        # one source: a rebuild


async def test_the_live_pages_source_text_waits_for_approval(wiki):
    await wiki.ingest(OLD)
    await wiki.ingest(NEW, refresh=True)
    assert wiki.text_file() == OLD

    pending_sources.apply(wiki.root, "savings")
    assert wiki.text_file() == NEW


async def test_unchanged_content_is_skipped(wiki):
    await wiki.ingest(OLD)
    result = await wiki.ingest(OLD.replace(" FACT", "\n\n  FACT"), refresh=True)
    assert result.skipped and result.skip_reason == "unchanged"
    assert wiki.candidates.read_page("savings") is None


async def test_a_discarded_refresh_is_offered_again(wiki):
    await wiki.ingest(OLD)
    await wiki.ingest(NEW, refresh=True)
    (wiki.root / "wiki" / "candidates" / "savings.md").unlink()
    pending_sources.drop(wiki.root, "savings")

    assert (await wiki.ingest(NEW, refresh=True)).pages_staged == ["savings"]


async def test_a_second_refresh_builds_on_the_waiting_candidate(wiki):
    await wiki.ingest(OLD)
    await wiki.ingest(NEW, refresh=True)
    assert (await wiki.ingest(NEW, refresh=True)).skipped


async def test_a_shared_page_is_revised_and_keeps_the_other_source(wiki):
    await wiki.ingest(OLD)
    page = wiki.store.read_page("savings")
    page.content += "\n\nFACT-OTHER branches open on Saturday."
    page.sources.append(SourceRef(file="https://other.example/hours", hash="h", size=1,
                                  ingested="2026-01-01"))
    wiki.store.write_page("savings", page)

    await wiki.ingest(NEW, refresh=True)

    candidate = wiki.candidates.read_page("savings")
    assert "FACT-OTHER" in candidate.content and "FACT-OLD" not in candidate.content
    assert "FACT-OLD" in wiki.prompts[0]                            # the model saw the page
    assert len(candidate.sources) == 2


async def test_a_new_url_is_ingested_but_staged_even_with_staging_off(wiki):
    result = await wiki.ingest(NEW, refresh=True)
    assert result.pages_staged == ["savings"]
    assert not wiki.store.page_exists("savings")


async def test_an_empty_model_reply_stages_nothing(wiki):
    await wiki.ingest(OLD)
    with pytest.raises(ValueError):
        await wiki.ingest(NEW, refresh=True, refresh_body="  ")
    assert wiki.candidates.read_page("savings") is None
    assert wiki.text_file() == OLD


async def test_an_archived_page_is_left_alone(wiki):
    await wiki.ingest(OLD)
    page = wiki.store.read_page("savings")
    page.status = "archived"
    wiki.store.write_page("savings", page)

    result = await wiki.ingest(NEW, refresh=True)

    assert result.skipped and wiki.candidates.read_page("savings") is None


async def test_a_cut_off_reply_stages_nothing(wiki):
    await wiki.ingest(OLD)
    with pytest.raises(ValueError, match="cut off"):
        await wiki.ingest(NEW, refresh=True, cut_off=True)
    assert wiki.candidates.read_page("savings") is None


@pytest.mark.parametrize("heading", ["## Related", "## Related Topics"])
async def test_a_rebuild_keeps_the_related_section(wiki, heading):
    await wiki.ingest(OLD)
    page = wiki.store.read_page("savings")
    page.content += f"\n\n{heading}\n\n- [[fees]]\n\n## History\n\nFACT-GONE old history."
    wiki.store.write_page("savings", page)

    await wiki.ingest(NEW, refresh=True)

    content = wiki.candidates.read_page("savings").content
    assert content.rstrip().endswith(f"{heading}\n\n- [[fees]]")
    assert "FACT-GONE" not in content
