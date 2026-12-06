# tests/test_export.py
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
import pytest
from pathlib import Path
from synthadoc.storage.wiki import WikiStorage, WikiPage, SourceRef, LifecycleState
from synthadoc.core.export import ExportAgent, ExportOptions


def _make_store(tmp_path: Path) -> WikiStorage:
    store = WikiStorage(tmp_path / "wiki")
    return store


def _write_page(store, slug, title, status, content="", contradiction_note=None, tags=None):
    page = WikiPage(
        title=title, tags=tags or [], content=content, status=status,
        confidence="high", sources=[], created="2026-05-26T00:00:00",
        orphan=False, contradiction_note=contradiction_note,
    )
    store.write_page(slug, page)


def _agent(tmp_path, store):
    return ExportAgent(
        store=store,
        wiki_root=tmp_path,
        wiki_name="test-wiki",
        audit_db_path=tmp_path / ".synthadoc" / "audit.db",
        routing_path=tmp_path / "ROUTING.md",
    )


@pytest.mark.asyncio
async def test_llms_txt_active_in_pages_section(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "ada-lovelace", "Ada Lovelace", LifecycleState.ACTIVE, "First programmer.")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms.txt"))
    assert "## Pages" in result
    assert "[Ada Lovelace](ada-lovelace)" in result


@pytest.mark.asyncio
async def test_llms_txt_contradicted_in_needs_review(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "eniac", "ENIAC", LifecycleState.CONTRADICTED,
                contradiction_note="disputed claim about first computer")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms.txt"))
    assert "## Needs Review" in result
    assert "[ENIAC](eniac)" in result
    assert "contradicted" in result


@pytest.mark.asyncio
async def test_llms_txt_stale_in_needs_review(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "vacuum-tubes", "Vacuum Tubes", LifecycleState.STALE)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms.txt"))
    assert "## Needs Review" in result
    assert "stale" in result


@pytest.mark.asyncio
async def test_llms_txt_archived_omitted(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "old-page", "Old Page", LifecycleState.ARCHIVED)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms.txt"))
    assert "old-page" not in result


@pytest.mark.asyncio
async def test_llms_txt_status_active_filter_omits_review_section(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "ada-lovelace", "Ada Lovelace", LifecycleState.ACTIVE, "First programmer.")
    _write_page(store, "eniac", "ENIAC", LifecycleState.CONTRADICTED)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms.txt", status_filter="active"))
    assert "## Pages" in result
    assert "[Ada Lovelace]" in result
    assert "## Needs Review" not in result
    assert "eniac" not in result


@pytest.mark.asyncio
async def test_llms_full_txt_contains_page_content(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE,
                content="Babbage designed the Difference Engine.^[babbage.txt:1-12]")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms-full.txt"))
    assert "# Charles Babbage" in result
    assert "Babbage designed the Difference Engine.^[babbage.txt:1-12]" in result


@pytest.mark.asyncio
async def test_llms_full_txt_includes_tags_when_present(tmp_path):
    """llms-full.txt includes Tags line when a page has tags (export.py line 157)."""
    store = _make_store(tmp_path)
    _write_page(store, "turing", "Alan Turing", LifecycleState.ACTIVE,
                content="Father of computer science.", tags=["pioneer", "cryptography"])
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms-full.txt"))
    assert "Tags: pioneer, cryptography" in result


@pytest.mark.asyncio
async def test_llms_full_txt_has_header_with_count(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "p1", "Page One", LifecycleState.ACTIVE)
    _write_page(store, "p2", "Page Two", LifecycleState.ACTIVE)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms-full.txt"))
    assert "2 active" in result


@pytest.mark.asyncio
async def test_export_skips_scaffold_slugs(tmp_path):
    """Slugs in _SKIP_SLUGS (index, log, etc.) must be excluded from export output."""
    store = _make_store(tmp_path)
    _write_page(store, "index", "Index", LifecycleState.ACTIVE, "Index content")
    _write_page(store, "real-page", "Real Page", LifecycleState.ACTIVE, "Actual content")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms.txt"))
    assert "[Real Page]" in result
    assert "[Index](" not in result


@pytest.mark.asyncio
async def test_empty_wiki_llms_txt(tmp_path):
    store = _make_store(tmp_path)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms.txt"))
    assert "# test-wiki" in result


@pytest.mark.asyncio
async def test_empty_wiki_llms_full_txt(tmp_path):
    store = _make_store(tmp_path)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="llms-full.txt"))
    assert "# test-wiki" in result


@pytest.mark.asyncio
async def test_graphml_has_node_for_each_page(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE)
    _write_page(store, "lovelace", "Ada Lovelace", LifecycleState.ACTIVE)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="graphml"))
    assert 'id="babbage"' in result
    assert 'id="lovelace"' in result


@pytest.mark.asyncio
async def test_graphml_node_has_status_attribute(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="graphml"))
    assert "active" in result


@pytest.mark.asyncio
async def test_graphml_node_has_label_key(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="graphml"))
    assert 'attr.name="label"' in result
    assert "Charles Babbage" in result
    # yEd NodeLabel for native label display in yEd
    assert "NodeLabel" in result
    assert 'yfiles.type="nodegraphics"' in result


@pytest.mark.asyncio
async def test_graphml_wikilink_edge_has_wikilink_type(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE,
                content="See also [[lovelace]].")
    _write_page(store, "lovelace", "Ada Lovelace", LifecycleState.ACTIVE)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="graphml"))
    assert 'source="babbage"' in result
    assert 'target="lovelace"' in result
    assert "wikilink" in result


@pytest.mark.asyncio
async def test_graphml_routing_branch_on_node(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE)
    routing_path = tmp_path / "ROUTING.md"
    routing_path.write_text("## Pioneers\n- [[babbage]]\n", encoding="utf-8")
    agent = ExportAgent(
        store=store, wiki_root=tmp_path, wiki_name="test-wiki",
        audit_db_path=tmp_path / ".synthadoc" / "audit.db",
        routing_path=routing_path,
    )
    result = await agent.run(ExportOptions(format="graphml"))
    assert "Pioneers" in result


