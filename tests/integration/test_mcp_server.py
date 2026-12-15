# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

pytest.importorskip("mcp.server.fastmcp", reason="mcp>=1.0 (modelcontextprotocol) not installed")


# ── Fixture ──────────────────────────────────────────────────────────────────

@pytest.fixture
def mock_orch(tmp_wiki):
    """Return an Orchestrator wired to tmp_wiki paths (not yet init'd — tests mock methods)."""
    from synthadoc.core.orchestrator import Orchestrator
    from synthadoc.config import load_config
    cfg = load_config(project_config=tmp_wiki / ".synthadoc" / "config.toml")
    orch = Orchestrator(wiki_root=tmp_wiki, config=cfg)
    return orch


# ── Existing tools (updated for new signature) ────────────────────────────────

def test_mcp_server_has_required_tools(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    tool_names = [t.name for t in mcp._tool_manager.list_tools()]
    for expected in (
        "synthadoc_ingest", "synthadoc_lint", "synthadoc_lint_report",
        "synthadoc_search", "synthadoc_status", "synthadoc_list_pages",
        "synthadoc_read_page", "synthadoc_write_page", "synthadoc_lifecycle", "synthadoc_jobs",
        "synthadoc_context", "synthadoc_export",
    ):
        assert expected in tool_names
    assert "synthadoc_query" not in tool_names



@pytest.mark.asyncio
async def test_mcp_ingest_tool_returns_job_id(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.core.orchestrator.Orchestrator.ingest",
               new=AsyncMock(return_value="job-xyz")):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_ingest", {"source": "paper.pdf"}, convert_result=False
        )
    assert result["job_id"] == "job-xyz"


@pytest.mark.asyncio
async def test_mcp_lint_tool_returns_result(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.core.orchestrator.Orchestrator.lint",
               new=AsyncMock(return_value="job-lint-abc")):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lint", {"scope": "all"}, convert_result=False
        )
    assert result["job_id"] == "job-lint-abc"
    assert result["scope"] == "all"


@pytest.mark.asyncio
async def test_mcp_lint_report_tool_returns_state(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.agents.lint_agent import LintStateSummary
    mcp = create_mcp_server(mock_orch)
    fake_state = LintStateSummary(
        contradicted=["page-a"],
        orphans=["page-b"],
        adv_pages=[{"slug": "page-c", "warnings": [{"msg": "w1"}, {"msg": "w2"}]}],
    )
    with patch("synthadoc.agents.lint_agent.read_current_lint_state", return_value=fake_state):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lint_report", {}, convert_result=False
        )
    assert result["contradicted"] == ["page-a"]
    assert result["orphans"] == ["page-b"]
    assert result["adversarial_warnings"] == 2
    assert result["adversarial_pages"] == ["page-c"]


@pytest.mark.asyncio
async def test_mcp_search_tool_returns_results(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    mock_hit = MagicMock()
    mock_hit.slug = "test-page"
    mock_hit.score = 0.9
    mock_hit.title = "Test Page"
    mock_hit.snippet = "test excerpt"
    with patch("synthadoc.storage.search.HybridSearch.bm25_search",
               return_value=[mock_hit]):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_search", {"terms": "test query"}, convert_result=False
        )
    assert len(result["results"]) == 1
    assert result["results"][0]["slug"] == "test-page"