@pytest.mark.asyncio
async def test_graphml_no_self_links(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE,
                content="[[babbage]] is a self-link.")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="graphml"))
    assert 'source="babbage" target="babbage"' not in result


@pytest.mark.asyncio
async def test_graphml_empty_wiki(tmp_path):
    store = _make_store(tmp_path)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="graphml"))
    assert '<?xml version="1.0"' in result
    assert "<graphml" in result


@pytest.mark.asyncio
async def test_json_has_all_six_differentiators(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE,
                content="Babbage designed the Difference Engine.")
    agent = _agent(tmp_path, store)
    import json
    result = json.loads(await agent.run(ExportOptions(format="json")))
    page = result["pages"][0]
    assert "claims" in page                         # differentiator 1
    assert "lifecycle_history" in page              # differentiator 2
    assert "total_compilation_cost_usd" in result   # differentiator 3
    assert "routing" in result                      # differentiator 4
    assert result["wiki"] == "test-wiki"
    assert "exported_at" in result


@pytest.mark.asyncio
async def test_json_status_filter(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "active-page", "Active", LifecycleState.ACTIVE)
    _write_page(store, "stale-page", "Stale", LifecycleState.STALE)
    agent = _agent(tmp_path, store)
    import json
    result = json.loads(await agent.run(ExportOptions(format="json", status_filter="active")))
    slugs = [p["slug"] for p in result["pages"]]
    assert "active-page" in slugs
    assert "stale-page" not in slugs


@pytest.mark.asyncio
async def test_json_page_has_correct_fields(tmp_path):
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE,
                content="Content.", tags=["pioneer"])
    agent = _agent(tmp_path, store)
    import json
    result = json.loads(await agent.run(ExportOptions(format="json")))
    page = result["pages"][0]
    assert page["slug"] == "babbage"
    assert page["title"] == "Charles Babbage"
    assert page["status"] == "active"
    assert page["tags"] == ["pioneer"]
    assert "content" in page
    assert "sources" in page
    assert "lint_warnings" in page
    assert page["ingest_cost_usd"] == 0.0
    assert page["ingest_tokens"] == 0


@pytest.mark.asyncio
async def test_json_empty_wiki(tmp_path):
    store = _make_store(tmp_path)
    agent = _agent(tmp_path, store)
    import json
    result = json.loads(await agent.run(ExportOptions(format="json")))
    assert result["page_count"] == 0
    assert result["pages"] == []


@pytest.mark.asyncio
async def test_json_unknown_format_raises(tmp_path):
    store = _make_store(tmp_path)
    agent = _agent(tmp_path, store)
    with pytest.raises(ValueError, match="Unknown format"):
        await agent.run(ExportOptions(format="bogus"))


@pytest.mark.asyncio
async def test_json_date_object_created_serializes(tmp_path):
    """yaml.safe_load converts bare YAML dates to datetime.date — must not blow up json.dumps."""
    import datetime, json
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Date Page", tags=[], content="", status=LifecycleState.ACTIVE,
        confidence="high", sources=[], created=datetime.date(2026, 5, 26),
        orphan=False,
    )
    store.write_page("date-page", page)
    agent = _agent(tmp_path, store)
    result = json.loads(await agent.run(ExportOptions(format="json")))
    assert result["pages"][0]["created"] == "2026-05-26"


@pytest.mark.asyncio
async def test_json_page_ingest_cost_aggregates_from_audit_db(tmp_path):
    from synthadoc.storage.log import AuditDB
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE)
    _write_page(store, "lovelace", "Ada Lovelace", LifecycleState.ACTIVE)
    audit_path = tmp_path / ".synthadoc" / "audit.db"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit = AuditDB(audit_path)
    await audit.init()
    # Two source files contributed to babbage, one to lovelace
    await audit.record_ingest("h1", 100, "src1.txt", "babbage", tokens=200, cost_usd=0.001)
    await audit.record_ingest("h2", 200, "src2.txt", "babbage", tokens=300, cost_usd=0.002)
    await audit.record_ingest("h3", 150, "src3.txt", "lovelace", tokens=100, cost_usd=0.0005)
    agent = ExportAgent(
        store=store, wiki_root=tmp_path, wiki_name="test-wiki",
        audit_db_path=audit_path,
        routing_path=tmp_path / "ROUTING.md",
    )
    import json
    result = json.loads(await agent.run(ExportOptions(format="json")))
    pages_by_slug = {p["slug"]: p for p in result["pages"]}
    assert pages_by_slug["babbage"]["ingest_tokens"] == 500
    assert abs(pages_by_slug["babbage"]["ingest_cost_usd"] - 0.003) < 1e-9
    assert pages_by_slug["lovelace"]["ingest_tokens"] == 100
    assert abs(pages_by_slug["lovelace"]["ingest_cost_usd"] - 0.0005) < 1e-9


@pytest.mark.asyncio
async def test_graphml_citation_count_from_audit_db(tmp_path):
    from synthadoc.storage.log import AuditDB
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE)
    _write_page(store, "lovelace", "Ada Lovelace", LifecycleState.ACTIVE)
    audit_path = tmp_path / ".synthadoc" / "audit.db"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit = AuditDB(audit_path)
    await audit.init()
    await audit.record_claim_citations("babbage", [
        {"source_file": "src.txt", "line_start": 1, "line_end": 5, "claim_excerpt": "claim 1"},
        {"source_file": "src.txt", "line_start": 6, "line_end": 10, "claim_excerpt": "claim 2"},
        {"source_file": "src.txt", "line_start": 11, "line_end": 15, "claim_excerpt": "claim 3"},
    ])
    agent = ExportAgent(
        store=store, wiki_root=tmp_path, wiki_name="test-wiki",
        audit_db_path=audit_path,
        routing_path=tmp_path / "ROUTING.md",
    )
    result = await agent.run(ExportOptions(format="graphml"))
    # babbage has 3 citations, lovelace has 0
    assert ">3<" in result or "<data key=\"citation_count\">3</data>" in result
    assert "<data key=\"citation_count\">0</data>" in result


@pytest.mark.asyncio
async def test_json_date_object_ingested_serializes(tmp_path):
    """yaml.safe_load coerces bare YAML dates to datetime.date — SourceRef.ingested must not blow up json.dumps."""
    import datetime, json
    from synthadoc.storage.wiki import SourceRef
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Source Page", tags=[], content="", status=LifecycleState.ACTIVE,
        confidence="high",
        sources=[SourceRef(file="doc.pdf", hash="abc", size=100, ingested=datetime.date(2026, 5, 26))],
        orphan=False,
    )
    store.write_page("source-page", page)
    agent = _agent(tmp_path, store)
    result = json.loads(await agent.run(ExportOptions(format="json")))
    assert result["pages"][0]["sources"][0]["ingested"] == "2026-05-26"


# ── OKF export tests ───────────────────────────────────────────────────────────

def _write_okf_page(store, slug, title, status, content="", type_=None,
                    resource=None, tags=None, created="2026-05-26", updated=None):
    page = WikiPage(
        title=title, tags=tags or [], content=content, status=status,
        confidence="high", sources=[], created=created, updated=updated,
        orphan=False, type=type_, resource=resource,
    )
    store.write_page(slug, page)


import re as _re_export_test

_FM_SEP = _re_export_test.compile(r"^---\s*$", _re_export_test.MULTILINE)


def _parse_frontmatter(text: str) -> dict:
    import yaml
    if text.startswith("---"):
        parts = _FM_SEP.split(text, 2)
        if len(parts) >= 3:
            return yaml.safe_load(parts[1]) or {}
    return {}


@pytest.mark.asyncio
async def test_okf_export_returns_dict(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Father of computer science.", type_="person")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    assert isinstance(result, dict)
    assert "index.md" in result
    assert "wiki/alan-turing.md" in result


@pytest.mark.asyncio
async def test_okf_concept_file_has_required_type_field(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Father of computer science.", type_="person")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    # "person" maps to OKF canonical type "reference"
    assert fm["type"] == "reference"


@pytest.mark.asyncio
async def test_okf_type_defaults_to_article_when_none(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "old-page", "Old Page", LifecycleState.ACTIVE,
                    content="Some content.", type_=None)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/old-page.md"])
    # None type falls back to OKF canonical type "article"
    assert fm["type"] == "article"


@pytest.mark.asyncio
async def test_okf_description_derived_from_first_sentence(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Father of computer science. Much more detail here.", type_="person")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert fm["description"] == "Father of computer science."


@pytest.mark.asyncio
async def test_okf_resource_omitted_when_none(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "local-page", "Local Page", LifecycleState.ACTIVE,
                    content="Content.", type_="concept", resource=None)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/local-page.md"])
    assert "resource" not in fm


@pytest.mark.asyncio
async def test_okf_resource_present_for_url_source(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "web-page", "Web Page", LifecycleState.ACTIVE,
                    content="Content.", type_="concept",
                    resource="https://example.com/article")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/web-page.md"])
    assert fm["resource"] == "https://example.com/article"


@pytest.mark.asyncio
async def test_okf_tags_emitted_as_yaml_list(tmp_path):
    """OKF spec requires tags to be a YAML list of short strings, not a comma-joined string."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Content.", type_="person",
                    tags=["mathematics", "computation"])
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert fm["tags"] == ["mathematics", "computation"]


@pytest.mark.asyncio
async def test_okf_single_tag_emitted_as_list(tmp_path):
    """A single tag must still be a YAML list, not a bare scalar string."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Content.", type_="person",
                    tags=["pioneer"])
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert fm["tags"] == ["pioneer"]
    assert isinstance(fm["tags"], list)


@pytest.mark.asyncio
async def test_okf_tags_omitted_when_empty(tmp_path):
    """No tags key must appear in frontmatter when the page has no tags."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Content.", type_="person", tags=[])
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert "tags" not in fm


@pytest.mark.asyncio
async def test_okf_generated_uses_updated_when_present(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Content.", type_="person",
                    created="2026-01-01", updated="2026-05-15")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert fm["generated"]["at"] == "2026-05-15T00:00:00Z"
    assert "timestamp" not in fm


@pytest.mark.asyncio
async def test_okf_generated_falls_back_to_created(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Content.", type_="person",
                    created="2026-01-01", updated=None)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert fm["generated"]["at"] == "2026-01-01T00:00:00Z"
    assert "timestamp" not in fm


@pytest.mark.asyncio
async def test_okf_wikilinks_rewritten_to_relative_paths(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="See [[grace-hopper]] for more.", type_="person")
    _write_okf_page(store, "grace-hopper", "Grace Hopper", LifecycleState.ACTIVE,
                    content="Compiler pioneer.", type_="person")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    body = _FM_SEP.split(result["wiki/alan-turing.md"], 2)[2]
    assert "[[grace-hopper]]" not in body
    assert "[Grace Hopper](grace-hopper.md)" in body


@pytest.mark.asyncio
async def test_okf_index_groups_pages_by_type(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Mathematician.", type_="person")
    _write_okf_page(store, "eniac", "ENIAC", LifecycleState.ACTIVE,
                    content="First computer.", type_="technology")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    index = result["index.md"]
    # both "person" and "technology" map to OKF canonical type "reference"
    assert "## reference" in index
    assert "## person" not in index
    assert "## technology" not in index
    assert "[Alan Turing](wiki/alan-turing.md)" in index
    assert "[ENIAC](wiki/eniac.md)" in index


@pytest.mark.asyncio
async def test_okf_archived_pages_excluded_by_default(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "old-page", "Old Page", LifecycleState.ARCHIVED,
                    content="Retired.", type_="concept")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    assert "wiki/old-page.md" not in result


@pytest.mark.asyncio
async def test_okf_draft_excluded_by_default(tmp_path):
    """Draft pages must not appear in OKF bundle by default — unverified content."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "draft-page", "Draft Page", LifecycleState.DRAFT,
                    content="Unverified.", type_="concept")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    assert "wiki/draft-page.md" not in result


@pytest.mark.asyncio
async def test_okf_stale_excluded_by_default(tmp_path):
    """Stale pages must not appear in OKF bundle by default — source has changed."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "stale-page", "Stale Page", LifecycleState.STALE,
                    content="Outdated.", type_="concept")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    assert "wiki/stale-page.md" not in result


@pytest.mark.asyncio
async def test_okf_contradicted_included_by_default(tmp_path):
    """Contradicted pages must appear in OKF bundle.
    OKF v0.2 maps contradicted → status: draft; the original state is in synthadoc_lifecycle."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "conflict-page", "Conflict Page", LifecycleState.CONTRADICTED,
                    content="Conflicting claim.", type_="concept")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    assert "wiki/conflict-page.md" in result
    fm = _parse_frontmatter(result["wiki/conflict-page.md"])
    assert fm["status"] == "draft"
    assert fm["synthadoc_lifecycle"] == "contradicted"