@pytest.mark.asyncio
async def test_mcp_status_tool_returns_page_count(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.queue import Job, JobStatus as JS
    mcp = create_mcp_server(mock_orch)
    fake_jobs = [
        Job(id="j1", operation="ingest", payload={}, status=JS.PENDING,   retries=0, error=None),
        Job(id="j2", operation="lint",   payload={}, status=JS.COMPLETED, retries=0, error=None),
    ]
    lc = {"active": 1, "draft": 1, "stale": 0, "contradicted": 0, "archived": 0}
    with patch("synthadoc.storage.wiki.WikiStorage.list_pages",
               return_value=["page-1", "page-2"]), \
         patch.object(mock_orch.queue, "list_jobs", new=AsyncMock(return_value=fake_jobs)), \
         patch.object(mock_orch._audit, "get_live_lifecycle_summary", new=AsyncMock(return_value=lc)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_status", {}, convert_result=False
        )
    assert result["pages"] == 2
    # wiki field must be the directory name, not the full path
    assert result["wiki"] == mock_orch._root.name
    assert "\\" not in result["wiki"]
    assert "/" not in result["wiki"]
    assert result["jobs_pending"] == 1
    assert result["jobs_total"] == 2
    assert result["lifecycle"]["active"] == 1
    assert result["lifecycle"]["draft"] == 1


@pytest.mark.asyncio
async def test_mcp_status_excludes_system_scaffold_pages(mock_orch):
    """System scaffold pages (LINT_SKIP_SLUGS) must not inflate the page count."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
    from synthadoc.core.queue import JobStatus as JS
    mcp = create_mcp_server(mock_orch)
    # Mix of user pages and a system scaffold page
    all_slugs = ["page-1", "page-2", next(iter(LINT_SKIP_SLUGS))]
    lc = {"active": 2, "draft": 0, "stale": 0, "contradicted": 0, "archived": 0}
    with patch("synthadoc.storage.wiki.WikiStorage.list_pages", return_value=all_slugs), \
         patch.object(mock_orch.queue, "list_jobs", new=AsyncMock(return_value=[])), \
         patch.object(mock_orch._audit, "get_live_lifecycle_summary", new=AsyncMock(return_value=lc)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_status", {}, convert_result=False
        )
    assert result["pages"] == 2  # scaffold page excluded


@pytest.mark.asyncio
async def test_mcp_status_reports_unlinted_pages(mock_orch):
    """Pages with no lifecycle record should appear as 'unlinted'."""
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    lc = {"active": 1, "draft": 0, "stale": 0, "contradicted": 0, "archived": 0}
    with patch("synthadoc.storage.wiki.WikiStorage.list_pages", return_value=["p1", "p2", "p3"]), \
         patch.object(mock_orch.queue, "list_jobs", new=AsyncMock(return_value=[])), \
         patch.object(mock_orch._audit, "get_live_lifecycle_summary", new=AsyncMock(return_value=lc)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_status", {}, convert_result=False
        )
    assert result["pages"] == 3
    assert result["lifecycle"]["unlinted"] == 2  # 3 pages - 1 active


@pytest.mark.asyncio
async def test_mcp_status_lifecycle_counts_add_up_to_pages_with_held(mock_orch):
    """Held pages are split out of 'contradicted' into 'held'; every count together is still
    the page count, which is what the live status check relies on."""
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    lc = {"active": 3, "draft": 0, "stale": 0, "contradicted": 2, "archived": 0}

    async def split_one_held(counts, *_args, **_kwargs):
        counts["contradicted"] -= 1
        counts["held"] = 1
        return ["held-page"]

    with patch("synthadoc.storage.wiki.WikiStorage.list_pages",
               return_value=["a", "b", "c", "d", "e"]),          patch.object(mock_orch.queue, "list_jobs", new=AsyncMock(return_value=[])),          patch.object(mock_orch._audit, "get_live_lifecycle_summary", new=AsyncMock(return_value=lc)),          patch("synthadoc.agents.lint_agent.split_held_from_lifecycle_counts", new=split_one_held):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_status", {}, convert_result=False
        )
    assert result["lifecycle"]["held"] == 1 and result["lifecycle"]["contradicted"] == 1
    assert sum(result["lifecycle"].values()) == result["pages"] == 5


# ── New tool: synthadoc_read_page ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mcp_read_page_returns_content(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(
        title="Grace Hopper",
        tags=["biography", "cobol"],
        content="## Overview\nGrace Hopper invented COBOL.",
        status="active",
        confidence="high",
        sources=[],
        type="person",
    )
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_read_page", {"slug": "grace-hopper"}, convert_result=False
        )
    assert result["slug"] == "grace-hopper"
    assert result["title"] == "Grace Hopper"
    assert "COBOL" in result["content"]
    assert result["status"] == "active"
    assert result["type"] == "person"
    assert "biography" in result["tags"]
    assert result["lint_warnings"] == []
    assert result["sources"] == []


@pytest.mark.asyncio
async def test_mcp_read_page_includes_sources(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage, SourceRef
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(
        title="Backprop",
        tags=[],
        content="Backpropagation content.",
        status="active",
        confidence="high",
        sources=[SourceRef(file="backprop.pdf", hash="abc", size=100, ingested="2026-06-01")],
    )
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_read_page", {"slug": "backprop"}, convert_result=False
        )
    assert len(result["sources"]) == 1
    assert result["sources"][0]["file"] == "backprop.pdf"
    assert result["sources"][0]["ingested"] == "2026-06-01"


@pytest.mark.asyncio
async def test_mcp_list_pages_returns_all(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage, SourceRef
    mcp = create_mcp_server(mock_orch)
    pages = {
        "page-a": WikiPage(title="Page A", tags=[], content="", status="active",
                           confidence="high", sources=[SourceRef("a.pdf","h",1,"2026-01-01")]),
        "page-b": WikiPage(title="Page B", tags=[], content="", status="draft",
                           confidence="low", sources=[]),
    }
    with patch("synthadoc.storage.wiki.WikiStorage.list_pages", return_value=list(pages)), \
         patch("synthadoc.storage.wiki.WikiStorage.read_page", side_effect=lambda s: pages.get(s)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_list_pages", {}, convert_result=False
        )
    assert result["total"] == 2
    slugs = [p["slug"] for p in result["pages"]]
    assert "page-a" in slugs and "page-b" in slugs
    page_a = next(p for p in result["pages"] if p["slug"] == "page-a")
    assert page_a["has_sources"] is True
    page_b = next(p for p in result["pages"] if p["slug"] == "page-b")
    assert page_b["has_sources"] is False


@pytest.mark.asyncio
async def test_mcp_list_pages_filters_by_status(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    pages = {
        "page-a": WikiPage(title="A", tags=[], content="", status="active",
                           confidence="high", sources=[]),
        "page-b": WikiPage(title="B", tags=[], content="", status="draft",
                           confidence="low", sources=[]),
    }
    with patch("synthadoc.storage.wiki.WikiStorage.list_pages", return_value=list(pages)), \
         patch("synthadoc.storage.wiki.WikiStorage.read_page", side_effect=lambda s: pages.get(s)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_list_pages", {"status": "active"}, convert_result=False
        )
    assert result["total"] == 1
    assert result["pages"][0]["slug"] == "page-a"


@pytest.mark.asyncio
async def test_mcp_context_tool_returns_pack(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.agents.context_agent import ContextPack, ContextPage
    mcp = create_mcp_server(mock_orch)
    fake_pack = ContextPack(
        goal="early neural networks",
        token_budget=4000,
        tokens_used=120,
        pages=[ContextPage(slug="perceptron", relevance=0.9, excerpt="The perceptron...",
                           source="perceptron.pdf", confidence="high", tags=[], estimated_tokens=120)],
        omitted=[],
    )
    with patch("synthadoc.providers.make_provider", return_value=MagicMock()), \
         patch("synthadoc.agents.context_agent.ContextAgent.run",
               new=AsyncMock(return_value=fake_pack)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_context", {"goal": "early neural networks", "token_budget": 10000},
            convert_result=False
        )
    assert result["goal"] == "early neural networks"
    assert result["tokens_used"] == 120
    assert len(result["pages"]) == 1
    assert result["pages"][0]["slug"] == "perceptron"


@pytest.mark.asyncio
async def test_mcp_export_tool_okf_uses_default_path(mock_orch, tmp_path):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    # Store has 5 slugs (3 wiki + 2 system); export returns only 1 wiki page.
    # pages must equal the wiki/ key count in the export, not the store total.
    extra_slugs = ["perceptron", "transistor", "vacuum-tube", "index", "dashboard"]
    fake_files = {"index.md": "# Index", "wiki/page.md": "Content."}
    with patch.object(mock_orch._store, "list_pages", return_value=extra_slugs), \
         patch("synthadoc.core.export.ExportAgent.run",
               new=AsyncMock(return_value=fake_files)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_export", {"format": "okf"},
            convert_result=False
        )
    assert result["format"] == "okf"
    assert "output_path" in result
    assert "okf" in result["output_path"]
    assert result["files_written"] == 2
    assert result["pages"] == 1  # one wiki/ key, not len(list_pages()) == 5


@pytest.mark.asyncio
async def test_mcp_export_tool_okf_writes_folder(mock_orch, tmp_path):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    fake_files = {
        "index.md": "# Index",
        "wiki/perceptron.md": "---\ntitle: Perceptron\n---\nContent.",
    }
    out_dir = str(mock_orch._root / "exports" / "okf-export")
    # Store has extra slugs; pages must reflect the exported wiki/ count, not the store.
    extra_slugs = ["perceptron", "transistor", "archived-page", "index"]
    with patch.object(mock_orch._store, "list_pages", return_value=extra_slugs), \
         patch("synthadoc.core.export.ExportAgent.run",
               new=AsyncMock(return_value=fake_files)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_export", {"format": "okf", "output_path": out_dir},
            convert_result=False
        )
    assert result["format"] == "okf"
    assert result["files_written"] == 2
    assert result["pages"] == 1  # one wiki/ key
    written = mock_orch._root / "exports" / "okf-export"
    assert (written / "index.md").exists()
    assert (written / "wiki" / "perceptron.md").exists()


@pytest.mark.asyncio
async def test_mcp_export_tool_llms_txt_inline(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.export import ExportAgent as _EA

    mcp = create_mcp_server(mock_orch)

    async def _mock_run(self, opts):
        self.exportable_count = 1
        return "# Wiki\nPage content."

    with patch.object(_EA, "run", new=_mock_run):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_export", {"format": "llms.txt"},
            convert_result=False
        )
    assert result["format"] == "llms.txt"
    assert "content" in result
    assert "Wiki" in result["content"]


@pytest.mark.asyncio
async def test_mcp_export_tool_raises_when_exportable_count_not_set(mock_orch):
    """MCP guard must raise RuntimeError when run() returns without setting exportable_count.

    This covers the case where a new format branch is added to ExportAgent.run()
    but its author forgets to assign self.exportable_count.
    """
    import pytest as _pytest
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.export import ExportAgent as _EA

    mcp = create_mcp_server(mock_orch)

    async def _mock_run_no_count(self, opts):
        # Deliberately omits self.exportable_count — simulates a missing assignment
        return "# Wiki\nForgot to set count."

    # FastMCP wraps RuntimeError in ToolError — catch the common base and match the message
    with patch.object(_EA, "run", new=_mock_run_no_count):
        with _pytest.raises(Exception, match="did not set exportable_count"):
            await mcp._tool_manager.call_tool(
                "synthadoc_export", {"format": "llms.txt"},
                convert_result=False
            )


@pytest.mark.asyncio
async def test_mcp_export_tool_non_okf_pages_excludes_system_pages(mock_orch):
    """pages for non-OKF formats must count only non-system pages, not the full store.

    The store has 4 slugs: 2 real pages and 2 system slugs (index, dashboard).
    status_filter='all' with a non-OKF format should report pages=2.
    run() is NOT mocked — it executes for real against the mocked store so that
    exportable_count is set from the actual filter pass, not a separate call.
    """
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage, LifecycleState
    mcp = create_mcp_server(mock_orch)
    store_slugs = ["perceptron", "transistor", "index", "dashboard"]

    def _make_page():
        return WikiPage(title="T", tags=[], content=".", status=LifecycleState.ACTIVE,
                        confidence="high", sources=[], created="2026-01-01", orphan=False)

    pages_by_slug = {"perceptron": _make_page(), "transistor": _make_page()}
    with patch.object(mock_orch._store, "list_pages", return_value=store_slugs), \
         patch.object(mock_orch._store, "read_page", side_effect=pages_by_slug.get):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_export", {"format": "llms.txt"},
            convert_result=False
        )
    assert result["pages"] == 2  # index and dashboard are system pages, excluded


@pytest.mark.asyncio
async def test_mcp_export_tool_non_okf_pages_with_specific_status_filter(mock_orch):
    """pages for non-OKF with status_filter='active' counts only active non-system pages.

    Store has 4 slugs: 2 active, 1 archived, 1 system.  status_filter='active'
    should produce pages=2, not 3 (all non-system) or 4 (all).
    run() is NOT mocked so exportable_count is set from the actual filter pass.
    """
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage, LifecycleState
    mcp = create_mcp_server(mock_orch)

    def _make_page(status):
        return WikiPage(title="T", tags=[], content=".", status=status,
                        confidence="high", sources=[], created="2026-01-01", orphan=False)

    store_slugs = ["page-active-1", "page-active-2", "page-archived", "index"]
    pages_by_slug = {
        "page-active-1": _make_page(LifecycleState.ACTIVE),
        "page-active-2": _make_page(LifecycleState.ACTIVE),
        "page-archived":  _make_page(LifecycleState.ARCHIVED),
        "index":          _make_page(LifecycleState.ACTIVE),
    }
    with patch.object(mock_orch._store, "list_pages", return_value=store_slugs), \
         patch.object(mock_orch._store, "read_page", side_effect=pages_by_slug.get):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_export", {"format": "llms.txt", "status_filter": "active"},
            convert_result=False
        )
    assert result["pages"] == 2  # active non-system: page-active-1, page-active-2


@pytest.mark.asyncio
async def test_mcp_export_tool_invalid_format_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    result = await mcp._tool_manager.call_tool(
        "synthadoc_export", {"format": "unsupported"},
        convert_result=False
    )
    assert "error" in result
    assert "unsupported" in result["error"]


@pytest.mark.asyncio
async def test_mcp_read_page_not_found_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=None):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_read_page", {"slug": "missing-page"}, convert_result=False
        )
    assert "error" in result
    assert result["slug"] == "missing-page"


# ── New tool: synthadoc_write_page ───────────────────────────────────────────

@pytest.mark.asyncio
async def test_mcp_write_page_updates_content(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(
        title="Grace Hopper", tags=[], content="old content",
        status="contradicted", confidence="high", sources=[],
        contradiction_note="old note",
    )
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write, \
         patch.object(mock_orch._audit, "snapshot_if_changed", new=AsyncMock(return_value=True)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_write_page",
            {"slug": "grace-hopper", "content": "new content", "title": "Grace Hopper (revised)"},
            convert_result=False,
        )
    assert result["slug"] == "grace-hopper"
    assert result["title"] == "Grace Hopper (revised)"
    assert result["status"] == "contradicted"  # unchanged — use synthadoc_lifecycle for that
    assert fake_page.content == "new content"
    assert fake_page.contradiction_note is None  # cleared on write
    mock_write.assert_called_once()


@pytest.mark.asyncio
async def test_mcp_write_page_not_found_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=None):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_write_page",
            {"slug": "missing", "content": "anything"},
            convert_result=False,
        )
    assert result == {"error": "page not found", "slug": "missing"}


@pytest.mark.asyncio
async def test_mcp_write_page_rejects_empty_content(mock_orch):
    """synthadoc_write_page with empty or whitespace-only content must return an error."""
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    for bad in ("", "   "):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_write_page",
            {"slug": "some-page", "content": bad},
            convert_result=False,
        )
        assert result == {"error": "content must not be empty"}


@pytest.mark.asyncio
async def test_mcp_write_page_records_snapshot_on_content_change(mock_orch):
    """synthadoc_write_page must call snapshot_if_changed so MCP edits appear in Content Snapshots."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="Konrad Zuse", tags=[], content="old body",
                         status="active", confidence="high", sources=[])
    snap_mock = AsyncMock(return_value=True)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page"), \
         patch.object(mock_orch._audit, "snapshot_if_changed", snap_mock):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_write_page",
            {"slug": "konrad-zuse", "content": "new body", "reason": "fix orphan link"},
            convert_result=False,
        )
    assert result["snapshot_recorded"] is True
    snap_mock.assert_awaited_once_with("konrad-zuse", "new body", "mcp", "fix orphan link")