@pytest.mark.asyncio
async def test_okf_contradiction_note_appended_to_body(tmp_path):
    """contradiction_note must be appended to body as a blockquote warning."""
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Conflict Page", tags=[], content="Original claim.",
        status=LifecycleState.CONTRADICTED, confidence="low", sources=[],
        created="2026-05-26", orphan=False, type="concept",
        contradiction_note="Source B says the opposite.",
    )
    store.write_page("conflict-page", page)
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    body = _FM_SEP.split(result["wiki/conflict-page.md"], 2)[2]
    assert "Source B says the opposite." in body
    assert "> **Contradiction:**" in body


@pytest.mark.asyncio
async def test_okf_wikilinks_in_contradiction_note_are_rewritten(tmp_path):
    """Wikilinks inside contradiction_note must be rewritten — the note is appended
    after the main body rewrite, so it needs its own rewrite pass."""
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Conflict Page", tags=[], content="Original claim.",
        status=LifecycleState.CONTRADICTED, confidence="low", sources=[],
        created="2026-05-26", orphan=False, type="concept",
        contradiction_note="See [[other-page]] for the corrected claim.",
    )
    store.write_page("conflict-page", page)
    _write_okf_page(store, "other-page", "Other Page", LifecycleState.ACTIVE,
                    content="Correct claim.")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    body = _FM_SEP.split(result["wiki/conflict-page.md"], 2)[2]
    assert "[[other-page]]" not in body, "wikilink in contradiction_note was not rewritten"
    assert "[Other Page](other-page.md)" in body


@pytest.mark.asyncio
async def test_okf_archived_pages_included_with_status_filter(tmp_path):
    store = _make_store(tmp_path)
    _write_okf_page(store, "old-page", "Old Page", LifecycleState.ARCHIVED,
                    content="Retired.", type_="concept")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf", status_filter="archived"))
    assert "wiki/old-page.md" in result


@pytest.mark.asyncio
async def test_okf_pages_count_excludes_system_and_non_eligible_pages(tmp_path):
    """pages in the result dict equals exactly the wiki/ keys written.

    System pages (index, dashboard, …) are skipped unconditionally.
    Archived pages are excluded from the default OKF filter (active+contradicted).
    The result dict must contain only the two eligible wiki pages plus index.md
    and log.md, so sum(1 for k in result if k.startswith('wiki/')) == 2.
    """
    from synthadoc.storage.wiki import SYSTEM_PAGE_SLUGS
    store = _make_store(tmp_path)
    # two active pages — should appear in the bundle
    _write_okf_page(store, "page-a", "Page A", LifecycleState.ACTIVE,
                    content="Content A.", type_="concept")
    _write_okf_page(store, "page-b", "Page B", LifecycleState.ACTIVE,
                    content="Content B.", type_="concept")
    # one archived page — excluded by the OKF default filter
    _write_okf_page(store, "retired", "Retired", LifecycleState.ARCHIVED,
                    content="Old content.", type_="concept")
    # one system-slug page — excluded by SYSTEM_PAGE_SLUGS regardless of status
    system_slug = next(iter(SYSTEM_PAGE_SLUGS))
    _write_okf_page(store, system_slug, system_slug.title(), LifecycleState.ACTIVE,
                    content="System page.", type_="concept")

    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))

    wiki_keys = [k for k in result if k.startswith("wiki/")]
    assert len(wiki_keys) == 2, f"expected 2 wiki pages, got {wiki_keys}"
    assert "wiki/page-a.md" in result
    assert "wiki/page-b.md" in result
    assert "wiki/retired.md" not in result
    assert f"wiki/{system_slug}.md" not in result