@pytest.mark.asyncio
async def test_mcp_write_page_snapshot_uses_default_reason(mock_orch):
    """When reason is omitted, snapshot_if_changed gets a default reason string."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="Zuse", tags=[], content="old",
                         status="active", confidence="high", sources=[])
    snap_mock = AsyncMock(return_value=False)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page"), \
         patch.object(mock_orch._audit, "snapshot_if_changed", snap_mock):
        await mcp._tool_manager.call_tool(
            "synthadoc_write_page",
            {"slug": "konrad-zuse", "content": "same old"},
            convert_result=False,
        )
    _, _, _, reason_arg = snap_mock.await_args.args # type: ignore
    assert reason_arg  # must not be empty


@pytest.mark.asyncio
async def test_mcp_write_page_skips_snapshot_for_system_pages(mock_orch):
    """System scaffold pages (LINT_SKIP_SLUGS) must not be snapshotted."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    system_slug = next(iter(LINT_SKIP_SLUGS))
    fake_page = WikiPage(title="Index", tags=[], content="old",
                         status="active", confidence="high", sources=[])
    snap_mock = AsyncMock(return_value=False)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page"), \
         patch.object(mock_orch._audit, "snapshot_if_changed", snap_mock):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_write_page",
            {"slug": system_slug, "content": "new index content"},
            convert_result=False,
        )
    snap_mock.assert_not_awaited()
    assert result["snapshot_recorded"] is False


# ── New tool: synthadoc_lifecycle ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mcp_lifecycle_transitions_page(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(
        title="Grace Hopper",
        tags=[],
        content="content",
        status="contradicted",
        confidence="high",
        sources=[],
    )
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write, \
         patch("synthadoc.storage.log.AuditDB.set_page_state", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.record_lifecycle_event", new=AsyncMock()):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "grace-hopper", "to_state": "active", "reason": "verified correct"},
            convert_result=False,
        )
    assert result["slug"] == "grace-hopper"
    assert result["from_state"] == "contradicted"
    assert result["to_state"] == "active"
    assert result["reason"] == "verified correct"
    assert "timestamp" in result
    # Verify the page object was actually mutated before write_page was called
    written_page = mock_write.call_args.args[1]
    assert written_page.status == "active"


@pytest.mark.asyncio
async def test_mcp_lifecycle_invalid_state_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page") as mock_read:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "any-page", "to_state": "unknown_state", "reason": "test"},
            convert_result=False,
        )
        mock_read.assert_not_called()  # should fail before reading page
    assert "error" in result
    assert "unknown_state" in result["error"]


@pytest.mark.asyncio
async def test_mcp_lifecycle_blocked_transition_returns_error(mock_orch):
    """Transitions not in the allowed graph must return an error dict, not write the page."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    # draft → contradicted is blocked (draft pages haven't been published yet)
    fake_page = WikiPage(
        title="Test Page", tags=[], content="content",
        status="draft", confidence="medium", sources=[],
    )
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "test-page", "to_state": "contradicted", "reason": "blocked test"},
            convert_result=False,
        )
    assert "error" in result
    assert "not permitted" in result["error"]
    mock_write.assert_not_called()  # page must not be written on blocked transition


@pytest.mark.asyncio
async def test_mcp_write_page_invalidates_search_index(mock_orch):
    """synthadoc_write_page must invalidate the search index after writing."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(
        title="Test Page", tags=[], content="old content",
        status="active", confidence="high", sources=[],
    )
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page"), \
         patch.object(mock_orch._audit, "snapshot_if_changed", new=AsyncMock(return_value=False)), \
         patch.object(mock_orch._search, "invalidate_index") as mock_invalidate:
        await mcp._tool_manager.call_tool(
            "synthadoc_write_page",
            {"slug": "test-page", "content": "new content"},
            convert_result=False,
        )
    mock_invalidate.assert_called_once()