def _exportable_count_cases():
    """Derive parametrize cases from EXPORT_FORMATS so new formats are covered automatically.

    Store fixture: 4 non-system pages (2 active, 1 contradicted, 1 archived).
    OKF active+contradicted filter reduces the count to 3; all other formats keep 4.
    """
    from synthadoc.core.export import EXPORT_FORMATS
    _OKF_COUNT = 3  # archived excluded by OKF active+contradicted filter
    _DEFAULT_COUNT = 4
    return [
        pytest.param(fmt, _OKF_COUNT if fmt == "okf" else _DEFAULT_COUNT, id=fmt)
        for fmt in sorted(EXPORT_FORMATS)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt,expected_count", _exportable_count_cases())
async def test_exportable_count_set_correctly_for_all_formats(tmp_path, fmt, expected_count):
    """exportable_count must be set to the actual exported page count by every format branch.

    Store has 4 non-system pages: 2 active, 1 contradicted, 1 archived.
    Non-OKF formats export all 4; OKF with status_filter='all' exports 3
    (active+contradicted only).  The parametrize list is built from EXPORT_FORMATS,
    so a new format that forgets to set exportable_count is caught automatically.
    """
    store = _make_store(tmp_path)
    _write_okf_page(store, "page-a", "Page A", LifecycleState.ACTIVE,
                    content="Content A.", type_="concept")
    _write_okf_page(store, "page-b", "Page B", LifecycleState.ACTIVE,
                    content="Content B.", type_="concept")
    _write_okf_page(store, "page-c", "Page C", LifecycleState.CONTRADICTED,
                    content="Content C.", type_="concept")
    _write_okf_page(store, "page-d", "Page D", LifecycleState.ARCHIVED,
                    content="Content D.", type_="concept")
    agent = _agent(tmp_path, store)
    await agent.run(ExportOptions(format=fmt))
    assert agent.exportable_count is not None, (
        f"exportable_count was not set by the {fmt!r} branch"
    )
    assert agent.exportable_count == expected_count


# ── OKF helper unit tests ──────────────────────────────────────────────────────

from synthadoc.core.export import _first_sentence, _rewrite_wikilinks


def test_first_sentence_no_period_returns_truncated():
    """Content with no sentence-ending period returns truncated text."""
    result = _first_sentence("A long description without a period at all")
    assert result == "A long description without a period at all"


def test_first_sentence_skips_headings():
    """Markdown headings are skipped when extracting first sentence."""
    result = _first_sentence("# Section Title\nThe real content here. More follows.")
    assert result == "The real content here."


def test_first_sentence_strips_citation_markers():
    """^[...] citation markers are removed from the extracted sentence."""
    result = _first_sentence("Some content.^[source:1-2] More text.")
    assert "^[" not in result
    assert result == "Some content."


def test_first_sentence_strips_wikilinks():
    """[[wikilinks]] are replaced with display text only in the extracted sentence."""
    result = _first_sentence("Traces to [[alan-turing]]'s 1950 paper. More follows.")
    assert "[[" not in result
    assert "alan-turing" in result


def test_first_sentence_strips_piped_wikilinks():
    """[[slug|display]] keeps only the display text."""
    result = _first_sentence("Developed by [[grace-hopper|Grace Hopper]]. More follows.")
    assert "[[" not in result
    assert "Grace Hopper" in result


def test_first_sentence_skips_horizontal_rules():
    """Markdown horizontal rules (--- / *** / ___) are skipped so they never
    appear in the OKF description field (and thus never cause YAML quoting of
    '---' that would break naive frontmatter splitting)."""
    assert _first_sentence("---\nThe real content here. More follows.") == "The real content here."
    assert _first_sentence("***\nStars rule skipped. More follows.") == "Stars rule skipped."
    assert _first_sentence("___\nUnderscore rule skipped. More follows.") == "Underscore rule skipped."


def test_first_sentence_strips_html_comments():
    """A scaffold marker like <!-- synthadoc:scaffold --> must never leak into
    an OKF description — real demo wikis carry this exact comment in purpose.md."""
    result = _first_sentence("<!-- synthadoc:scaffold -->\n\nThis wiki documents history. More follows.")
    assert result == "This wiki documents history."


def test_first_sentence_strips_markdown_emphasis():
    """Bold/italic/code markers must not survive into an OKF description."""
    result = _first_sentence("**Include:** Regulatory compliance obligations. More follows.")
    assert result == "Include: Regulatory compliance obligations."


@pytest.mark.asyncio
async def test_okf_description_survives_horizontal_rule_content(tmp_path):
    """OKF export of a page whose content opens with '---' must produce
    valid YAML frontmatter (i.e. description must not contain '---')."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "hr-page", "HR Page", LifecycleState.ACTIVE,
                    content="---\nActual description sentence. More detail follows.", type_="concept")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/hr-page.md"])
    assert fm.get("description") == "Actual description sentence."
    # description must not carry the Markdown horizontal rule
    assert "---" not in fm.get("description", "")


def test_rewrite_wikilinks_piped_form():
    """[[slug|display]] must use custom display text, not slug_to_title lookup."""
    result = _rewrite_wikilinks("See [[grace-hopper|Grace]] here.", {"grace-hopper": "Grace Hopper"})
    assert "[Grace](grace-hopper.md)" in result


def test_okf_log_rendered_when_events_present(tmp_path):
    """log.md must appear in OKF bundle when lifecycle events exist."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Mathematician.", type_="person")
    agent = _agent(tmp_path, store)
    events = [
        {"slug": "alan-turing", "from_state": "draft", "to_state": "active",
         "reason": "lint passed", "timestamp": "2026-05-01T10:00:00"},
    ]
    result = agent._render_okf({"alan-turing": store.read_page("alan-turing")}, events)
    assert "log.md" in result
    assert "alan-turing" in result["log.md"]
    assert "active" in result["log.md"]


# ── OKF spec conformance tests ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_okf_spec_required_type_field_always_present(tmp_path):
    """Every concept file must have a `type` field — the only required OKF field."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p1", "Page One", LifecycleState.ACTIVE,
                    content="Content.", type_="concept")
    _write_okf_page(store, "p2", "Page Two", LifecycleState.CONTRADICTED,
                    content="Disputed.", type_=None)  # defaults to "concept"
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    for path, text in result.items():
        if path.startswith("wiki/"):
            fm = _parse_frontmatter(text)
            assert "type" in fm, f"{path} missing required 'type' field"


@pytest.mark.asyncio
async def test_okf_spec_recommended_fields_present(tmp_path):
    """OKF v0.2 recommended fields (title, description, generated) must appear in concept files."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Father of computer science. Long description follows.",
                    type_="person", created="2026-01-01", updated="2026-05-15")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert "title" in fm
    assert "description" in fm
    assert "generated" in fm
    assert "timestamp" not in fm