@pytest.mark.asyncio
async def test_mcp_lifecycle_invalidates_search_index(mock_orch):
    """synthadoc_lifecycle must invalidate the search index after a state transition."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(
        title="Test Page", tags=[], content="content",
        status="contradicted", confidence="high", sources=[],
    )
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page"), \
         patch("synthadoc.storage.log.AuditDB.set_page_state", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.record_lifecycle_event", new=AsyncMock()), \
         patch.object(mock_orch._search, "invalidate_index") as mock_invalidate:
        await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "test-page", "to_state": "active", "reason": "fixed"},
            convert_result=False,
        )
    mock_invalidate.assert_called_once()


@pytest.mark.asyncio
async def test_mcp_lifecycle_syncs_embeddings_after_index_invalidation(mock_orch):
    """sync_embeddings must be called AFTER invalidate_index so it sees the refreshed corpus.

    When a page is archived, wiki_changed() calls invalidate_index() first;
    sync_embeddings must follow, otherwise it rebuilds the vector index from
    the old page list that still includes the now-archived page.
    """
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage

    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(
        title="Test Page", tags=[], content="content",
        status="active", confidence="high", sources=[],
    )
    call_order: list = []

    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page"), \
         patch("synthadoc.storage.log.AuditDB.set_page_state", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.record_lifecycle_event", new=AsyncMock()), \
         patch("synthadoc.agents.lint_agent.cascade_archive", new=AsyncMock(return_value=[])), \
         patch.object(mock_orch._search, "invalidate_index",
                      side_effect=lambda: call_order.append("invalidate_index")), \
         patch.object(mock_orch._search, "sync_embeddings",
                      new=AsyncMock(side_effect=lambda: call_order.append("sync_embeddings"))):
        await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "test-page", "to_state": "archived", "reason": "obsolete"},
            convert_result=False,
        )

    assert "invalidate_index" in call_order, "invalidate_index must be called"
    assert "sync_embeddings" in call_order, "sync_embeddings must be called"
    assert call_order.index("invalidate_index") < call_order.index("sync_embeddings"), \
        "invalidate_index must run before sync_embeddings"


# ── New tool: synthadoc_jobs ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mcp_jobs_returns_all_jobs(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.queue import Job, JobStatus
    mcp = create_mcp_server(mock_orch)
    fake_jobs = [
        Job(id="abc123", operation="ingest", payload={"source": "https://example.com"},
            status=JobStatus.COMPLETED, retries=0, error=None, created_at="2026-06-17T09:00:00"),
        Job(id="def456", operation="lint", payload={"scope": "all"},
            status=JobStatus.COMPLETED, retries=0, error=None, created_at="2026-06-17T09:01:00"),
    ]
    with patch("synthadoc.core.queue.JobQueue.list_jobs", new=AsyncMock(return_value=fake_jobs)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_jobs", {"status": "all"}, convert_result=False
        )
    assert len(result["jobs"]) == 2
    assert result["jobs"][0]["id"] == "abc123"
    assert result["jobs"][0]["operation"] == "ingest"
    assert result["jobs"][0]["source"] == "https://example.com"
    assert "source" not in result["jobs"][1]  # lint jobs have no source


@pytest.mark.asyncio
async def test_mcp_jobs_filtered_by_status(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.queue import Job, JobStatus
    mcp = create_mcp_server(mock_orch)
    fake_jobs = [
        Job(id="abc123", operation="ingest", payload={"source": "https://example.com"},
            status=JobStatus.COMPLETED, retries=0, error=None, created_at="2026-06-17T09:00:00"),
    ]
    with patch("synthadoc.core.queue.JobQueue.list_jobs",
               new=AsyncMock(return_value=fake_jobs)) as mock_list:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_jobs", {"status": "completed"}, convert_result=False
        )
        from synthadoc.core.queue import JobStatus
        mock_list.assert_called_once_with(status=JobStatus.COMPLETED)
    assert len(result["jobs"]) == 1


@pytest.mark.asyncio
async def test_mcp_jobs_includes_error_for_failed(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.queue import Job, JobStatus
    mcp = create_mcp_server(mock_orch)
    fake_jobs = [
        Job(id="ok123", operation="ingest", payload={"source": "https://good.com"},
            status=JobStatus.COMPLETED, retries=0, error=None, created_at="2026-06-17T09:00:00"),
        Job(id="skip456", operation="ingest", payload={"source": "https://blocked.com"},
            status=JobStatus.SKIPPED, retries=0,
            error="out of scope (purpose.md)", created_at="2026-06-17T09:01:00"),
    ]
    with patch("synthadoc.core.queue.JobQueue.list_jobs", new=AsyncMock(return_value=fake_jobs)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_jobs", {"status": "all"}, convert_result=False
        )
    completed_job = next(j for j in result["jobs"] if j["id"] == "ok123")
    skipped_job = next(j for j in result["jobs"] if j["id"] == "skip456")
    assert "error" not in completed_job
    assert skipped_job["error"] == "out of scope (purpose.md)"


@pytest.mark.asyncio
async def test_mcp_lifecycle_page_not_found_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=None):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "missing-page", "to_state": "active", "reason": "test"},
            convert_result=False,
        )
    assert result == {"error": "page not found", "slug": "missing-page", "cascade_links_removed_from": []}


@pytest.mark.asyncio
async def test_mcp_lifecycle_archive_returns_cascade_list(mock_orch):
    """Archive transition calls cascade_archive and returns affected slug list."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)

    # Write the page to be archived and a page that references it
    archived_page = WikiPage(
        title="Old Topic",
        tags=[],
        content="Content about old topic.",
        status="active",
        confidence="medium",
        sources=[],
    )
    referencing_page = WikiPage(
        title="Other Page",
        tags=[],
        content="See also [[old-topic]] for details.",
        status="active",
        confidence="medium",
        sources=[],
    )
    mock_orch._store.write_page("old-topic", archived_page)
    mock_orch._store.write_page("other-page", referencing_page)

    with patch("synthadoc.storage.log.AuditDB.set_page_state", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.record_lifecycle_event", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.delete_graph_node", new=AsyncMock()):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "old-topic", "to_state": "archived", "reason": "obsolete"},
            convert_result=False,
        )

    # (a) Response contains cascade_links_removed_from with the affected slug
    assert "cascade_links_removed_from" in result
    assert result["cascade_links_removed_from"] == ["other-page"]

    # (b) The referencing page no longer contains [[old-topic]]
    updated = mock_orch._store.read_page("other-page")
    assert "[[old-topic]]" not in updated.content