@pytest.mark.asyncio
async def test_okf_spec_description_is_single_line(tmp_path):
    """OKF spec says description is 'a single sentence'. It must not contain newlines."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="First sentence here. Second sentence. Third sentence.",
                    type_="person")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/alan-turing.md"])
    assert "\n" not in fm["description"]
    assert fm["description"] == "First sentence here."


@pytest.mark.asyncio
async def test_okf_spec_index_has_version_title_and_no_type(tmp_path):
    """OKF v0.3: index.md must carry okf_version '0.3' and a title; never a 'type' key."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Content.", type_="person")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["index.md"])
    assert fm.get("okf_version") == "0.3"
    assert fm.get("title") == "test-wiki"
    assert "type" not in fm


@pytest.mark.asyncio
async def test_okf_index_description_omitted_when_purpose_md_missing(tmp_path):
    """No wiki/purpose.md → index.md must have no 'description' key, never an empty one."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["index.md"])
    assert "description" not in fm


@pytest.mark.asyncio
async def test_okf_index_description_omitted_when_purpose_md_blank(tmp_path):
    """wiki/purpose.md present but whitespace-only → 'description' still omitted."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    (tmp_path / "wiki" / "purpose.md").write_text("   \n\n  ", encoding="utf-8")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["index.md"])
    assert "description" not in fm


@pytest.mark.asyncio
async def test_okf_index_description_is_first_sentence_of_purpose_md(tmp_path):
    """description must be exactly the first sentence of purpose.md, not the whole file."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    (tmp_path / "wiki" / "purpose.md").write_text(
        "This wiki tracks computing history. It is maintained by the history team.\n",
        encoding="utf-8",
    )
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["index.md"])
    assert fm["description"] == "This wiki tracks computing history."


@pytest.mark.asyncio
async def test_okf_index_description_excludes_scaffold_marker(tmp_path):
    """Real demo/template purpose.md files put headings and a <!-- synthadoc:scaffold -->
    marker before the actual prose. The description must be the real sentence, not the marker."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    (tmp_path / "wiki" / "purpose.md").write_text(
        "# Wiki Purpose\n\n## Overview\n\n<!-- synthadoc:scaffold -->\n\n"
        "This wiki documents the history of computing. More follows.\n",
        encoding="utf-8",
    )
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["index.md"])
    assert fm["description"] == "This wiki documents the history of computing."


@pytest.mark.asyncio
async def test_okf_spec_log_has_no_frontmatter(tmp_path):
    """OKF v0.2: log.md must be plain markdown — no frontmatter block."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "alan-turing", "Alan Turing", LifecycleState.ACTIVE,
                    content="Content.", type_="person")
    agent = _agent(tmp_path, store)
    events = [{"slug": "alan-turing", "from_state": "draft", "to_state": "active",
               "reason": "ok", "timestamp": "2026-05-01T10:00:00"}]
    result = agent._render_okf({"alan-turing": store.read_page("alan-turing")}, events)
    assert not result["log.md"].startswith("---"), "log.md must have no frontmatter in OKF v0.2"
    assert f"# {agent._wiki_name}" in result["log.md"]


@pytest.mark.asyncio
async def test_okf_spec_tags_are_list_not_string(tmp_path):
    """OKF spec: tags is 'YAML list of short strings'. Parsed value must be a Python list."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "ada", "Ada Lovelace", LifecycleState.ACTIVE,
                    content="First programmer.", type_="person",
                    tags=["pioneer", "mathematics", "history"])
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    fm = _parse_frontmatter(result["wiki/ada.md"])
    assert isinstance(fm["tags"], list), "tags must be a YAML list, not a string"
    assert fm["tags"] == ["pioneer", "mathematics", "history"]


@pytest.mark.asyncio
async def test_okf_spec_wikilinks_resolved_to_markdown(tmp_path):
    """OKF spec: concepts link with normal markdown links, not [[wikilinks]]."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "ada", "Ada Lovelace", LifecycleState.ACTIVE,
                    content="Worked with [[babbage|Charles Babbage]] on the Engine.",
                    type_="person")
    _write_okf_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE,
                    content="Designed the Difference Engine.", type_="person")
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    body = _FM_SEP.split(result["wiki/ada.md"], 2)[2]
    assert "[[" not in body, "wikilinks must be rewritten to markdown links"
    assert "[Charles Babbage](babbage.md)" in body


# ── OKF v0.2 new-field tests ───────────────────────────────────────────────────

def test_okf_status_mapping_active_to_stable(tmp_path):
    """LifecycleState.ACTIVE must map to OKF status 'stable'."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"p": store.read_page("p")}, [])
    fm = _parse_frontmatter(result["wiki/p.md"])
    assert fm["status"] == "stable"
    assert fm["synthadoc_lifecycle"] == LifecycleState.ACTIVE


def test_okf_status_mapping_archived_to_deprecated(tmp_path):
    """LifecycleState.ARCHIVED must map to OKF status 'deprecated'."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ARCHIVED, content="Content.")
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"p": store.read_page("p")}, [])
    fm = _parse_frontmatter(result["wiki/p.md"])
    assert fm["status"] == "deprecated"
    assert fm["synthadoc_lifecycle"] == LifecycleState.ARCHIVED


def test_okf_status_mapping_draft_stale_contradicted_to_draft(tmp_path):
    """draft, stale, and contradicted all map to OKF status 'draft'."""
    store = _make_store(tmp_path)
    for lc_state in (LifecycleState.DRAFT, LifecycleState.STALE, LifecycleState.CONTRADICTED):
        _write_okf_page(store, f"p-{lc_state}", "P", lc_state, content="Content.")
    agent = _agent(tmp_path, store)
    pages = {slug: store.read_page(slug) for slug in (
        f"p-{LifecycleState.DRAFT}", f"p-{LifecycleState.STALE}", f"p-{LifecycleState.CONTRADICTED}"
    )}
    result = agent._render_okf(pages, [])
    for lc_state in (LifecycleState.DRAFT, LifecycleState.STALE, LifecycleState.CONTRADICTED):
        fm = _parse_frontmatter(result[f"wiki/p-{lc_state}.md"])
        assert fm["status"] == "draft", f"expected 'draft' for {lc_state}"
        assert fm["synthadoc_lifecycle"] == lc_state


def test_okf_generated_field_has_by_and_at(tmp_path):
    """generated must be a mapping with 'by' (actor string) and 'at' (timestamp)."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.",
                    created="2026-06-01", updated="2026-06-15")
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"p": store.read_page("p")}, [])
    fm = _parse_frontmatter(result["wiki/p.md"])
    assert isinstance(fm["generated"], dict)
    assert fm["generated"]["by"] == "synthadoc/ingest-pipeline"
    assert fm["generated"]["at"] == "2026-06-15T00:00:00Z"