@pytest.mark.asyncio
async def test_mcp_lifecycle_archive_with_superseded_by_succeeds(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="Old CPU", tags=[], content="content",
                         status="active", confidence="high", sources=[])
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write, \
         patch("synthadoc.storage.wiki.WikiStorage.page_exists", return_value=True), \
         patch("synthadoc.storage.log.AuditDB.set_page_state", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.record_lifecycle_event", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.delete_graph_node", new=AsyncMock()):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "old-cpu", "to_state": "archived", "reason": "replaced",
             "superseded_by": "new-cpu"},
            convert_result=False,
        )
    assert "error" not in result
    written_page = mock_write.call_args.args[1]
    assert written_page.superseded_by == "new-cpu"


@pytest.mark.asyncio
async def test_mcp_lifecycle_restore_clears_stale_superseded_by(mock_orch):
    """Restoring an archived page must clear superseded_by — otherwise a later,
    unrelated archive with no replacement would still carry the old one."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="Old CPU", tags=[], content="content",
                         status="active", confidence="high", sources=[])
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write, \
         patch("synthadoc.storage.wiki.WikiStorage.page_exists", return_value=True), \
         patch("synthadoc.storage.log.AuditDB.set_page_state", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.record_lifecycle_event", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.delete_graph_node", new=AsyncMock()):
        await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "old-cpu", "to_state": "archived", "reason": "replaced",
             "superseded_by": "new-cpu"},
            convert_result=False,
        )
        archived_page = mock_write.call_args.args[1]
        assert archived_page.superseded_by == "new-cpu"

    # Simulate persistence: restore reads back the page state written above.
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=archived_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write2, \
         patch("synthadoc.storage.log.AuditDB.set_page_state", new=AsyncMock()), \
         patch("synthadoc.storage.log.AuditDB.record_lifecycle_event", new=AsyncMock()):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "old-cpu", "to_state": "draft", "reason": "re-opening"},
            convert_result=False,
        )
    assert "error" not in result
    restored_page = mock_write2.call_args.args[1]
    assert restored_page.superseded_by is None


@pytest.mark.asyncio
async def test_mcp_lifecycle_superseded_by_rejected_on_non_archive(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="A", tags=[], content="content",
                         status="draft", confidence="high", sources=[])
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "a", "to_state": "active", "reason": "reviewed",
             "superseded_by": "b"},
            convert_result=False,
        )
    assert "error" in result
    assert "superseded_by" in result["error"]
    mock_write.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_lifecycle_superseded_by_rejects_self_reference(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="A", tags=[], content="content",
                         status="active", confidence="high", sources=[])
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "a", "to_state": "archived", "reason": "retired",
             "superseded_by": "a"},
            convert_result=False,
        )
    assert "error" in result
    assert "itself" in result["error"]
    mock_write.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_lifecycle_superseded_by_target_not_found_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="A", tags=[], content="content",
                         status="active", confidence="high", sources=[])
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.page_exists", return_value=False), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "a", "to_state": "archived", "reason": "retired",
             "superseded_by": "does-not-exist"},
            convert_result=False,
        )
    assert "error" in result
    assert "not found" in result["error"]
    mock_write.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_lifecycle_superseded_by_path_shaped_returns_error_not_exception(mock_orch):
    """A path-shaped superseded_by (e.g. 'x/y') can never name a real page — it must
    come back as an error dict, not an unhandled PermissionError/ToolError."""
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage
    mcp = create_mcp_server(mock_orch)
    fake_page = WikiPage(title="A", tags=[], content="content",
                         status="active", confidence="high", sources=[])
    # page_exists is NOT mocked here — the real WikiStorage.page_exists must be reached
    # with a path-shaped slug and must not raise PermissionError out of the tool.
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=fake_page), \
         patch("synthadoc.storage.wiki.WikiStorage.write_page") as mock_write:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lifecycle",
            {"slug": "a", "to_state": "archived", "reason": "retired",
             "superseded_by": "x/y"},
            convert_result=False,
        )
    assert "error" in result
    mock_write.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_jobs_invalid_status_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    result = await mcp._tool_manager.call_tool(
        "synthadoc_jobs", {"status": "invalid_status"}, convert_result=False
    )
    assert "error" in result
    assert "invalid_status" in result["error"]


# ── Bug fixes: input validation ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mcp_ingest_empty_source_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.core.orchestrator.Orchestrator.ingest",
               new=AsyncMock(return_value="job-xyz")) as mock_ingest:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_ingest", {"source": ""}, convert_result=False
        )
    assert "error" in result
    mock_ingest.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_ingest_calls_ingest_without_auto_confirm(mock_orch):
    """Regression: auto_confirm was incorrectly passed to Orchestrator.ingest()."""
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.core.orchestrator.Orchestrator.ingest",
               new=AsyncMock(return_value="job-abc")) as mock_ingest:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_ingest", {"source": "paper.pdf"}, convert_result=False
        )
    mock_ingest.assert_called_once_with(
        "paper.pdf", max_results=None, max_source_chars=None, owner="local:local")
    assert result["job_id"] == "job-abc"


@pytest.mark.asyncio
async def test_mcp_list_pages_invalid_status_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    result = await mcp._tool_manager.call_tool(
        "synthadoc_list_pages", {"status": "nonexistent_state"}, convert_result=False
    )
    assert "error" in result
    assert "nonexistent_state" in result["error"]


@pytest.mark.asyncio
async def test_mcp_lint_nonexistent_slug_returns_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=None), \
         patch("synthadoc.core.orchestrator.Orchestrator.lint",
               new=AsyncMock(return_value="job-lint")) as mock_lint:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lint", {"scope": "does-not-exist"}, convert_result=False
        )
    assert "error" in result
    assert result["error"] == "page not found"
    mock_lint.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_lint_all_scope_skips_page_check(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.core.orchestrator.Orchestrator.lint",
               new=AsyncMock(return_value="job-lint")) as mock_lint, \
         patch("synthadoc.storage.wiki.WikiStorage.read_page") as mock_read:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lint", {"scope": "all"}, convert_result=False
        )
    mock_read.assert_not_called()  # read_page must not be called for scope="all"
    mock_lint.assert_called_once_with(scope="all", owner="local:local")
    assert result["job_id"] == "job-lint"


# ── QueueFull surfaces as an error dict, not an exception (step 8, 4.4) ──────

@pytest.mark.asyncio
async def test_mcp_ingest_queue_full_returns_error_dict(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.queue import QueueFull
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.core.orchestrator.Orchestrator.ingest",
               new=AsyncMock(side_effect=QueueFull("local:local"))):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_ingest", {"source": "paper.pdf"}, convert_result=False
        )
    assert "error" in result
    assert "queue is full" in result["error"].lower()


@pytest.mark.asyncio
async def test_mcp_lint_queue_full_returns_error_dict(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.queue import QueueFull
    mcp = create_mcp_server(mock_orch)
    with patch("synthadoc.core.orchestrator.Orchestrator.lint",
               new=AsyncMock(side_effect=QueueFull("local:local"))):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_lint", {"scope": "all"}, convert_result=False
        )
    assert "error" in result
    assert "queue is full" in result["error"].lower()


# ── synthadoc_jobs/synthadoc_status filter by submitter (step 8, 4.6) ───────
#
# mcp._tool_manager.call_tool(...) bypasses _ScopedFastMCP.call_tool's wrapper (the
# tests above already rely on that to exercise the stdio defaults), so these set the
# module's _SUBMITTER/_SCOPES ContextVars directly to simulate an HTTP-originated
# call with a specific caller, the same values _ScopedFastMCP.call_tool would set.

@pytest.mark.asyncio
async def test_mcp_jobs_shows_only_own_jobs_for_a_non_operator(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server, _SUBMITTER, _SCOPES
    from synthadoc.core.queue import Job, JobStatus
    mcp = create_mcp_server(mock_orch)
    own = Job(id="own1", operation="ingest", payload={}, status=JobStatus.PENDING,
              retries=0, error=None, submitter="api_key:a")
    foreign = Job(id="foreign1", operation="ingest", payload={}, status=JobStatus.PENDING,
                  retries=0, error=None, submitter="api_key:b")
    mock_orch.queue.list_jobs = AsyncMock(return_value=[own, foreign])
    sub_token = _SUBMITTER.set("api_key:a")
    scopes_token = _SCOPES.set(frozenset({"read"}))
    try:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_jobs", {"status": "all"}, convert_result=False
        )
    finally:
        _SUBMITTER.reset(sub_token)
        _SCOPES.reset(scopes_token)
    ids = [j["id"] for j in result["jobs"]]
    assert ids == ["own1"]
    assert result["jobs"][0]["submitter"] == "api_key:a"


@pytest.mark.asyncio
async def test_mcp_jobs_shows_all_jobs_for_an_operator(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server, _SUBMITTER, _SCOPES
    from synthadoc.core.queue import Job, JobStatus
    mcp = create_mcp_server(mock_orch)
    own = Job(id="own1", operation="ingest", payload={}, status=JobStatus.PENDING,
              retries=0, error=None, submitter="api_key:a")
    foreign = Job(id="foreign1", operation="ingest", payload={}, status=JobStatus.PENDING,
                  retries=0, error=None, submitter="api_key:b")
    mock_orch.queue.list_jobs = AsyncMock(return_value=[own, foreign])
    sub_token = _SUBMITTER.set("api_key:a")
    scopes_token = _SCOPES.set(frozenset({"read", "operate"}))
    try:
        result = await mcp._tool_manager.call_tool(
            "synthadoc_jobs", {"status": "all"}, convert_result=False
        )
    finally:
        _SUBMITTER.reset(sub_token)
        _SCOPES.reset(scopes_token)
    ids = {j["id"] for j in result["jobs"]}
    assert ids == {"own1", "foreign1"}


@pytest.mark.asyncio
async def test_mcp_status_counts_reflect_only_visible_jobs(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server, _SUBMITTER, _SCOPES
    from synthadoc.core.queue import Job, JobStatus
    mcp = create_mcp_server(mock_orch)
    own = Job(id="own1", operation="ingest", payload={}, status=JobStatus.PENDING,
              retries=0, error=None, submitter="api_key:a")
    foreign = Job(id="foreign1", operation="ingest", payload={}, status=JobStatus.PENDING,
                  retries=0, error=None, submitter="api_key:b")
    lc = {"active": 0, "draft": 0, "stale": 0, "contradicted": 0, "archived": 0}
    sub_token = _SUBMITTER.set("api_key:a")
    scopes_token = _SCOPES.set(frozenset({"read"}))
    try:
        with patch.object(mock_orch.queue, "list_jobs", new=AsyncMock(return_value=[own, foreign])), \
             patch.object(mock_orch._audit, "get_live_lifecycle_summary", new=AsyncMock(return_value=lc)):
            result = await mcp._tool_manager.call_tool(
                "synthadoc_status", {}, convert_result=False
            )
    finally:
        _SUBMITTER.reset(sub_token)
        _SCOPES.reset(scopes_token)
    assert result["jobs_pending"] == 1
    assert result["jobs_total"] == 1


# ── Wiki name injection ───────────────────────────────────────────────────────

def test_mcp_tool_descriptions_include_wiki_name(tmp_path):
    from pathlib import Path
    from synthadoc.integration.mcp_server import create_mcp_server
    orch = MagicMock()
    orch._root = tmp_path / "history-of-computing"
    mcp = create_mcp_server(orch)
    for tool in mcp._tool_manager._tools.values():
        assert tool.description.startswith("Wiki: history-of-computing. "), (
            f"{tool.name} missing wiki prefix: {tool.description[:80]}"
        )


def test_mcp_tool_descriptions_no_prefix_without_path(tmp_path):
    from synthadoc.integration.mcp_server import create_mcp_server
    orch = MagicMock()
    orch._root = MagicMock()  # not a Path — no injection
    mcp = create_mcp_server(orch)
    for tool in mcp._tool_manager._tools.values():
        assert not tool.description.startswith("Wiki: "), (
            f"{tool.name} got unexpected wiki prefix: {tool.description[:80]}"
        )


# ── Integration: MCP mounted on HTTP app ─────────────────────────────────────

def test_mcp_mounted_on_http_app(tmp_wiki):
    from synthadoc.integration.http_server import create_app
    app = create_app(wiki_root=tmp_wiki)
    # Check that a route exists at /mcp (Starlette mount)
    mounted_paths = [
        route.path for route in app.routes
        if hasattr(route, "path")
    ]
    assert "/mcp" in mounted_paths, f"MCP not mounted. Routes: {mounted_paths}"


@pytest.mark.asyncio
async def test_mcp_lint_report_lists_holds_apart(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.agents.lint_agent import LintStateSummary
    mcp = create_mcp_server(mock_orch)
    fake = LintStateSummary(contradicted=["real"], orphans=[], adv_pages=[], held=["held"])
    with patch("synthadoc.agents.lint_agent.read_current_lint_state", return_value=fake):
        result = await mcp._tool_manager.call_tool("synthadoc_lint_report", {}, convert_result=False)
    assert result["contradicted"] == ["real"]
    assert result["held_by_adversarial_check"] == ["held"]


# ── Secret parameters in source URLs are masked ───────────────────────────────

@pytest.mark.asyncio
async def test_mcp_read_page_masks_source_urls(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.storage.wiki import WikiPage, SourceRef
    mcp = create_mcp_server(mock_orch)
    page = WikiPage(title="T", tags=[], content="body", status="active", confidence="high",
                    sources=[SourceRef(file="https://example.com/v?api_key=CANARY", hash="h",
                                        size=1, ingested="2026-01-01"),
                             SourceRef(file="raw_sources/a.txt", hash="h", size=1,
                                        ingested="2026-01-01")])
    with patch("synthadoc.storage.wiki.WikiStorage.read_page", return_value=page):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_read_page", {"slug": "t"}, convert_result=False)
    assert [s["file"] for s in result["sources"]] == [
        "https://example.com/v?api_key=[REDACTED]", "raw_sources/a.txt"]


@pytest.mark.asyncio
async def test_mcp_jobs_masks_the_source_and_the_error(mock_orch):
    from synthadoc.integration.mcp_server import create_mcp_server
    from synthadoc.core.queue import Job, JobStatus
    mcp = create_mcp_server(mock_orch)
    url = "https://example.com/v?token=CANARY"
    jobs = [Job(id="a1", operation="ingest", payload={"source": url}, status=JobStatus.FAILED,
                retries=0, error=f"could not fetch {url}", created_at="2026-06-17T09:00:00")]
    with patch("synthadoc.core.queue.JobQueue.list_jobs", new=AsyncMock(return_value=jobs)):
        result = await mcp._tool_manager.call_tool(
            "synthadoc_jobs", {"status": "all"}, convert_result=False)
    assert "CANARY" not in str(result)
    assert result["jobs"][0]["source"] == "https://example.com/v?token=[REDACTED]"