def test_okf_sources_list_emitted_for_url_page(tmp_path):
    """Pages with URL ingest sources must have a 'sources' list in frontmatter."""
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Web Page", tags=[], content="From a web source.",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file="https://example.com/article",
                           hash="abc123", size=1000,
                           ingested="2026-05-01T10:00:00")],
        created="2026-05-01", updated=None, orphan=False, type="concept",
    )
    store.write_page("web-page", page)
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"web-page": store.read_page("web-page")}, [])
    fm = _parse_frontmatter(result["wiki/web-page.md"])
    assert "sources" in fm
    assert len(fm["sources"]) == 1
    assert fm["sources"][0]["resource"] == "https://example.com/article"
    assert fm["sources"][0]["id"] == "src-0"


def test_okf_sources_omitted_for_local_file_page(tmp_path):
    """Pages whose sources are local files (not URLs) must NOT have a 'sources' key."""
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Local Page", tags=[], content="From a local file.",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file="docs/notes.md", hash="abc", size=100,
                           ingested="2026-05-01T10:00:00")],
        created="2026-05-01", updated=None, orphan=False, type="concept",
    )
    store.write_page("local-page", page)
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"local-page": store.read_page("local-page")}, [])
    fm = _parse_frontmatter(result["wiki/local-page.md"])
    assert "sources" not in fm


def test_okf_verified_field_from_active_lc_event(tmp_path):
    """verified must be emitted when lc_events contains a '→ active' transition for the slug."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    agent = _agent(tmp_path, store)
    events = [
        {"slug": "p", "from_state": "draft", "to_state": "active",
         "reason": "lint passed", "timestamp": "2026-05-01T10:00:00"},
    ]
    result = agent._render_okf({"p": store.read_page("p")}, events)
    fm = _parse_frontmatter(result["wiki/p.md"])
    assert "verified" in fm
    assert fm["verified"]["by"] == "process:synthadoc-lint"
    assert fm["verified"]["at"] == "2026-05-01T10:00:00Z"


def test_okf_verified_uses_latest_active_transition(tmp_path):
    """When multiple '→ active' events exist, verified.at must be the most recent."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    agent = _agent(tmp_path, store)
    events = [
        {"slug": "p", "from_state": "draft", "to_state": "active",
         "reason": "first", "timestamp": "2026-04-01T08:00:00"},
        {"slug": "p", "from_state": "stale", "to_state": "active",
         "reason": "re-verified", "timestamp": "2026-06-01T12:00:00"},
    ]
    result = agent._render_okf({"p": store.read_page("p")}, events)
    fm = _parse_frontmatter(result["wiki/p.md"])
    assert fm["verified"]["at"] == "2026-06-01T12:00:00Z"


def test_okf_verified_at_normalised_from_audit_db_format(tmp_path):
    """verified.at must be normalised: microseconds dropped, +00:00 converted to Z."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    agent = _agent(tmp_path, store)
    events = [
        {"slug": "p", "from_state": "draft", "to_state": "active",
         "reason": "lint passed", "timestamp": "2026-09-22T20:06:38.633310+00:00"},
    ]
    result = agent._render_okf({"p": store.read_page("p")}, events)
    fm = _parse_frontmatter(result["wiki/p.md"])
    assert fm["verified"]["at"] == "2026-09-22T20:06:38Z"


def test_okf_verified_absent_when_no_active_transition(tmp_path):
    """verified must not appear when no '→ active' event exists for the slug."""
    store = _make_store(tmp_path)
    _write_okf_page(store, "p", "P", LifecycleState.ACTIVE, content="Content.")
    agent = _agent(tmp_path, store)
    events = [
        {"slug": "p", "from_state": "active", "to_state": "stale",
         "reason": "stale", "timestamp": "2026-05-01T10:00:00"},
    ]
    result = agent._render_okf({"p": store.read_page("p")}, events)
    fm = _parse_frontmatter(result["wiki/p.md"])
    assert "verified" not in fm


def test_okf_stale_after_computed_when_staleness_configured(tmp_path):
    """stale_after must be emitted when url_staleness_days > 0 and page has a URL source."""
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Web Page", tags=[], content="Content.",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file="https://example.com/article",
                           hash="abc123", size=1000,
                           ingested="2026-05-01T10:00:00")],
        created="2026-05-01", updated=None, orphan=False, type="concept",
    )
    store.write_page("web-page", page)
    agent = _agent(tmp_path, store)
    result = agent._render_okf(
        {"web-page": store.read_page("web-page")}, [],
        url_staleness_days=90,
    )
    fm = _parse_frontmatter(result["wiki/web-page.md"])
    assert "stale_after" in fm
    assert fm["stale_after"] == "2026-07-30T10:00:00Z"


def test_okf_stale_after_absent_when_staleness_zero(tmp_path):
    """stale_after must not appear when url_staleness_days is 0 (disabled)."""
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Web Page", tags=[], content="Content.",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file="https://example.com/article",
                           hash="abc123", size=1000,
                           ingested="2026-05-01T10:00:00")],
        created="2026-05-01", updated=None, orphan=False, type="concept",
    )
    store.write_page("web-page", page)
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"web-page": store.read_page("web-page")}, [])
    fm = _parse_frontmatter(result["wiki/web-page.md"])
    assert "stale_after" not in fm


@pytest.mark.asyncio
async def test_json_export_includes_branch_memberships(tmp_path):
    """Routing branch memberships must appear in JSON export routing block."""
    import json
    store = _make_store(tmp_path)
    _write_page(store, "babbage", "Charles Babbage", LifecycleState.ACTIVE)
    routing_path = tmp_path / "ROUTING.md"
    routing_path.write_text("## Pioneers\n- [[babbage]]\n", encoding="utf-8")
    agent = ExportAgent(
        store=store, wiki_root=tmp_path, wiki_name="test-wiki",
        audit_db_path=tmp_path / ".synthadoc" / "audit.db",
        routing_path=routing_path,
    )
    result = json.loads(await agent.run(ExportOptions(format="json")))
    memberships = result["routing"]["branch_memberships"]
    assert any(m["slug"] == "babbage" and m["branch"] == "Pioneers" for m in memberships)


def test_okf_stale_after_skipped_on_bad_ingested_date(tmp_path):
    """stale_after must be absent when the ingested date string cannot be parsed."""
    store = _make_store(tmp_path)
    page = WikiPage(
        title="Web Page", tags=[], content="Content.",
        status=LifecycleState.ACTIVE, confidence="high",
        sources=[SourceRef(file="https://example.com/article",
                           hash="abc123", size=1000,
                           ingested="not-a-date")],
        created="2026-05-01", updated=None, orphan=False, type="concept",
    )
    store.write_page("web-page", page)
    agent = _agent(tmp_path, store)
    result = agent._render_okf(
        {"web-page": store.read_page("web-page")}, [],
        url_staleness_days=90,
    )
    fm = _parse_frontmatter(result["wiki/web-page.md"])
    assert "stale_after" not in fm


def test_okf_superseded_by_emitted_when_target_in_export(tmp_path):
    """An archived page's superseded_by must appear as a bare relative path when the target is exported too."""
    store = _make_store(tmp_path)
    old = WikiPage(title="Old CPU", tags=[], content="Retired design.",
                   status=LifecycleState.ARCHIVED, confidence="high", sources=[],
                   superseded_by="new-cpu")
    new = WikiPage(title="New CPU", tags=[], content="Current design.",
                   status=LifecycleState.ACTIVE, confidence="high", sources=[])
    store.write_page("old-cpu", old)
    store.write_page("new-cpu", new)
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"old-cpu": old, "new-cpu": new}, [])
    fm = _parse_frontmatter(result["wiki/old-cpu.md"])
    assert fm["superseded_by"] == "new-cpu.md"


def test_okf_superseded_by_omitted_when_target_not_in_export(tmp_path):
    """If the replacement isn't part of this export's page set, superseded_by must not be emitted."""
    store = _make_store(tmp_path)
    old = WikiPage(title="Old CPU", tags=[], content="Retired design.",
                   status=LifecycleState.ARCHIVED, confidence="high", sources=[],
                   superseded_by="ghost-page")
    store.write_page("old-cpu", old)
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"old-cpu": old}, [])  # "ghost-page" not in this export's pages dict
    fm = _parse_frontmatter(result["wiki/old-cpu.md"])
    assert "superseded_by" not in fm


def test_okf_superseded_by_omitted_when_not_set(tmp_path):
    """An archived page with no superseded_by must not emit the key at all."""
    store = _make_store(tmp_path)
    old = WikiPage(title="Old Page", tags=[], content="Retired.",
                   status=LifecycleState.ARCHIVED, confidence="high", sources=[])
    store.write_page("old-page", old)
    agent = _agent(tmp_path, store)
    result = agent._render_okf({"old-page": old}, [])
    fm = _parse_frontmatter(result["wiki/old-page.md"])
    assert "superseded_by" not in fm


@pytest.mark.asyncio
async def test_okf_superseded_by_absent_via_default_export_because_archived_excluded(tmp_path):
    """Documents a real limitation: the default OKF export (status_filter='all') excludes
    ARCHIVED pages entirely, so an archived page's superseded_by never reaches a default
    bundle. See docs/plans/2026-12-05-okf-v0.3-support-design.md decision 6."""
    store = _make_store(tmp_path)
    store.write_page("old-cpu", WikiPage(title="Old CPU", tags=[], content="Retired.",
                     status=LifecycleState.ARCHIVED, confidence="high", sources=[],
                     superseded_by="new-cpu"))
    store.write_page("new-cpu", WikiPage(title="New CPU", tags=[], content="Current.",
                     status=LifecycleState.ACTIVE, confidence="high", sources=[]))
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf"))
    assert "wiki/old-cpu.md" not in result


@pytest.mark.asyncio
async def test_okf_superseded_by_absent_via_archived_status_because_replacement_excluded(tmp_path):
    """Documents the other half of the same limitation: --status archived exports only
    archived pages, so the (normally active) replacement is excluded and superseded_by
    is dropped by the 'target must be in this export' guard."""
    store = _make_store(tmp_path)
    store.write_page("old-cpu", WikiPage(title="Old CPU", tags=[], content="Retired.",
                     status=LifecycleState.ARCHIVED, confidence="high", sources=[],
                     superseded_by="new-cpu"))
    store.write_page("new-cpu", WikiPage(title="New CPU", tags=[], content="Current.",
                     status=LifecycleState.ACTIVE, confidence="high", sources=[]))
    agent = _agent(tmp_path, store)
    result = await agent.run(ExportOptions(format="okf", status_filter=LifecycleState.ARCHIVED))
    fm = _parse_frontmatter(result["wiki/old-cpu.md"])
    assert "superseded_by" not in fm
